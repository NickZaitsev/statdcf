"""Статистический baseline: консенсус на ближние годы, затем быстрый возврат к base rates."""

from collections.abc import Mapping
from itertools import pairwise
from statistics import mean, median
from typing import Any

from pydantic import ValidationError

from dcf.assumptions.params import DEFAULT_PARAMS, BaselineParams
from dcf.baserates.probability import base_growth, size_bucket
from dcf.schema import (
    FORECAST_YEARS,
    GROWTH_TABLE_LABELS,
    Assumptions,
    BridgeItem,
    CompanyData,
    Consensus,
    EquityBridge,
    Fact,
    GrowthScenario,
    GrowthTable,
    History,
    ProvenanceSource,
    SecFacts,
    StatisticalContext,
)

MIN_HISTORY_YEARS = 2
_SOURCE_FMP = "FMP"
_DTA_LOSS_TAG = "DeferredTaxAssetsOperatingLossCarryforwards"


class BaselineDataError(Exception):
    """Истории компании не хватает для расчёта или патч допущений некорректен."""


VALIDATION_NOTES: dict[GrowthTable, tuple[str, ...]] = {
    "sec_v1": (
        "База роста: таблица SEC v1. Она собрана на тех же годах, что и проверка v1, "
        "независимого подтверждения пока нет.",
    ),
}
NWC_VALIDATION_NOTE = "Проверка SEC v1: NWC на 5 лет проиграл неизменному уровню."
# Поля, из которых построено сравнение: после их правки оно уже не про ту же модель.
_COMPARISON_INPUTS = frozenset({"revenue_growth", "maintenance_capex_pct", "statistics"})


def _clip(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def _last[T](values: list[T], count: int) -> list[T]:
    return values[-count:]


def _growth_rates(revenue: list[float]) -> list[float]:
    return [now / then - 1 for then, now in pairwise(revenue)]


def _pct_of_revenue(series: list[float], h: History, window: int) -> float:
    pairs = zip(_last(series, window), _last(h.revenue, window), strict=True)
    return median(value / revenue for value, revenue in pairs)


def _eligible_consensus(
    consensus: Consensus, year: int, params: BaselineParams
) -> tuple[float, int] | None:
    if year not in consensus.years:
        return None
    index = consensus.years.index(year)
    if consensus.n_analysts[index] < params.min_analysts:
        return None
    return consensus.revenue[index], consensus.n_analysts[index]


def _revenue_growth(
    data: CompanyData, base: float, params: BaselineParams
) -> tuple[list[float], dict[str, ProvenanceSource], list[str]]:
    h = data.history
    rates = _growth_rates(h.revenue)
    window = _last(rates, params.growth_window_years)
    average = mean(window)
    notes = [f"Средний рост посчитан за {len(window)} лет истории."]
    if len(window) < params.growth_window_years:
        notes[0] += f" Правило плана требует {params.growth_window_years}: истории меньше."

    def statistical(k: float) -> float:
        return base + k * (average - base)

    first_year = h.years[-1] + 1
    year1 = _eligible_consensus(data.consensus, first_year, params)
    provenance: dict[str, ProvenanceSource] = {
        "revenue_growth": "base_rate",
        "revenue_growth.y1": "base_rate",
        "revenue_growth.y2": "base_rate",
        "revenue_growth.y3": "base_rate",
    }

    if year1 is None:
        growth1 = base + params.k_year1 * (rates[-1] - base)
        notes.append("Год 1: статистика, консенсуса нет или аналитиков меньше порога.")
    else:
        growth1 = year1[0] / h.revenue[-1] - 1
        provenance["revenue_growth.y1"] = "consensus"
        notes.append(f"Год 1: консенсус, аналитиков {year1[1]}.")

    medium_term = statistical(params.k_years_2_5)
    path = [growth1]
    previous = year1
    weights = (params.consensus_weight_year2, params.consensus_weight_year3)
    for number, weight in enumerate(weights, start=2):
        current = _eligible_consensus(data.consensus, first_year + number - 1, params)
        if previous is None or current is None:
            path.append(medium_term)
            notes.append(f"Год {number}: статистика, консенсуса нет или аналитиков меньше порога.")
        else:
            path.append(weight * (current[0] / previous[0] - 1) + (1 - weight) * medium_term)
            provenance[f"revenue_growth.y{number}"] = "consensus"
            notes.append(
                f"Год {number}: {weight:.0%} консенсуса и {1 - weight:.0%} статистики "
                f"(веса — допущение), аналитиков {current[1]}."
            )
        previous = current

    path += [medium_term] * (5 - len(path))
    path += [statistical(params.k_years_6_10)] * (FORECAST_YEARS - len(path))
    return path, provenance, notes


def last_ebitda_margin(h: History) -> float:
    return (h.operating_income[-1] + h.da[-1]) / h.revenue[-1]


def _margin_path(
    h: History, params: BaselineParams, sector_margin: float | None
) -> tuple[list[float], list[str]]:
    margins = [
        (income + da) / revenue
        for income, da, revenue in zip(h.operating_income, h.da, h.revenue, strict=True)
    ]
    window = _last(margins, params.margin_window_years)
    own_average = mean(window)
    notes = [f"Маржа: собственное среднее за {len(window)} лет истории."]
    target = own_average
    if sector_margin is not None:
        target = (
            params.margin_own_weight * own_average + (1 - params.margin_own_weight) * sector_margin
        )
    else:
        notes[0] += " Медианы сектора пока нет, поэтому она не участвует."
    start = margins[-1]
    path = [target + (start - target) * params.margin_phi**t for t in range(1, FORECAST_YEARS + 1)]
    return path, notes


def _tax_rate(h: History, params: BaselineParams) -> tuple[float, list[str]]:
    pairs = zip(
        _last(h.tax, params.tax_window_years),
        _last(h.pretax_income, params.tax_window_years),
        strict=True,
    )
    rates = [tax / pretax for tax, pretax in pairs if pretax > 0]
    if not rates:
        return params.tax_default, ["Налог: прибыли до налога не было, взята ставка из настроек."]
    return _clip(median(rates), params.tax_min, params.tax_max), []


def _nwc_levels(h: History, facts: SecFacts) -> list[float]:
    """Начисления вычитаем только за все годы сразу: иначе уровни нельзя сравнивать."""
    accrued = [facts.accrued_liabilities.get(year) for year in h.years]
    extra = [fact.value if fact is not None else 0.0 for fact in accrued]
    if None in accrued:
        extra = [0.0] * len(h.years)
    return [
        receivables + inventory - payable - deferred - liabilities
        for receivables, inventory, payable, deferred, liabilities in zip(
            h.receivables, h.inventory, h.accounts_payable, h.deferred_revenue, extra, strict=True
        )
    ]


def _nwc_path(
    h: History, levels: list[float], target: float, params: BaselineParams
) -> list[float]:
    """Уровень плавно идёт от факта к цели: скачок был бы ложным оттоком или притоком денег."""
    start = levels[-1] / h.revenue[-1]
    years = params.nwc_transition_years
    return [
        start + (target - start) * min(year, years) / years for year in range(1, FORECAST_YEARS + 1)
    ]


def _maintenance_path(
    h: History, da_pct: float, intensity: float, first_growth: float, params: BaselineParams
) -> tuple[list[float], list[str]]:
    """Первый год равен отчётному уровню capex, дальше путь идёт к долгосрочной норме."""
    reported = h.capex[-1] / h.revenue[-1]
    growth_share = max(first_growth, 0.0) / (1 + first_growth)
    start = max(reported - intensity * growth_share, 0.0)
    long_run = max(min(da_pct, _pct_of_revenue(h.capex, h, params.pct_window_years)), 0.0)
    path = [
        start * (1 - year / (FORECAST_YEARS - 1)) + long_run * year / (FORECAST_YEARS - 1)
        for year in range(FORECAST_YEARS)
    ]
    note = (
        f"Capex: первый год от отчётных {reported:.1%} выручки, "
        f"поддерживающий уровень идёт к {long_run:.1%} (допущение)."
    )
    return path, [note]


def _opening_nol(h: History, fact: Fact | None, tax_rate: float) -> tuple[float, list[str]]:
    if fact is not None:
        if fact.tag == _DTA_LOSS_TAG:
            # Тег хранит налоговый эффект убытков, а не их сумму.
            value = fact.value / tax_rate if tax_rate > 0 else 0.0
            return value, [f"Налоговые убытки: SEC, {fact.tag} / ставка налога, {value:,.0f} млн."]
        return fact.value, [f"Налоговые убытки: SEC, {fact.tag}, {fact.value:,.0f} млн."]
    losses = sum(max(-pretax, 0.0) for pretax in h.pretax_income)
    if not losses:
        return 0.0, ["Налоговые убытки: убытков в истории нет, начальный остаток 0."]
    return losses, [f"Налоговые убытки: оценка по убыткам в истории, {losses:,.0f} млн."]


def _nwc_to_revenue(
    h: History, levels: list[float], params: BaselineParams
) -> tuple[float, list[str]]:
    """Уровень операционного NWC: разовые потоки из отчёта о движении денег сюда не попадают."""
    ratios = [level / revenue for level, revenue in zip(levels, h.revenue, strict=True)]
    window = _last(ratios, params.nwc_window_years)
    center = median(window)
    deviation = median(abs(ratio - center) for ratio in window)
    threshold = max(params.nwc_outlier_mads * deviation, params.nwc_outlier_floor)
    outliers = [
        f"{year} ({ratio:.1%})"
        for year, ratio in zip(_last(h.years, len(window)), window, strict=True)
        if abs(ratio - center) > threshold
    ]
    notes = []
    if outliers:
        notes.append(
            f"NWC: проверьте годы {', '.join(outliers)}: они далеко от медианы {center:.1%}."
        )
    if len(window) < params.nwc_min_years:
        notes.append(f"NWC: медиана только за {len(window)} года, отраслевого значения пока нет.")
    value = _clip(center, params.nwc_to_revenue_min, params.nwc_to_revenue_max)
    if value != center:
        notes.append(f"NWC: медиана {center:.1%} ограничена значением {value:.1%}.")
    return value, notes


def _capex_intensity(h: History, params: BaselineParams) -> tuple[float, list[str]]:
    """Поглощения считаем реинвестициями: рост, купленный за деньги, не бесплатен.

    Сумма к сумме за окно, а не медиана годовых отношений: год с маленьким приростом выручки
    иначе даёт отношение у потолка, хотя денег на рост ушло немного.
    """
    window = params.capex_window_years
    deltas = [now - then for then, now in pairwise(h.revenue)]
    bought = [max(value, 0.0) for value in h.acquisitions[1:]]
    spent = [capex + purchase for capex, purchase in zip(h.capex[1:], bought, strict=True)]
    pairs = zip(_last(spent, window), _last(h.da[1:], window), _last(deltas, window), strict=True)
    growing = [(amount - da, delta) for amount, da, delta in pairs if delta > 0]
    notes = []
    share = sum(_last(bought, window)) / max(sum(_last(spent, window)), 1e-9)
    if share > params.acquisition_note_share:
        notes.append(f"Capex: поглощения занимают {share:.0%} вложений и входят в интенсивность.")
    if not growing:
        return params.capex_intensity_min, [
            *notes,
            "Capex: выручка не росла, интенсивность взята по минимуму.",
        ]
    value = sum(net for net, _ in growing) / sum(delta for _, delta in growing)
    return _clip(value, params.capex_intensity_min, params.capex_intensity_max), notes


def _ratio_jumps(name: str, years: list[int], values: list[float], limit: float) -> list[str]:
    problems = []
    for (year_then, then), (year_now, now) in pairwise(zip(years, values, strict=True)):
        ratio = now / then
        if ratio > limit or ratio < 1 / limit:
            problems.append(
                f"{name} с {year_then} на {year_now} изменилось в {ratio:,.3g} раза "
                f"({then:,.6g} → {now:,.6g})"
            )
    return problems


def _check_history(h: History, params: BaselineParams) -> None:
    """Год вне правдоподобных границ почти всегда ошибка тега или масштаба: цену не считаем."""
    problems = []
    for year, revenue, income, da in zip(h.years, h.revenue, h.operating_income, h.da, strict=True):
        margin = (income + da) / revenue
        if not params.history_margin_min <= margin <= params.history_margin_max:
            problems.append(f"маржа EBITDA {margin:.0%} в {year}")
        if income > revenue:
            problems.append(
                f"операционная прибыль больше выручки в {year} ({income:,.0f} > {revenue:,.0f})"
            )
    problems += _ratio_jumps("выручка", h.years, h.revenue, params.revenue_jump_max)
    for name, series in (
        ("разводнённое число акций", h.shares_diluted),
        ("базовое число акций", h.shares_basic),
    ):
        bad = [str(year) for year, value in zip(h.years, series, strict=True) if value <= 0]
        if bad:
            problems.append(f"{name} не положительное в {', '.join(bad)}")
        else:
            problems += _ratio_jumps(name, h.years, series, params.shares_jump_max)
    if problems:
        raise BaselineDataError(f"{h.symbol}: история непригодна: {'; '.join(problems)}")


def _investments(data: CompanyData) -> tuple[BridgeItem, BridgeItem]:
    """Вложения: долгосрочные бумаги и доли. Тег LongTermInvestments может включать доли."""
    h, facts = data.history, data.facts
    stakes, securities = facts.equity_stakes, facts.long_term_securities
    if stakes is None and securities is None:
        fallback = BridgeItem(
            value=h.long_term_investments[-1], source=f"{_SOURCE_FMP}, балансовая"
        )
        return fallback, BridgeItem(value=0.0, source="входит в долгосрочные вложения")
    stake_value = stakes.value if stakes is not None else 0.0
    stake_item = BridgeItem(value=stake_value, source=stakes.tag if stakes else "SEC: нет тега")
    if securities is None:
        return BridgeItem(value=0.0, source="SEC: нет тега"), stake_item
    value = securities.value
    if securities.tag == "LongTermInvestments":
        value = max(value - stake_value, 0.0)
    return BridgeItem(value=value, source=securities.tag), stake_item


def _finance_leases(data: CompanyData) -> tuple[float, str]:
    h, facts = data.history, data.facts
    leases = h.lease_obligations[-1]
    if facts.finance_leases is not None:
        return facts.finance_leases.value, facts.finance_leases.tag
    if facts.operating_leases is not None:
        return max(leases - facts.operating_leases.value, 0.0), f"{_SOURCE_FMP} минус SEC"
    return leases, f"{_SOURCE_FMP}: вся аренда, разделения нет"


def _equity_bridge(data: CompanyData) -> tuple[EquityBridge, list[str]]:
    h = data.history
    securities, stakes = _investments(data)
    finance_value, finance_source = _finance_leases(data)
    bridge = EquityBridge(
        cash=BridgeItem(value=h.cash[-1], source=_SOURCE_FMP),
        long_term_securities=securities,
        equity_stakes=stakes,
        financial_debt=BridgeItem(
            value=max(h.debt[-1] - h.lease_obligations[-1], 0.0),
            source=f"{_SOURCE_FMP}: долг без аренды",
        ),
        finance_leases=BridgeItem(value=finance_value, source=finance_source),
        minority_interest=BridgeItem(value=h.minority_interest[-1], source=_SOURCE_FMP),
        preferred=BridgeItem(value=h.preferred_stock[-1], source=_SOURCE_FMP),
    )
    notes = [
        "Мост к акциям: вложения и доли по балансовой стоимости, "
        "операционная аренда остаётся расходом в FCFF."
    ]
    return bridge, notes


def _shares(data: CompanyData, params: BaselineParams) -> tuple[float, list[str]]:
    h, cover = data.history, data.facts.cover_shares
    basic, diluted = h.shares_basic[-1], h.shares_diluted[-1]
    if cover is None:
        return diluted, ["Акции: обложки 10-K нет, взято среднее разводнённое число FMP."]
    if abs(cover.value / basic - 1) > params.cover_shares_tolerance:
        # Обычно это один класс акций у компании с несколькими классами.
        return diluted, [
            f"Акции: обложка 10-K ({cover.value:,.0f} млн) не похожа на FMP, взят FMP."
        ]
    return cover.value + max(diluted - basic, 0.0), [
        f"Акции: обложка 10-K от {cover.period_end} плюс разводнение по FMP."
    ]


def _statistics(params: BaselineParams, table: GrowthTable) -> StatisticalContext:
    return StatisticalContext(
        inflation=params.inflation,
        size_deflator=params.inflation_adj_to_2015,
        growth_table=table,
    )


def _comparison(
    data: CompanyData, params: BaselineParams, table: GrowthTable, da_pct: float, intensity: float
) -> tuple[GrowthScenario, str]:
    """Путь роста по другой таблице: остальные правила те же, иначе разница не про базу роста."""
    h, context = data.history, _statistics(params, table)
    base = base_growth(size_bucket(h.revenue[-1], context), params.growth_horizon_years, context)
    growth, _, _ = _revenue_growth(data, base, params)
    maintenance, _ = _maintenance_path(h, da_pct, intensity, growth[0], params)
    scenario = GrowthScenario(
        growth_table=table, revenue_growth=growth, maintenance_capex_pct=maintenance
    )
    note = (
        f"Сравнение: с {GROWTH_TABLE_LABELS[table]} базовый номинальный рост {base:.1%}; "
        "оценка по нему показана отдельно и не заменяет основную."
    )
    return scenario, note


def build_baseline(
    data: CompanyData,
    params: BaselineParams = DEFAULT_PARAMS,
    sector_margin: float | None = None,
) -> Assumptions:
    h, market = data.history, data.market
    if len(h.years) < MIN_HISTORY_YEARS:
        raise BaselineDataError(f"{h.symbol}: нужно минимум {MIN_HISTORY_YEARS} года истории")
    if min(h.revenue) <= 0:
        raise BaselineDataError(f"{h.symbol}: выручка в истории не положительная")
    if market.price <= 0 or h.shares_diluted[-1] <= 0:
        raise BaselineDataError(f"{h.symbol}: нет положительной цены или числа акций")
    _check_history(h, params)

    statistics = _statistics(params, params.growth_table)
    bucket = size_bucket(h.revenue[-1], statistics)
    base = base_growth(bucket, params.growth_horizon_years, statistics)
    growth, provenance, notes = _revenue_growth(data, base, params)
    label = GROWTH_TABLE_LABELS[params.growth_table]
    notes.insert(0, f"Корзина размера: {bucket}, базовый номинальный рост {base:.1%} ({label}).")
    notes.extend(VALIDATION_NOTES[params.growth_table])
    notes.append(NWC_VALIDATION_NOTE)

    margins, margin_notes = _margin_path(h, params, sector_margin)
    tax_rate, tax_notes = _tax_rate(h, params)
    intensity, capex_notes = _capex_intensity(h, params)
    levels = _nwc_levels(h, data.facts)
    nwc_to_revenue, nwc_notes = _nwc_to_revenue(h, levels, params)
    if not data.facts.accrued_liabilities or len(data.facts.accrued_liabilities) < len(h.years):
        nwc_notes.append("NWC: начисленных обязательств SEC нет за все годы, определение узкое.")
    da_pct = _pct_of_revenue(h.da, h, params.pct_window_years)
    maintenance, maintenance_notes = _maintenance_path(h, da_pct, intensity, growth[0], params)
    opening_nol, nol_notes = _opening_nol(h, data.facts.loss_carryforward, tax_rate)
    bridge, bridge_notes = _equity_bridge(data)
    shares, share_notes = _shares(data, params)
    notes += margin_notes + tax_notes + capex_notes + maintenance_notes + nwc_notes + nol_notes
    notes += bridge_notes + share_notes
    comparison: list[GrowthScenario] = []
    for table in dict.fromkeys(params.comparison_tables):
        if table != params.growth_table:
            scenario, comparison_note = _comparison(data, params, table, da_pct, intensity)
            comparison.append(scenario)
            notes.append(comparison_note)

    beta_source: ProvenanceSource = "market"
    if market.beta is None:
        beta = params.beta_default
        beta_source = "config"
        notes.append("Бета: FMP её не вернул, взято значение из настроек.")
    else:
        # Сжатие к 1,0 до ограничения: см. комментарий к `beta_raw_weight` в params.py.
        adjusted = params.beta_raw_weight * market.beta + (1 - params.beta_raw_weight)
        beta = _clip(adjusted, params.beta_min, params.beta_max)

    debt = bridge.interest_bearing_debt
    provenance |= {
        "years": "history",
        "ebitda_margin": "history",
        "da_pct": "history",
        "maintenance_capex_pct": "config",
        "capex_intensity": "history",
        "capex_override": "config",
        "nwc_to_revenue": "history",
        "opening_nwc": "history",
        "opening_nol": "history",
        "nol_usage_limit": "config",
        "sbc_pct": "history",
        "tax_rate": "history" if not tax_notes else "config",
        "rf": "market",
        "beta": beta_source,
        "erp": "config",
        "cost_of_debt": "market",
        "debt_weight": "market",
        "terminal_growth": "config",
        "fade_years": "config",
        "ronic": "config",
        "price": "market",
        "shares": "history",
        "net_debt": "history",
        "equity_bridge": "history",
        "dividends_per_share": "history",
        "sbc_addback": "config",
        "balance_date": "history",
        "value_date": "market",
        "statistics": "config",
    }
    return Assumptions(
        years=[h.years[-1] + offset for offset in range(1, FORECAST_YEARS + 1)],
        revenue_growth=growth,
        ebitda_margin=margins,
        da_pct=[da_pct] * FORECAST_YEARS,
        maintenance_capex_pct=maintenance,
        capex_intensity=[intensity] * FORECAST_YEARS,
        capex_override=[None] * FORECAST_YEARS,
        nwc_to_revenue=_nwc_path(h, levels, nwc_to_revenue, params),
        opening_nwc=levels[-1],
        opening_nol=opening_nol,
        sbc_pct=[_pct_of_revenue(h.sbc, h, params.pct_window_years)] * FORECAST_YEARS,
        tax_rate=tax_rate,
        rf=market.rf_10y,
        beta=beta,
        erp=params.erp,
        cost_of_debt=market.rf_10y + params.debt_spread,
        debt_weight=debt / (debt + market.market_cap),
        terminal_growth=min(params.terminal_growth_cap, market.rf_10y),
        fade_years=params.fade_years,
        ronic=None,
        price=market.price,
        shares=shares,
        net_debt=bridge.net_debt,
        equity_bridge=bridge,
        dividends_per_share=h.dividends_paid[-1] / shares,
        balance_date=h.last_period_end,
        value_date=market.as_of,
        statistics=statistics,
        comparison=comparison,
        provenance=provenance,
        notes=notes,
    )


def apply_overrides(a: Assumptions, patch: Mapping[str, Any]) -> Assumptions:
    """Частичный патч: источник каждого изменённого поля становится override."""
    protected = {"provenance", "notes"}
    unknown = sorted(set(patch) - (set(Assumptions.model_fields) - protected))
    if unknown:
        raise BaselineDataError(f"Неизвестные поля допущений: {', '.join(unknown)}")
    current = a.model_dump()
    changed = [name for name, value in patch.items() if current[name] != value]
    provenance = dict(a.provenance)
    for key in provenance:
        if key.split(".")[0] in changed:
            provenance[key] = "override"
    provenance.update(dict.fromkeys(changed, "override"))
    updated = current | dict(patch) | {"provenance": provenance}
    if _COMPARISON_INPUTS & set(changed) and "comparison" not in patch:
        updated["comparison"] = []
    try:
        return Assumptions.model_validate(updated)
    except ValidationError as exc:
        raise BaselineDataError(f"Некорректные допущения: {exc.error_count()} ошибок") from exc
