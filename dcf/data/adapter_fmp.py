"""Сырые ответы FMP → каноническая схема. Пропущенное поле — ошибка, а не ноль."""

import logging
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Any

from dcf.data.fmp import FmpClient, FmpError, Rows, normalize_symbol
from dcf.schema import CompanyData, Consensus, History, MarketData

logger = logging.getLogger(__name__)

MILLION = 1_000_000.0
PERCENT = 100.0
SUPPORTED_CURRENCY = "USD"
UNSUPPORTED_SECTORS = frozenset({"Financial Services"})
_DAYS_IN_YEAR = 365.25

_INCOME_FIELDS = {
    "revenue": "revenue",
    "operating_income": "operatingIncome",
    "pretax_income": "incomeBeforeTax",
    "tax": "incomeTaxExpense",
    "net_income": "netIncome",
    "shares_diluted": "weightedAverageShsOutDil",
    "shares_basic": "weightedAverageShsOut",
}
_CASH_FLOW_FIELDS = {
    "da": "depreciationAndAmortization",
    "capex": "capitalExpenditure",
    "sbc": "stockBasedCompensation",
    "delta_nwc": "changeInWorkingCapital",
    "dividends_paid": "commonDividendsPaid",
    "acquisitions": "acquisitionsNet",
}
_BALANCE_FIELDS = {
    "cash": "cashAndShortTermInvestments",
    "debt": "totalDebt",
    "lease_obligations": "capitalLeaseObligations",
    "long_term_investments": "longTermInvestments",
    "minority_interest": "minorityInterest",
    "preferred_stock": "preferredStock",
    "equity": "totalStockholdersEquity",
    "receivables": "netReceivables",
    "inventory": "inventory",
    "accounts_payable": "accountPayables",
    "deferred_revenue": "deferredRevenue",
}


class FmpDataError(FmpError):
    """В ответах FMP нет обязательных полей или данных."""

    def __init__(self, symbol: str, missing: Iterable[str]) -> None:
        self.symbol = symbol
        self.missing = sorted(set(missing))
        super().__init__(f"{symbol}: нет данных FMP: {', '.join(self.missing)}")


class UnsupportedCompanyError(FmpError):
    """Компания вне охвата MVP: FCFF-модель к ней неприменима."""


def _number(row: dict[str, Any], field: str, source: str, missing: list[str]) -> float:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, int | float):
        missing.append(f"{source}.{field}")
        return 0.0
    return float(value)


def _by_fiscal_year(rows: Rows, source: str, missing: list[str]) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        raw_year = str(row.get("fiscalYear", ""))
        if not raw_year.isdecimal():
            missing.append(f"{source}.fiscalYear")
            continue
        result[int(raw_year)] = row
    if not result:
        missing.append(source)
    return result


def _latest_contiguous(years: Iterable[int]) -> list[int]:
    ordered = sorted(years, reverse=True)
    run = ordered[:1]
    for year in ordered[1:]:
        if year != run[-1] - 1:
            logger.warning("Разрыв в истории: год %d отброшен вместе с более ранними", year)
            break
        run.append(year)
    return run[::-1]


def build_history(symbol: str, income: Rows, balance: Rows, cash_flow: Rows) -> History:
    missing: list[str] = []
    income_rows = _by_fiscal_year(income, "income-statement", missing)
    balance_rows = _by_fiscal_year(balance, "balance-sheet-statement", missing)
    cash_rows = _by_fiscal_year(cash_flow, "cash-flow-statement", missing)
    years = _latest_contiguous(income_rows.keys() & balance_rows.keys() & cash_rows.keys())
    if not years:
        raise FmpDataError(symbol, missing or ["общие фискальные годы отчётности"])

    series: dict[str, list[float]] = {}
    sources = (
        (_INCOME_FIELDS, income_rows, "income-statement"),
        (_CASH_FLOW_FIELDS, cash_rows, "cash-flow-statement"),
        (_BALANCE_FIELDS, balance_rows, "balance-sheet-statement"),
    )
    for fields, rows, source in sources:
        for canonical, field in fields.items():
            series[canonical] = [
                _number(rows[year], field, source, missing) / MILLION for year in years
            ]
    latest = income_rows[years[-1]]
    currency = latest.get("reportedCurrency")
    period_end = latest.get("date")
    if not isinstance(currency, str) or not currency:
        missing.append("income-statement.reportedCurrency")
    if not isinstance(period_end, str) or not period_end:
        missing.append("income-statement.date")
    if missing:
        raise FmpDataError(symbol, missing)

    assert isinstance(currency, str) and isinstance(period_end, str)
    for outflow in ("capex", "dividends_paid"):
        series[outflow] = [abs(value) for value in series[outflow]]
    series["acquisitions"] = [-value for value in series["acquisitions"]]
    return History(
        symbol=symbol,
        currency=currency,
        fiscal_year_end=period_end[5:10],
        last_period_end=date.fromisoformat(period_end[:10]),
        years=years,
        **series,
    )


def build_market(symbol: str, quote: Rows, profile: Rows, treasury: Rows) -> MarketData:
    missing: list[str] = []
    if not quote:
        missing.append("quote")
    if not profile:
        missing.append("profile")
    latest_rate = max(treasury, key=lambda row: str(row.get("date", "")), default=None)
    if latest_rate is None:
        missing.append("treasury-rates")
    if missing:
        raise FmpDataError(symbol, missing)
    assert latest_rate is not None

    price = _number(quote[0], "price", "quote", missing)
    market_cap = _number(quote[0], "marketCap", "quote", missing) / MILLION
    timestamp = _number(quote[0], "timestamp", "quote", missing)
    rf_10y = _number(latest_rate, "year10", "treasury-rates", missing) / PERCENT
    if missing:
        raise FmpDataError(symbol, missing)

    company = profile[0]
    raw_beta = company.get("beta")
    return MarketData(
        price=price,
        market_cap=market_cap,
        beta=float(raw_beta) if isinstance(raw_beta, int | float) else None,
        sector=company.get("sector") or None,
        industry=company.get("industry") or None,
        rf_10y=rf_10y,
        as_of=datetime.fromtimestamp(timestamp, UTC).date(),
    )


def build_consensus(symbol: str, estimates: Rows, history: History) -> Consensus:
    """Только будущие годы. Фин. год считаем от конца последнего отчёта, а не по дате:

    у компаний с концом года в январе календарный год даты и фин. год расходятся.
    """
    missing: list[str] = []
    entries: dict[int, tuple[float, float | None, int]] = {}
    for row in estimates:
        raw_date = row.get("date")
        if not isinstance(raw_date, str):
            missing.append("analyst-estimates.date")
            continue
        days_ahead = (date.fromisoformat(raw_date[:10]) - history.last_period_end).days
        years_ahead = round(days_ahead / _DAYS_IN_YEAR)
        if years_ahead < 1:
            continue
        revenue = _number(row, "revenueAvg", "analyst-estimates", missing) / MILLION
        n_analysts = int(_number(row, "numAnalystsRevenue", "analyst-estimates", missing))
        raw_ebitda = row.get("ebitdaAvg")
        ebitda = float(raw_ebitda) / MILLION if isinstance(raw_ebitda, int | float) else None
        entries[history.years[-1] + years_ahead] = (revenue, ebitda, n_analysts)
    if missing:
        raise FmpDataError(symbol, missing)
    years = sorted(entries)
    return Consensus(
        years=years,
        revenue=[entries[year][0] for year in years],
        ebitda=[entries[year][1] for year in years],
        n_analysts=[entries[year][2] for year in years],
    )


def ensure_supported(history: History, market: MarketData) -> None:
    if history.currency != SUPPORTED_CURRENCY:
        raise UnsupportedCompanyError(
            f"{history.symbol}: отчётность в {history.currency}, поддерживается только USD"
        )
    if market.sector in UNSUPPORTED_SECTORS:
        raise UnsupportedCompanyError(
            f"{history.symbol}: сектор {market.sector} вне охвата FCFF-модели"
        )


def load_company(client: FmpClient, symbol: str) -> CompanyData:
    normalized = normalize_symbol(symbol)
    history = build_history(
        normalized,
        client.income_statement(normalized),
        client.balance_sheet(normalized),
        client.cash_flow(normalized),
    )
    market = build_market(
        normalized, client.quote(normalized), client.profile(normalized), client.treasury_rates()
    )
    ensure_supported(history, market)
    consensus = build_consensus(normalized, client.analyst_estimates(normalized), history)
    return CompanyData(history=history, market=market, consensus=consensus)
