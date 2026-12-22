"""Независимая сверка шаблона: те же формулы плана, написанные на Python отдельно от Excel.

Модуль живёт только в тестах. Продуктовый код считает DCF исключительно формулами шаблона.
"""

from dataclasses import dataclass

from dcf.schema import Assumptions


@dataclass(frozen=True)
class ReferenceResult:
    wacc: float
    fcff: list[float]
    pv_explicit: float
    pv_terminal: float
    ev: float
    fair_value: float


def reference_dcf(a: Assumptions, base_revenue: float) -> ReferenceResult:
    cost_of_equity = a.rf + a.beta * a.erp
    wacc = (1 - a.debt_weight) * cost_of_equity + a.debt_weight * a.cost_of_debt * (1 - a.tax_rate)
    nwc = a.opening_nwc
    losses = a.opening_nol

    def free_cash_flow(
        revenue: float, previous: float, index: int, capex: float | None
    ) -> tuple[float, float]:
        nonlocal nwc, losses
        ebitda = revenue * a.ebitda_margin[index]
        da = revenue * a.da_pct[index]
        ebit = ebitda - da
        used = min(losses, max(ebit, 0.0) * a.nol_usage_limit)
        losses += max(-ebit, 0.0) - used
        nopat = ebit - (max(ebit, 0.0) - used) * a.tax_rate
        if capex is None:
            growth_capex = a.capex_intensity[index] * max(revenue - previous, 0.0)
            capex = revenue * a.maintenance_capex_pct[index] + growth_capex
        addback = revenue * a.sbc_pct[index] if a.sbc_addback else 0.0
        level = a.nwc_to_revenue[index] * revenue
        delta_nwc, nwc = level - nwc, level
        return nopat + da + addback - capex - delta_nwc, ebit

    fcff: list[float] = []
    revenue = base_revenue
    for index in range(10):
        previous, revenue = revenue, revenue * (1 + a.revenue_growth[index])
        fcff.append(free_cash_flow(revenue, previous, index, a.capex_override[index])[0])

    pv_explicit = sum(flow / (1 + wacc) ** (i + 0.5) for i, flow in enumerate(fcff))

    last_growth = a.revenue_growth[-1]
    pv_fade = 0.0
    ebit = 0.0
    for year in range(1, a.fade_years + 1):
        growth = last_growth + (a.terminal_growth - last_growth) * year / a.fade_years
        previous, revenue = revenue, revenue * (1 + growth)
        flow, ebit = free_cash_flow(revenue, previous, -1, None)
        pv_fade += flow / (1 + wacc) ** (9.5 + year)

    ronic = a.ronic if a.ronic else wacc
    next_nopat = ebit * (1 - a.tax_rate) * (1 + a.terminal_growth)
    terminal = next_nopat * (1 - a.terminal_growth / ronic) / (wacc - a.terminal_growth)
    terminal += losses * a.tax_rate
    pv_terminal = pv_fade + terminal / (1 + wacc) ** (9.5 + a.fade_years)

    ev = pv_explicit + pv_terminal
    roll = max((a.value_date - a.balance_date).days, 0) / 365
    balance_value = (ev - a.net_debt) / a.shares
    return ReferenceResult(
        wacc=wacc,
        fcff=fcff,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        ev=ev,
        fair_value=balance_value * (1 + cost_of_equity) ** roll - a.dividends_per_share * roll,
    )
