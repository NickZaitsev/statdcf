"""Каноническая схема: деньги в млн валюты отчётности, ставки — доли (0.18 = 18%)."""

import math
from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator


def _require_aligned(owner: str, length: int, series: dict[str, list[object]]) -> None:
    misaligned = [name for name, values in series.items() if len(values) != length]
    if misaligned:
        raise ValueError(f"{owner}: длина рядов не равна числу лет: {', '.join(misaligned)}")


class History(BaseModel):
    symbol: str
    currency: str
    fiscal_year_end: str  # "06-30"
    last_period_end: date
    years: list[int]  # от старых к новым, до 10
    revenue: list[float]
    operating_income: list[float]
    da: list[float]
    capex: list[float]  # положительный
    sbc: list[float]
    delta_nwc: list[float]  # как в отчётности, только для показа: в прогноз не идёт
    dividends_paid: list[float]  # положительный
    acquisitions: list[float]  # чистый отток на покупки, поступления отрицательны
    pretax_income: list[float]
    tax: list[float]
    net_income: list[float]
    shares_diluted: list[float]
    shares_basic: list[float]
    cash: list[float]
    debt: list[float]
    lease_obligations: list[float]  # операционная и финансовая аренда вместе
    long_term_investments: list[float]
    minority_interest: list[float]
    preferred_stock: list[float]
    equity: list[float]
    receivables: list[float]
    inventory: list[float]
    accounts_payable: list[float]
    deferred_revenue: list[float]

    @model_validator(mode="after")
    def _check_alignment(self) -> Self:
        series = {
            name: value
            for name, value in self.__dict__.items()
            if isinstance(value, list) and name != "years"
        }
        _require_aligned("History", len(self.years), series)
        return self


class MarketData(BaseModel):
    price: float
    market_cap: float
    beta: float | None
    sector: str | None
    industry: str | None
    rf_10y: float
    as_of: date


class Consensus(BaseModel):
    years: list[int]
    revenue: list[float]
    ebitda: list[float | None]
    n_analysts: list[int]

    @model_validator(mode="after")
    def _check_alignment(self) -> Self:
        series: dict[str, list[object]] = {
            "revenue": list(self.revenue),
            "ebitda": list(self.ebitda),
            "n_analysts": list(self.n_analysts),
        }
        _require_aligned("Consensus", len(self.years), series)
        return self


class Fact(BaseModel):
    """Значение из отчётности SEC с указанием, откуда оно взято."""

    value: float  # млн долларов или млн акций
    period_end: date
    accession: str
    filed: date
    tag: str


class SecFacts(BaseModel):
    """Отсутствие факта — None: пропуск нельзя молча считать нулём."""

    cik: int | None = None
    cover_shares: Fact | None = None
    operating_leases: Fact | None = None
    finance_leases: Fact | None = None
    long_term_securities: Fact | None = None
    equity_stakes: Fact | None = None
    loss_carryforward: Fact | None = None
    accrued_liabilities: dict[int, Fact] = Field(default_factory=dict)  # по годам истории


class BridgeItem(BaseModel):
    value: float
    source: str


class EquityBridge(BaseModel):
    """Переход от EV к стоимости акционеров. Операционная аренда остаётся расходом в FCFF."""

    cash: BridgeItem
    long_term_securities: BridgeItem
    equity_stakes: BridgeItem
    financial_debt: BridgeItem
    finance_leases: BridgeItem
    minority_interest: BridgeItem
    preferred: BridgeItem

    @property
    def interest_bearing_debt(self) -> float:
        return self.financial_debt.value + self.finance_leases.value

    @property
    def net_debt(self) -> float:
        claims = self.interest_bearing_debt + self.minority_interest.value + self.preferred.value
        return claims - self.cash.value - self.long_term_securities.value - self.equity_stakes.value


ProvenanceSource = Literal["consensus", "base_rate", "history", "market", "config", "override"]

FORECAST_YEARS = 10
MAX_FADE_YEARS = 10
GROWTH_FLOOR = -1.0


GrowthTable = Literal["sec_v1"]
Conditioning = Literal["survivors_us_10k"]
DEFAULT_GROWTH_TABLE: GrowthTable = "sec_v1"
GROWTH_TABLE_LABELS: dict[GrowthTable, str] = {
    "sec_v1": "таблица SEC v1",
}
REFERENCE_POPULATIONS: dict[GrowthTable, str] = {
    "sec_v1": (
        "нефинансовые эмитенты США с формой 10-K и выручкой от 50 млн $, FY2011 и позже, "
        "только дожившие весь горизонт"
    ),
}


class StatisticalContext(BaseModel):
    """Единый контекст статистики: один и тот же для baseline, вероятностей и экспорта."""

    inflation: float = 0.025
    size_deflator: float = 1.35
    size_deflator_note: str = "Перевод в доллары 2015 года: допущение без привязки к индексу"
    growth_table: GrowthTable = DEFAULT_GROWTH_TABLE


class GrowthScenario(BaseModel):
    """Тот же baseline с другой таблицей роста: меняются только рост и зависящий от него capex."""

    growth_table: GrowthTable
    revenue_growth: list[float]
    maintenance_capex_pct: list[float]


class Assumptions(BaseModel):
    years: list[int]  # 10 прогнозных лет
    revenue_growth: list[float]
    ebitda_margin: list[float]
    da_pct: list[float]
    maintenance_capex_pct: list[float]
    capex_intensity: list[float]  # capex на $1 положительного прироста выручки
    capex_override: list[float | None]
    nwc_to_revenue: list[float]  # уровень операционного NWC к выручке, бывает отрицательным
    opening_nwc: float  # наблюдаемый уровень на дату баланса
    opening_nol: float = 0.0  # налоговые убытки на дату баланса
    nol_usage_limit: float = 0.8  # доля прибыли, которую убытки могут закрыть за год
    sbc_pct: list[float]
    tax_rate: float
    rf: float
    beta: float
    erp: float
    cost_of_debt: float  # до налога
    debt_weight: float
    terminal_growth: float
    fade_years: int = Field(ge=1, le=MAX_FADE_YEARS)
    ronic: float | None  # None = WACC
    price: float
    shares: float
    net_debt: float
    equity_bridge: EquityBridge | None = None  # расшифровка net_debt; вручную может расходиться
    dividends_per_share: float = 0.0  # годовые, для переноса цены на дату оценки
    balance_date: date  # EV, чистый долг и акции относятся к этой дате
    value_date: date  # дата цены
    sbc_addback: bool = False
    statistics: StatisticalContext
    comparison: list[GrowthScenario] = Field(default_factory=list)
    provenance: dict[str, ProvenanceSource]
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_alignment(self) -> Self:
        if len(self.years) != FORECAST_YEARS:
            raise ValueError(f"Assumptions: нужно {FORECAST_YEARS} прогнозных лет")
        series: dict[str, list[object]] = {
            "revenue_growth": list(self.revenue_growth),
            "ebitda_margin": list(self.ebitda_margin),
            "da_pct": list(self.da_pct),
            "maintenance_capex_pct": list(self.maintenance_capex_pct),
            "capex_intensity": list(self.capex_intensity),
            "capex_override": list(self.capex_override),
            "nwc_to_revenue": list(self.nwc_to_revenue),
            "sbc_pct": list(self.sbc_pct),
        }
        for scenario in self.comparison:
            series[f"comparison.{scenario.growth_table}.revenue_growth"] = list(
                scenario.revenue_growth
            )
            series[f"comparison.{scenario.growth_table}.maintenance_capex_pct"] = list(
                scenario.maintenance_capex_pct
            )
        _require_aligned("Assumptions", FORECAST_YEARS, series)
        check_assumptions(self)
        return self


def _numbers(a: Assumptions) -> dict[str, float]:
    scalars = (
        "opening_nwc",
        "opening_nol",
        "nol_usage_limit",
        "tax_rate",
        "rf",
        "beta",
        "erp",
        "cost_of_debt",
        "debt_weight",
        "terminal_growth",
        "price",
        "shares",
        "net_debt",
        "dividends_per_share",
    )
    vectors = (
        "revenue_growth",
        "ebitda_margin",
        "da_pct",
        "maintenance_capex_pct",
        "capex_intensity",
        "nwc_to_revenue",
        "sbc_pct",
    )
    values = {name: getattr(a, name) for name in scalars}
    for name in vectors:
        values |= {f"{name}[{i}]": value for i, value in enumerate(getattr(a, name))}
    values |= {
        f"capex_override[{i}]": value
        for i, value in enumerate(a.capex_override)
        if value is not None
    }
    if a.ronic is not None:
        values["ronic"] = a.ronic
    return values


def check_assumptions(a: Assumptions) -> None:
    """Экономические границы. Отдельная функция: model_copy() валидаторы не запускает."""
    bad = [name for name, value in _numbers(a).items() if not math.isfinite(value)]
    if bad:
        raise ValueError(f"Нечисловые значения: {', '.join(bad)}")
    errors = []
    if a.price <= 0:
        errors.append("цена должна быть положительной")
    if a.shares <= 0:
        errors.append("число акций должно быть положительным")
    if min(a.revenue_growth) <= GROWTH_FLOOR:
        errors.append("рост выручки должен быть выше -100%")
    if not 0 <= a.tax_rate <= 1:
        errors.append("ставка налога должна быть от 0 до 1")
    if not 0 <= a.debt_weight <= 1:
        errors.append("доля долга должна быть от 0 до 1")
    if not 0 <= a.nol_usage_limit <= 1:
        errors.append("лимит налоговых убытков должен быть от 0 до 1")
    if a.ronic is not None and a.ronic <= 0:
        errors.append("RONIC должен быть положительным")
    if a.opening_nol < 0:
        errors.append("налоговые убытки не могут быть отрицательными")
    if a.dividends_per_share < 0:
        errors.append("дивиденды не могут быть отрицательными")
    if any(not -1 <= value <= 1 for value in a.ebitda_margin):
        errors.append("маржа EBITDA должна быть от -100% до 100%")
    if min(a.maintenance_capex_pct) < 0 or min(a.capex_intensity) < 0:
        errors.append("параметры capex не могут быть отрицательными")
    if any(value is not None and value < 0 for value in a.capex_override):
        errors.append("capex вручную не может быть отрицательным")
    if errors:
        raise ValueError("; ".join(errors))


class Valuation(BaseModel):
    fair_value: float
    upside: float
    ev: float
    pv_explicit: float
    pv_terminal: float
    tv_share: float
    fcff: list[float]
    wacc: float


class Probability(BaseModel):
    metric: str
    horizon_years: int
    value_nominal: float
    value_real: float
    size_bucket: str
    p_at_least: float | None  # None: таблица даёт только границы
    p_low: float
    p_high: float
    method: Literal["empirical", "interpolated", "bounds"]
    growth_table: GrowthTable
    conditioning: Conditioning
    reference_population: str


class CompanyData(BaseModel):
    history: History
    market: MarketData
    consensus: Consensus
    facts: SecFacts = Field(default_factory=SecFacts)
