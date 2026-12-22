import pytest

from dcf.assumptions.baseline import (
    BaselineDataError,
    _maintenance_path,
    apply_overrides,
    build_baseline,
)
from dcf.assumptions.params import DEFAULT_PARAMS, BaselineParams
from dcf.baserates.probability import base_growth
from dcf.schema import (
    Assumptions,
    CompanyData,
    Consensus,
    History,
    MarketData,
    StatisticalContext,
)


@pytest.mark.parametrize(
    "reported", [0.01, 0.035, 0.071, 0.13, 0.3333333333333333, 5.9130043164931513e-05]
)
def test_zero_long_run_maintenance_stays_nonnegative(reported: float) -> None:
    h = _history(capex=[reported * value for value in [1000, 1100, 1320, 1452]])
    path, _ = _maintenance_path(h, 0.0, 0.0, 0.05, DEFAULT_PARAMS)
    assert path[0] == pytest.approx(reported)
    assert path[-1] == 0.0
    assert all(0 <= value <= reported for value in path)


def _history(**changes: object) -> History:
    values: dict[str, object] = {
        "symbol": "TEST",
        "currency": "USD",
        "fiscal_year_end": "12-31",
        "last_period_end": "2025-12-31",
        "years": [2022, 2023, 2024, 2025],
        "revenue": [1000.0, 1100.0, 1320.0, 1452.0],
        "operating_income": [200.0, 220.0, 264.0, 290.4],
        "da": [50.0, 55.0, 66.0, 72.6],
        "capex": [60.0, 95.0, 110.0, 112.6],
        "sbc": [10.0, 22.0, 13.2, 29.04],
        "delta_nwc": [-10.0, -11.0, -13.2, -14.52],
        "dividends_paid": [20.0, 20.0, 25.0, 30.0],
        "acquisitions": [0.0, 0.0, 0.0, 0.0],
        "pretax_income": [190.0, 200.0, 250.0, 280.0],
        "tax": [40.0, 44.0, 50.0, 70.0],
        "net_income": [150.0, 156.0, 200.0, 210.0],
        "shares_diluted": [100.0, 100.0, 100.0, 100.0],
        "shares_basic": [100.0, 100.0, 100.0, 100.0],
        "lease_obligations": [0.0, 0.0, 0.0, 0.0],
        "long_term_investments": [0.0, 0.0, 0.0, 0.0],
        "minority_interest": [0.0, 0.0, 0.0, 0.0],
        "preferred_stock": [0.0, 0.0, 0.0, 0.0],
        "cash": [100.0, 100.0, 100.0, 200.0],
        "debt": [300.0, 300.0, 300.0, 300.0],
        "equity": [500.0, 500.0, 500.0, 500.0],
        "receivables": [100.0, 110.0, 132.0, 145.2],
        "inventory": [50.0, 55.0, 66.0, 72.6],
        "accounts_payable": [40.0, 44.0, 52.8, 58.08],
        "deferred_revenue": [10.0, 11.0, 13.2, 14.52],
    }
    return History.model_validate(values | changes)


def _data(
    consensus: Consensus | None = None, beta: float | None = 1.2, **changes: object
) -> CompanyData:
    return CompanyData(
        history=_history(**changes),
        market=MarketData(
            price=50.0,
            market_cap=4700.0,
            beta=beta,
            sector="Industrials",
            industry="Machinery",
            rf_10y=0.04,
            as_of="2026-10-29",
        ),
        consensus=consensus or Consensus(years=[], revenue=[], ebitda=[], n_analysts=[]),
    )


def _consensus(analysts: tuple[int, ...]) -> Consensus:
    count = len(analysts)
    return Consensus(
        years=[2026, 2027, 2028][:count],
        revenue=[1600.0, 1800.0, 1890.0][:count],
        ebitda=[None] * count,
        n_analysts=list(analysts),
    )


def test_growth_path_follows_plan_rule_with_consensus() -> None:
    a = build_baseline(_data(_consensus((5, 4))))
    base = base_growth("700-1250M", 5, StatisticalContext())
    assert a.years == list(range(2026, 2036))
    average = (0.10 + 0.20 + 0.10) / 3
    year_3 = base + 0.19 * (average - base)
    assert a.revenue_growth[0] == pytest.approx(1600 / 1452 - 1)
    assert a.revenue_growth[1] == pytest.approx(0.7 * (1800 / 1600 - 1) + 0.3 * year_3)
    assert a.revenue_growth[2:5] == pytest.approx([year_3] * 3)
    assert a.revenue_growth[5:] == pytest.approx([base + 0.10 * (average - base)] * 5)
    assert a.provenance["revenue_growth.y1"] == "consensus"
    assert a.provenance["revenue_growth.y2"] == "consensus"
    assert a.provenance["revenue_growth.y3"] == "base_rate"
    assert any("аналитиков 5" in note for note in a.notes)


def test_year_three_blends_consensus_with_statistics() -> None:
    a = build_baseline(_data(_consensus((5, 4, 3))))
    medium_term = a.revenue_growth[3]
    assert a.revenue_growth[2] == pytest.approx(0.4 * (1890 / 1800 - 1) + 0.6 * medium_term)
    assert a.revenue_growth[4] == pytest.approx(medium_term)
    assert a.provenance["revenue_growth.y3"] == "consensus"
    assert any(note.startswith("Год 3: 40% консенсуса") for note in a.notes)


def test_year_three_falls_back_when_analysts_are_too_few() -> None:
    a = build_baseline(_data(_consensus((5, 4, 2))))
    assert a.revenue_growth[2] == pytest.approx(a.revenue_growth[3])
    assert a.provenance["revenue_growth.y3"] == "base_rate"


def test_year_growth_needs_consensus_for_both_adjacent_years() -> None:
    a = build_baseline(_data(_consensus((5, 2, 5))))
    assert a.revenue_growth[1:3] == pytest.approx([a.revenue_growth[3]] * 2)
    assert a.provenance["revenue_growth.y2"] == "base_rate"
    assert a.provenance["revenue_growth.y3"] == "base_rate"


def test_too_few_analysts_fall_back_to_statistics() -> None:
    a = build_baseline(_data(_consensus((2, 2))))
    base = base_growth("700-1250M", 5, StatisticalContext())
    assert a.revenue_growth[0] == pytest.approx(base + 0.30 * (0.10 - base))
    assert a.revenue_growth[1] == pytest.approx(a.revenue_growth[2])
    assert a.provenance["revenue_growth.y1"] == "base_rate"


def test_margin_decays_from_last_year_towards_own_average() -> None:
    a = build_baseline(_data())
    start, target = 0.25, 0.25
    assert a.ebitda_margin == pytest.approx(
        [target + (start - target) * 0.9**t for t in range(1, 11)]
    )

    data = _data(operating_income=[100.0, 110.0, 132.0, 290.4])
    margins = [0.15, 0.15, 0.15, 0.25]
    target = sum(margins) / 4
    a = build_baseline(data)
    assert a.ebitda_margin[0] == pytest.approx(target + (0.25 - target) * 0.9)
    assert a.ebitda_margin[9] == pytest.approx(target + (0.25 - target) * 0.9**10)


def test_sector_margin_takes_half_weight() -> None:
    a = build_baseline(_data(), sector_margin=0.35)
    assert a.ebitda_margin[-1] == pytest.approx(0.30 + (0.25 - 0.30) * 0.9**10)


def test_percentages_use_median_of_last_three_years() -> None:
    a = build_baseline(_data())
    assert a.da_pct == pytest.approx([0.05] * 10)
    assert a.sbc_pct == pytest.approx([0.02] * 10)


def test_nwc_ratio_is_median_of_operating_balance_sheet_level() -> None:
    a = build_baseline(_data())
    assert a.nwc_to_revenue == pytest.approx([0.10] * 10)
    assert a.provenance["nwc_to_revenue"] == "history"
    assert not any("проверьте" in note for note in a.notes)


def test_one_off_cash_flow_items_do_not_affect_nwc() -> None:
    one_offs = build_baseline(_data(delta_nwc=[-10.0, -500.0, -700.0, -900.0]))
    assert one_offs.nwc_to_revenue == pytest.approx([0.10] * 10)


def test_negative_nwc_ratio_is_kept() -> None:
    a = build_baseline(_data(deferred_revenue=[300.0, 330.0, 396.0, 435.6]))
    assert a.nwc_to_revenue == pytest.approx([-0.19] * 10)


@pytest.mark.parametrize(
    ("receivables", "expected"),
    [(3000.0, 0.40), (-3000.0, -0.25)],
)
def test_nwc_ratio_is_clipped(receivables: float, expected: float) -> None:
    a = build_baseline(_data(receivables=[receivables] * 4))
    assert a.nwc_to_revenue[4:] == pytest.approx([expected] * 6)
    assert any("ограничена" in note for note in a.notes)


def test_nwc_outlier_is_flagged_and_stays_in_the_sample() -> None:
    a = build_baseline(_data(receivables=[100.0, 110.0, 132.0, 450.0]))
    start = (450 + 72.6 - 58.08 - 14.52) / 1452
    assert a.nwc_to_revenue[0] == pytest.approx(start + (0.10 - start) / 5)
    assert a.nwc_to_revenue[4:] == pytest.approx([0.10] * 6)
    assert a.opening_nwc == pytest.approx(450 + 72.6 - 58.08 - 14.52)
    assert any("2025" in note and "NWC" in note for note in a.notes)


def test_short_nwc_history_is_disclosed() -> None:
    last_two = {name: getattr(_history(), name)[-2:] for name in _SERIES}
    a = build_baseline(_data(years=[2024, 2025], **last_two))
    assert any("NWC: медиана только за 2" in note for note in a.notes)


@pytest.mark.parametrize(
    ("tax", "expected"),
    [
        ([20.0, 20.0, 25.0, 28.0], 0.15),
        ([100.0, 100.0, 125.0, 140.0], 0.26),
    ],
)
def test_tax_rate_is_clipped(tax: list[float], expected: float) -> None:
    assert build_baseline(_data(tax=tax)).tax_rate == expected


def test_tax_defaults_when_company_has_no_pretax_profit() -> None:
    a = build_baseline(_data(pretax_income=[-1.0, -2.0, -3.0, -4.0]))
    assert a.tax_rate == DEFAULT_PARAMS.tax_default
    assert a.provenance["tax_rate"] == "config"


def test_capex_intensity_is_sum_over_sum_and_ignores_falling_revenue() -> None:
    a = build_baseline(_data())
    assert a.capex_intensity == pytest.approx([(40 + 44 + 40) / (100 + 220 + 132)] * 10)
    assert build_baseline(_data(capex=[60.0, 900.0, 900.0, 900.0])).capex_intensity[0] == 2.0

    falling = _data(revenue=[1452.0, 1320.0, 1200.0, 1100.0])
    assert build_baseline(falling).capex_intensity == [0.0] * 10


def test_small_revenue_steps_do_not_push_capex_intensity_to_cap() -> None:
    # Медиана годовых отношений здесь была бы 8,0 и упёрлась бы в потолок 2,0.
    a = build_baseline(_data(revenue=[1000.0, 1005.0, 1010.0, 1111.0]))
    assert a.capex_intensity[0] == pytest.approx((40 + 44 + 40) / 111)


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"operating_income": [200.0, 1500.0, 264.0, 290.4]}, "маржа EBITDA 141% в 2023"),
        ({"operating_income": [200.0, 220.0, -1500.0, 290.4]}, "маржа EBITDA -109% в 2024"),
        (
            {"operating_income": [200.0, 1150.0, 264.0, 290.4], "da": [50.0, -100.0, 66.0, 72.6]},
            "операционная прибыль больше выручки в 2023",
        ),
        ({"revenue": [1000.0, 1100.0, 330.0, 1452.0]}, "выручка с 2023 на 2024"),
        ({"revenue": [300.0, 1100.0, 1320.0, 1452.0]}, "выручка с 2022 на 2023"),
        (
            {"shares_diluted": [100.0, 100.0, 0.1, 100.0]},
            "разводнённое число акций с 2023 на 2024",
        ),
        ({"shares_basic": [100.0, 0.0, 100.0, 100.0]}, "базовое число акций не положительное"),
    ],
)
def test_broken_history_blocks_baseline(changes: dict[str, object], fragment: str) -> None:
    with pytest.raises(BaselineDataError, match="история непригодна") as error:
        build_baseline(_data(**changes))
    assert fragment in str(error.value)


def test_history_just_inside_gates_passes() -> None:
    a = build_baseline(
        _data(
            revenue=[1000.0, 2990.0, 2990.0, 2990.0],
            operating_income=[200.0, 220.0, 264.0, 2900.0],
            da=[50.0, 55.0, 66.0, 90.0],
            shares_diluted=[100.0, 100.0, 100.0, 2.1],
            shares_basic=[100.0, 100.0, 100.0, 2.1],
        )
    )
    assert a.ebitda_margin[0] <= 1.0


@pytest.mark.parametrize(
    ("beta", "expected"),
    # Сначала сжатие Блюма к 1,0, потом ограничение: 0,4 → 0,598 → 0,6; 3,0 → 2,34 → 2,0.
    [(1.5, 1.335), (0.7, 0.799), (0.4, 0.6), (3.0, 2.0), (None, 1.0)],
)
def test_beta_is_blume_adjusted_clipped_or_defaulted(beta: float | None, expected: float) -> None:
    assert build_baseline(_data(beta=beta)).beta == pytest.approx(expected)


def test_raw_weight_one_keeps_raw_beta() -> None:
    params = BaselineParams(beta_raw_weight=1.0)
    assert build_baseline(_data(beta=1.5), params).beta == pytest.approx(1.5)


def test_discount_rate_and_capital_structure() -> None:
    a = build_baseline(_data())
    assert a.cost_of_debt == pytest.approx(0.055)
    assert a.debt_weight == pytest.approx(300 / 5000)
    assert a.terminal_growth == 0.025
    assert a.net_debt == 100.0
    assert a.ronic is None


def test_terminal_growth_never_exceeds_risk_free_rate() -> None:
    data = _data()
    low_rate = data.market.model_copy(update={"rf_10y": 0.015})
    a = build_baseline(data.model_copy(update={"market": low_rate}))
    assert a.terminal_growth == 0.015


def test_provenance_covers_every_field() -> None:
    a = build_baseline(_data(_consensus((5, 5))))
    # Сценарий сравнения сам подписан своей таблицей роста и в оценку не входит.
    meta = {"provenance", "notes", "comparison"}
    assert set(Assumptions.model_fields) - meta <= set(a.provenance)


def test_short_history_window_is_disclosed() -> None:
    assert any("за 3 лет" in note for note in build_baseline(_data()).notes)


def test_one_year_of_history_is_rejected() -> None:
    data = _data(
        **{name: [1.0] for name in History.model_fields if name in _SERIES},
        years=[2025],
    )
    with pytest.raises(BaselineDataError, match="истории"):
        build_baseline(data)


_SERIES = (
    "revenue",
    "operating_income",
    "da",
    "capex",
    "sbc",
    "delta_nwc",
    "dividends_paid",
    "acquisitions",
    "shares_basic",
    "lease_obligations",
    "long_term_investments",
    "minority_interest",
    "preferred_stock",
    "pretax_income",
    "tax",
    "net_income",
    "shares_diluted",
    "cash",
    "debt",
    "equity",
    "receivables",
    "inventory",
    "accounts_payable",
    "deferred_revenue",
)


def test_overrides_change_only_named_fields() -> None:
    a = build_baseline(_data(_consensus((5, 5))))
    patched = apply_overrides(
        a, {"revenue_growth": [0.2] * 10, "tax_rate": a.tax_rate, "beta": 1.5}
    )
    assert patched.revenue_growth == [0.2] * 10
    assert patched.provenance["revenue_growth"] == "override"
    assert patched.provenance["revenue_growth.y1"] == "override"
    assert patched.provenance["beta"] == "override"
    assert patched.provenance["tax_rate"] == "history"
    assert patched.ebitda_margin == a.ebitda_margin


def test_override_validation() -> None:
    a = build_baseline(_data())
    with pytest.raises(BaselineDataError, match="Неизвестные"):
        apply_overrides(a, {"phi": 0.95})
    with pytest.raises(BaselineDataError, match="Некорректные"):
        apply_overrides(a, {"revenue_growth": [0.2] * 9})


def test_validation_status_is_stated_in_the_notes() -> None:
    notes = build_baseline(_data()).notes
    assert any("База роста: таблица SEC v1" in note for note in notes)
    assert any("Проверка SEC v1: NWC" in note for note in notes)


def test_comparison_skips_the_main_table_and_can_be_disabled() -> None:
    assert build_baseline(_data()).comparison == []
    same = BaselineParams(growth_table="sec_v1", comparison_tables=("sec_v1",))
    assert build_baseline(_data(), same).comparison == []
