"""Факты SEC → канонические значения. Нет тега или периода — None, а не ноль."""

from datetime import date, timedelta
from typing import Any

from dcf.data.sec import SecClient, SecNotFoundError
from dcf.schema import Fact, SecFacts

MILLION = 1_000_000.0
USD = "USD"
SHARES = "shares"
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "10-KT", "10-KT/A"})
# Дата конца периода у 52/53-недельных компаний плавает на несколько дней.
PERIOD_TOLERANCE_DAYS = 10
# Обложка 10-K датирована после баланса; дальше 200 дней это уже другой отчёт.
COVER_WINDOW_DAYS = 200
_DAYS_IN_YEAR = 365.25

_OPERATING_LEASES = ("OperatingLeaseLiability",)
_FINANCE_LEASES = ("FinanceLeaseLiability",)
_SECURITIES = (
    "MarketableSecuritiesNoncurrent",
    "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",
    "LongTermInvestments",
)
_EQUITY_STAKES = ("EquityMethodInvestments",)
_LOSS_CARRYFORWARDS = (
    "OperatingLossCarryforwards",
    "DeferredTaxAssetsOperatingLossCarryforwards",
)
_ACCRUED = ("AccruedLiabilitiesCurrent",)
_SHARE_COVER = "EntityCommonStockSharesOutstanding"


def _rows(facts: dict[str, Any], taxonomy: str, tag: str, unit: str) -> list[dict[str, Any]]:
    entry = facts.get("facts", {}).get(taxonomy, {}).get(tag, {})
    return [row for row in entry.get("units", {}).get(unit, []) if row.get("form") in ANNUAL_FORMS]


def _fact(row: dict[str, Any], tag: str, scale: float) -> Fact:
    return Fact(
        value=float(row["val"]) / scale,
        period_end=date.fromisoformat(row["end"]),
        accession=row["accn"],
        filed=date.fromisoformat(row["filed"]),
        tag=tag,
    )


def _on_date(facts: dict[str, Any], tag: str, target: date) -> Fact | None:
    """Значение на дату: при пересчётах берём самую позднюю годовую отчётность."""
    rows = [
        row
        for row in _rows(facts, "us-gaap", tag, USD)
        if abs(date.fromisoformat(row["end"]) - target) <= timedelta(days=PERIOD_TOLERANCE_DAYS)
    ]
    if not rows:
        return None
    return _fact(max(rows, key=lambda row: (row["filed"], row["accn"])), tag, MILLION)


def _first(facts: dict[str, Any], tags: tuple[str, ...], target: date) -> Fact | None:
    for tag in tags:
        fact = _on_date(facts, tag, target)
        if fact is not None:
            return fact
    return None


def _widest(facts: dict[str, Any], tags: tuple[str, ...], target: date) -> Fact | None:
    """Теги вложений вложены друг в друга: самый широкий не занижает сумму."""
    found = [fact for tag in tags if (fact := _on_date(facts, tag, target)) is not None]
    return max(found, key=lambda fact: fact.value, default=None)


def _sum_of_parts(facts: dict[str, Any], stem: str, target: date) -> Fact | None:
    """Многие компании показывают только краткосрочную и долгосрочную части аренды."""
    parts = [_on_date(facts, f"{stem}{part}", target) for part in ("Current", "Noncurrent")]
    if parts[0] is None or parts[1] is None:
        return None
    return parts[1].model_copy(
        update={"value": parts[0].value + parts[1].value, "tag": f"{stem}Current+Noncurrent"}
    )


def _cover_shares(facts: dict[str, Any], balance_date: date) -> Fact | None:
    last = balance_date + timedelta(days=COVER_WINDOW_DAYS)
    rows = [
        row
        for row in _rows(facts, "dei", _SHARE_COVER, SHARES)
        if balance_date < date.fromisoformat(row["end"]) <= last
    ]
    if not rows:
        return None
    return _fact(max(rows, key=lambda row: (row["end"], row["filed"])), _SHARE_COVER, MILLION)


def _year_end(balance_date: date, years_back: int) -> date:
    return balance_date - timedelta(days=round(years_back * _DAYS_IN_YEAR))


def load_sec_facts(
    client: SecClient, symbol: str, balance_date: date, years: list[int]
) -> SecFacts:
    """`years` — годы истории: начисления нужны по каждому из них, чтобы NWC был сопоставим."""
    try:
        cik = client.cik_for(symbol)
        facts = client.company_facts(cik)
    except SecNotFoundError:
        return SecFacts()

    accrued: dict[int, Fact] = {}
    for year in years:
        target = _year_end(balance_date, years[-1] - year)
        fact = _first(facts, _ACCRUED, target)
        if fact is not None:
            accrued[year] = fact
    return SecFacts(
        cik=cik,
        cover_shares=_cover_shares(facts, balance_date),
        operating_leases=_first(facts, _OPERATING_LEASES, balance_date)
        or _sum_of_parts(facts, "OperatingLeaseLiability", balance_date),
        finance_leases=_first(facts, _FINANCE_LEASES, balance_date)
        or _sum_of_parts(facts, "FinanceLeaseLiability", balance_date),
        long_term_securities=_widest(facts, _SECURITIES, balance_date),
        equity_stakes=_first(facts, _EQUITY_STAKES, balance_date),
        loss_carryforward=_first(facts, _LOSS_CARRYFORWARDS, balance_date),
        accrued_liabilities=accrued,
    )
