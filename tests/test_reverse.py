import pytest

from dcf.engine.evaluate import ValuationError, evaluate
from dcf.reverse import (
    DEFAULT_REVERSE_PARAMS,
    ReverseParams,
    build_report,
    scenario_probabilities,
    solve_implied_growth,
)
from dcf.schema import Assumptions, GrowthScenario, History, StatisticalContext
from tests.test_engine import _assumptions, _history


def _at_price(a: Assumptions, h: History, growth: float) -> Assumptions:
    """Цена, при которой постоянный рост `growth` точно даёт рыночную оценку."""
    path = [a.revenue_growth[0], *[growth] * 9]
    price = evaluate(a.model_copy(update={"revenue_growth": path}), h).fair_value
    return a.model_copy(update={"price": price})


def test_bisection_recovers_growth_embedded_in_price() -> None:
    h = _history()
    a = _at_price(_assumptions(), h, 0.14)
    result = solve_implied_growth(a, h)
    assert result.status == "solved"
    assert result.implied_growth == pytest.approx(0.14, abs=2e-4)
    assert result.implied_cagr_10y == pytest.approx((1.12 * 1.14**9) ** 0.1 - 1, abs=2e-4)
    assert result.probability is None


def test_flat_margin_changes_the_answer() -> None:
    h = _history()
    declining = _assumptions(ebitda_margin=[0.335 - 0.01 * t for t in range(10)])
    a = _at_price(declining, h, 0.1)
    flat = solve_implied_growth(a, h, "flat")
    assert flat.status == "solved"
    assert flat.implied_growth is not None
    assert flat.implied_growth < 0.1


def _value_destroying(price: float) -> Assumptions:
    """Рост окупается только до нуля: дальше capex и оборотный капитал съедают стоимость."""
    return _assumptions(
        ebitda_margin=[0.2] * 10,
        capex_intensity=[3.0] * 10,
        nwc_to_revenue=[0.5] * 10,
        price=price,
    )


def test_root_of_a_decreasing_price_function_is_found() -> None:
    h = _history()
    a = _value_destroying(5.0)
    result = solve_implied_growth(a, h)
    assert result.status == "solved"
    assert result.implied_growth is not None
    assert 0 < result.implied_growth < 0.05
    assert _at_price(a, h, result.implied_growth).price == pytest.approx(5.0, abs=0.01)


def test_every_solution_round_trips_through_the_engine() -> None:
    h = _history()
    a = _at_price(_assumptions(), h, 0.2)
    result = solve_implied_growth(a, h)
    assert result.implied_growth is not None
    implied = _at_price(a, h, result.implied_growth)
    assert implied.price == pytest.approx(a.price, abs=DEFAULT_REVERSE_PARAMS.tolerance_usd)


def test_two_roots_are_reported_without_choosing_one() -> None:
    result = solve_implied_growth(_value_destroying(10.0), _history())
    assert result.status == "multiple_solutions"
    assert len(result.candidates) == 2
    assert result.implied_growth is None
    assert result.probability is None


@pytest.mark.parametrize("price", [0.0001, 1_000_000.0])
def test_no_sign_change_is_inconclusive_not_a_proof(price: float) -> None:
    result = solve_implied_growth(_assumptions(price=price), _history())
    assert result.status == "inconclusive"
    assert result.implied_growth is None
    assert result.probability is None


def test_evaluation_budget_is_reported() -> None:
    h = _history()
    a = _at_price(_assumptions(), h, 0.1337)
    params = ReverseParams(max_evaluations=5)
    assert solve_implied_growth(a, h, params=params).status == "not_converged"


def test_scenario_probabilities_cover_required_horizons() -> None:
    rows = scenario_probabilities(_assumptions(), _history())
    assert [row.horizon_years for row in rows] == [3, 5]
    assert rows[0].value_nominal == pytest.approx((1.12 * 1.11 * 1.1) ** (1 / 3) - 1)


def test_scale_warning_is_a_flag_for_implausible_size() -> None:
    a = _assumptions()
    assert not build_report(a, _history()).warnings
    huge = build_report(a, _history(DEFAULT_REVERSE_PARAMS.largest_revenue_musd))
    assert len(huge.warnings) == 2


def test_report_values_the_comparison_with_the_same_template() -> None:
    h = _history()
    a = _assumptions()
    variant_growth = [value + 0.03 for value in a.revenue_growth]
    scenario = GrowthScenario(
        growth_table="sec_v1",
        revenue_growth=variant_growth,
        maintenance_capex_pct=a.maintenance_capex_pct,
    )
    report = build_report(a.model_copy(update={"comparison": [scenario]}), h)
    [comparison] = report.comparisons
    expected = evaluate(a.model_copy(update={"revenue_growth": variant_growth}), h)
    assert comparison.growth_table == "sec_v1"
    assert comparison.fair_value == pytest.approx(expected.fair_value)
    assert comparison.upside == pytest.approx(expected.upside)
    assert report.valuation == evaluate(a, h)


def test_failed_comparison_does_not_break_the_main_valuation() -> None:
    h = _history()
    a = _assumptions()
    broken = GrowthScenario(
        growth_table="sec_v1",
        revenue_growth=[-1.5] * 10,
        maintenance_capex_pct=a.maintenance_capex_pct,
    )
    report = build_report(a.model_copy(update={"comparison": [broken]}), h)
    [comparison] = report.comparisons
    assert comparison.fair_value is None
    assert comparison.error is not None
    assert report.valuation.fair_value > 0


def test_custom_inflation_reaches_every_report_branch() -> None:
    h = _history()
    a = _at_price(_assumptions(), h, 0.1)
    custom = a.model_copy(update={"statistics": StatisticalContext(inflation=0.05)})
    report = build_report(custom, h)
    for probability in report.probabilities:
        expected = (1 + probability.value_nominal) / 1.05 - 1
        assert probability.value_real == pytest.approx(expected)


def test_report_refuses_degenerate_valuation() -> None:
    a = _assumptions(maintenance_capex_pct=[0.9] * 10)
    with pytest.raises(ValuationError, match="не имеет смысла"):
        build_report(a, _history())


def test_degenerate_comparison_gets_an_error_row() -> None:
    a = _assumptions()
    heavy = GrowthScenario(
        growth_table="sec_v1",
        revenue_growth=a.revenue_growth,
        maintenance_capex_pct=[0.9] * 10,
    )
    report = build_report(a.model_copy(update={"comparison": [heavy]}), _history())
    [comparison] = report.comparisons
    assert comparison.fair_value is None
    assert comparison.error is not None
    assert "не имеет смысла" in comparison.error


def test_leverage_warning_names_the_amplification() -> None:
    a = _assumptions(net_debt=2000.0, price=10.0)
    report = build_report(a, _history())
    [warning] = [text for text in report.warnings if "Чистый долг" in text]
    assert "примерно на 30%" in warning


def test_terminal_share_above_one_is_a_warning_not_a_block() -> None:
    # Тяжёлый capex в первые годы: явный период отрицателен, хвост положителен.
    capex = [0.6] * 5 + [0.05] * 5
    report = build_report(_assumptions(maintenance_capex_pct=capex), _history())
    assert report.valuation.tv_share > 1
    assert any("Доля терминальной стоимости" in text for text in report.warnings)
