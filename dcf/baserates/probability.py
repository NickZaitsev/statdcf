"""Вероятности роста выручки по таблице контекста: только то, что таблица действительно даёт."""

import math
from itertools import pairwise
from typing import Literal

from dcf.baserates.loader import SalesGrowthRow, load_sales_growth
from dcf.schema import (
    GROWTH_FLOOR,
    REFERENCE_POPULATIONS,
    Conditioning,
    GrowthTable,
    Probability,
    StatisticalContext,
)

PERCENT = 100.0
_THRESHOLD_15 = 0.15
_THRESHOLD_25 = 0.25
# Таблица округлена до 0.1%: 0.0% значит «меньше 0.05%», а не невозможность.
_ROUNDING = 0.0005
_ANCHOR_TOLERANCE = 1e-9

Method = Literal["empirical", "interpolated", "bounds"]

_CONDITIONING: dict[GrowthTable, Conditioning] = {
    "sec_v1": "survivors_us_10k",
}


def _row(bucket: str, horizon: int, table: GrowthTable) -> SalesGrowthRow:
    for row in load_sales_growth(table):
        if row.bucket == bucket and row.horizon_years == horizon:
            return row
    raise ValueError(f"Нет base rate: корзина {bucket!r}, горизонт {horizon}")


def to_real(nominal: float, inflation: float) -> float:
    return (1 + nominal) / (1 + inflation) - 1


def to_nominal(real: float, inflation: float) -> float:
    return (1 + real) * (1 + inflation) - 1


def size_bucket(revenue_musd: float, context: StatisticalContext) -> str:
    """Корзина с самой большой подходящей нижней границей."""
    revenue_2015 = max(revenue_musd, 0.0) / context.size_deflator
    rows = load_sales_growth(context.growth_table)
    eligible = [row for row in rows if row.size_min_musd <= revenue_2015]
    return max(eligible, key=lambda row: row.size_min_musd).bucket


def base_growth(bucket: str, horizon: int, context: StatisticalContext) -> float:
    """Медианный номинальный рост корзины основной таблицы: подмена здесь изменила бы оценку."""
    row = _row(bucket, horizon, context.growth_table)
    return to_nominal(row.median / PERCENT, context.inflation)


def _estimate(value: float, row: SalesGrowthRow) -> tuple[float | None, float, float, Method]:
    """Оценка и границы: (p, нижняя, верхняя, метод)."""
    median = row.median / PERCENT
    if value <= GROWTH_FLOOR:
        return 1.0, 1.0, 1.0, "empirical"
    if value < median - _ANCHOR_TOLERANCE:
        return None, 0.5, 1.0, "bounds"
    anchors = [
        (median, 0.5),
        (_THRESHOLD_15, row.p_ge_15 / PERCENT),
        (_THRESHOLD_25, row.p_ge_25 / PERCENT),
    ]
    for (x0, p0), (x1, p1) in pairwise(anchors):
        for x, p in ((x0, p0), (x1, p1)):
            if abs(value - x) <= _ANCHOR_TOLERANCE:
                return (p, p, p, "empirical") if p > 0 else (None, 0.0, _ROUNDING, "bounds")
        if value < x1:
            if p1 == 0:
                return None, 0.0, p0, "bounds"
            weight = (value - x0) / (x1 - x0)
            estimate = math.exp(math.log(p0) * (1 - weight) + math.log(p1) * weight)
            return estimate, p1, p0, "interpolated"
    return None, 0.0, max(anchors[-1][1], _ROUNDING), "bounds"


def p_growth_at_least(
    cagr_nominal: float,
    horizon: int,
    bucket: str,
    context: StatisticalContext,
    metric: str = "revenue_cagr",
) -> Probability:
    value_real = to_real(cagr_nominal, context.inflation)
    table = context.growth_table
    p_at_least, low, high, method = _estimate(value_real, _row(bucket, horizon, table))
    return Probability(
        metric=metric,
        horizon_years=horizon,
        value_nominal=cagr_nominal,
        value_real=value_real,
        size_bucket=bucket,
        p_at_least=p_at_least,
        p_low=low,
        p_high=high,
        method=method,
        growth_table=table,
        conditioning=_CONDITIONING[table],
        reference_population=REFERENCE_POPULATIONS[table],
    )
