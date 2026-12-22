"""Обратный DCF и вероятности допущений. Оценку всегда считает шаблон через evaluate()."""

from dataclasses import dataclass
from itertools import pairwise
from math import prod
from typing import Literal

from pydantic import BaseModel

from dcf.assumptions.baseline import last_ebitda_margin
from dcf.baserates.probability import p_growth_at_least, size_bucket
from dcf.engine.evaluate import ValuationError, check_valuation, evaluate
from dcf.schema import (
    FORECAST_YEARS,
    Assumptions,
    GrowthTable,
    History,
    Probability,
    Valuation,
)

MarginPath = Literal["baseline", "flat"]
ReverseStatus = Literal["solved", "multiple_solutions", "inconclusive", "not_converged"]


@dataclass(frozen=True)
class ReverseParams:
    growth_low: float = -0.10
    growth_high: float = 0.40
    grid_points: int = 11
    tolerance_usd: float = 0.01
    root_tolerance: float = 1e-3  # корни ближе этого считаются одним
    max_evaluations: int = 40
    # Крупнейшие компании США на момент релиза [допущение: обновлять вручную], млн долларов.
    largest_revenue_musd: float = 700_000.0
    largest_net_income_musd: float = 120_000.0
    # Чистый долг выше этой доли капитализации: ошибка EV заметно усиливается в цене акции.
    leverage_warning_ratio: float = 1.0


DEFAULT_REVERSE_PARAMS = ReverseParams()


class ReverseResult(BaseModel):
    margin_path: MarginPath
    status: ReverseStatus
    implied_growth: float | None
    implied_cagr_10y: float | None
    probability: Probability | None
    candidates: list[float] = []


class ComparisonValuation(BaseModel):
    """Оценка с другой таблицей роста; None и причина, если шаблон её не посчитал."""

    growth_table: GrowthTable
    fair_value: float | None
    upside: float | None
    error: str | None = None


class ValuationReport(BaseModel):
    valuation: Valuation
    probabilities: list[Probability]
    reverse: list[ReverseResult]
    comparisons: list[ComparisonValuation] = []
    warnings: list[str]


class _BudgetExhaustedError(Exception):
    """Лимит вычислений шаблона исчерпан."""


def _cagr(growth: list[float]) -> float:
    return float(prod(1 + value for value in growth) ** (1 / len(growth)) - 1)


def _with_constant_growth(a: Assumptions, growth: float) -> Assumptions:
    path = [a.revenue_growth[0], *[growth] * (FORECAST_YEARS - 1)]
    return a.model_copy(update={"revenue_growth": path})


class _PriceGap:
    """Разница оценки и цены с кэшем и лимитом вызовов шаблона."""

    def __init__(self, a: Assumptions, h: History, budget: int) -> None:
        self._a, self._h, self._budget = a, h, budget
        self._cache: dict[float, float | None] = {}

    def __call__(self, growth: float) -> float | None:
        if growth in self._cache:
            return self._cache[growth]
        if len(self._cache) >= self._budget:
            raise _BudgetExhaustedError
        try:
            gap = evaluate(_with_constant_growth(self._a, growth), self._h).fair_value
            value: float | None = gap - self._a.price
        except ValuationError:
            value = None
        self._cache[growth] = value
        return value


def _refine(
    gap: _PriceGap, low: float, gap_low: float, high: float, gap_high: float, tolerance: float
) -> float:
    """Метод Иллинойс: не зависит от направления функции и сходится быстрее бисекции."""
    a, b, fa, fb = low, high, gap_low, gap_high
    while True:
        c = b - fb * (b - a) / (fb - fa)
        fc = gap(c)
        if fc is None:
            raise _BudgetExhaustedError
        if abs(fc) <= tolerance:
            return c
        if fc * fb < 0:
            a, fa = b, fb
        else:
            fa /= 2
        b, fb = c, fc


def _find_roots(gap: _PriceGap, params: ReverseParams) -> list[float]:
    step = (params.growth_high - params.growth_low) / (params.grid_points - 1)
    grid = [params.growth_low + step * index for index in range(params.grid_points)]
    values = [gap(growth) for growth in grid]
    roots = []
    for (low, gap_low), (high, gap_high) in pairwise(zip(grid, values, strict=True)):
        if gap_low is None or gap_high is None:
            continue
        if abs(gap_low) <= params.tolerance_usd:
            roots.append(low)
        elif abs(gap_high) > params.tolerance_usd and gap_low * gap_high < 0:
            roots.append(_refine(gap, low, gap_low, high, gap_high, params.tolerance_usd))
    last = values[-1]
    if last is not None and abs(last) <= params.tolerance_usd:
        roots.append(grid[-1])
    unique: list[float] = []
    for root in sorted(roots):
        if not unique or root - unique[-1] > params.root_tolerance:
            unique.append(root)
    return unique


def solve_implied_growth(
    a: Assumptions,
    h: History,
    margin_path: MarginPath = "baseline",
    params: ReverseParams = DEFAULT_REVERSE_PARAMS,
) -> ReverseResult:
    if margin_path == "flat":
        flat = [last_ebitda_margin(h)] * FORECAST_YEARS
        a = a.model_copy(update={"ebitda_margin": flat})

    def result(status: ReverseStatus, candidates: list[float]) -> ReverseResult:
        if status != "solved":
            return ReverseResult(
                margin_path=margin_path,
                status=status,
                implied_growth=None,
                implied_cagr_10y=None,
                probability=None,
                candidates=candidates,
            )
        growth = candidates[0]
        cagr = _cagr(_with_constant_growth(a, growth).revenue_growth)
        return ReverseResult(
            margin_path=margin_path,
            status=status,
            implied_growth=growth,
            implied_cagr_10y=cagr,
            probability=None,
            candidates=candidates,
        )

    try:
        roots = _find_roots(_PriceGap(a, h, params.max_evaluations), params)
    except _BudgetExhaustedError:
        return result("not_converged", [])
    if not roots:
        # Отсутствие смены знака на сетке не доказывает отсутствие корня.
        return result("inconclusive", [])
    return result("solved" if len(roots) == 1 else "multiple_solutions", roots)


def _scale_warnings(a: Assumptions, h: History, params: ReverseParams) -> list[str]:
    revenue = h.revenue[-1] * prod(1 + value for value in a.revenue_growth)
    ebit = revenue * (a.ebitda_margin[-1] - a.da_pct[-1])
    net_income = ebit * (1 - a.tax_rate)
    warnings = []
    if revenue > params.largest_revenue_musd:
        warnings.append(
            f"Выручка в год {a.years[-1]} (${revenue / 1000:,.0f} млрд) больше, "
            "чем у крупнейшей компании сегодня."
        )
    if net_income > params.largest_net_income_musd:
        warnings.append(
            f"Прибыль в год {a.years[-1]} (около ${net_income / 1000:,.0f} млрд) больше, "
            "чем у самой прибыльной компании сегодня."
        )
    return warnings


def _valuation_warnings(a: Assumptions, v: Valuation, params: ReverseParams) -> list[str]:
    """Оценка посчитана, но держится на хрупком месте: цену не блокируем, говорим об этом."""
    warnings = []
    if not 0 <= v.tv_share <= 1:
        warnings.append(
            f"Доля терминальной стоимости {v.tv_share:.0%}: явный период уменьшает стоимость, "
            "оценка держится на годах после прогноза."
        )
    market_cap = a.price * a.shares
    if a.net_debt > params.leverage_warning_ratio * market_cap:
        leverage = (market_cap + a.net_debt) / market_cap
        warnings.append(
            "Чистый долг больше капитализации: ошибка в стоимости бизнеса на 10% меняет "
            f"стоимость акций примерно на {leverage * 10:.0f}%."
        )
    return warnings


def scenario_probabilities(a: Assumptions, h: History) -> list[Probability]:
    bucket = size_bucket(h.revenue[-1], a.statistics)
    return [
        p_growth_at_least(_cagr(a.revenue_growth[:horizon]), horizon, bucket, a.statistics)
        for horizon in (3, 5)
    ]


def comparison_valuations(a: Assumptions, h: History) -> list[ComparisonValuation]:
    """Сбой сравнения не роняет основную оценку: он попадает в поле error."""
    result = []
    for scenario in a.comparison:
        variant = a.model_copy(
            update={
                "revenue_growth": scenario.revenue_growth,
                "maintenance_capex_pct": scenario.maintenance_capex_pct,
            }
        )
        try:
            valuation = evaluate(variant, h)
            check_valuation(valuation, h.symbol)
        except ValuationError as exc:
            result.append(
                ComparisonValuation(
                    growth_table=scenario.growth_table, fair_value=None, upside=None, error=str(exc)
                )
            )
            continue
        result.append(
            ComparisonValuation(
                growth_table=scenario.growth_table,
                fair_value=valuation.fair_value,
                upside=valuation.upside,
            )
        )
    return result


def build_report(
    a: Assumptions, h: History, params: ReverseParams = DEFAULT_REVERSE_PARAMS
) -> ValuationReport:
    # Основная оценка первой: вырожденная останавливает отчёт до дорогого обратного DCF.
    valuation = evaluate(a, h)
    check_valuation(valuation, h.symbol)
    reverse = [solve_implied_growth(a, h, path, params) for path in ("baseline", "flat")]
    implied = [item.probability for item in reverse if item.probability is not None]
    return ValuationReport(
        valuation=valuation,
        probabilities=[*scenario_probabilities(a, h), *implied],
        reverse=reverse,
        comparisons=comparison_valuations(a, h),
        warnings=[*_scale_warnings(a, h, params), *_valuation_warnings(a, valuation, params)],
    )
