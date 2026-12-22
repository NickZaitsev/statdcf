import pytest

from dcf.engine.evaluate import ValuationError, evaluate
from tests.reference.reference_dcf import reference_dcf
from tests.test_engine import BASE_REVENUE, _assumptions, _history

FLAT = {"revenue_growth": [0.0] * 10, "terminal_growth": 0.0, "capex_intensity": [0.0] * 10}


def test_falling_sales_create_no_disposal_cash() -> None:
    a = _assumptions(
        revenue_growth=[-0.1, *[0.03] * 9],
        ebitda_margin=[0.3] * 10,
        capex_intensity=[2.0] * 10,
        nwc_to_revenue=[0.0] * 10,
    )
    revenue = BASE_REVENUE * 0.9
    ebit = revenue * 0.25
    expected = ebit * 0.8 + revenue * 0.05 - revenue * 0.05
    assert evaluate(a, _history()).fcff[0] == pytest.approx(expected)


def test_loss_gets_no_cash_tax_credit() -> None:
    a = _assumptions(
        **FLAT,
        ebitda_margin=[-0.05, *[0.3] * 9],
        nwc_to_revenue=[0.0] * 10,
    )
    assert evaluate(a, _history()).fcff[0] == pytest.approx(-100.0)


def test_loss_shelters_later_profit_within_the_limit() -> None:
    a = _assumptions(
        **FLAT,
        ebitda_margin=[-0.05, *[0.3] * 9],
        nwc_to_revenue=[0.0] * 10,
    )
    fcff = evaluate(a, _history()).fcff
    # EBIT 250: лимит 80% выше остатка 100, налог со 150 при ставке 20%.
    assert fcff[1] == pytest.approx(250 - 150 * 0.2)
    assert fcff[2] == pytest.approx(250 * 0.8)


def test_usage_limit_is_applied() -> None:
    a = _assumptions(
        **FLAT,
        ebitda_margin=[0.3] * 10,
        nwc_to_revenue=[0.0] * 10,
        opening_nol=1000.0,
        nol_usage_limit=0.5,
    )
    assert evaluate(a, _history()).fcff[0] == pytest.approx(250 - 125 * 0.2)


def test_leftover_loss_adds_finite_value_only() -> None:
    plain = _assumptions(**FLAT, ebitda_margin=[0.3] * 10, nwc_to_revenue=[0.0] * 10)
    sheltered = plain.model_copy(update={"opening_nol": 10_000.0})
    low = evaluate(plain, _history())
    high = evaluate(sheltered, _history())
    assert high.ev > low.ev
    # 10 000 убытков при ставке 20% стоят не больше 2 000.
    assert high.ev - low.ev < 2000


def test_negative_terminal_profit_is_rejected() -> None:
    a = _assumptions(ebitda_margin=[-0.05] * 10)
    with pytest.raises(ValuationError, match="вечная модель"):
        evaluate(a, _history())


def test_changing_nwc_ratio_costs_the_level_difference() -> None:
    a = _assumptions(**FLAT, ebitda_margin=[0.3] * 10, nwc_to_revenue=[0.1, *[0.4] * 9])
    fcff = evaluate(a, _history()).fcff
    assert fcff[0] - fcff[1] == pytest.approx(300.0)


def test_opening_nwc_is_honoured() -> None:
    a = _assumptions(**FLAT, ebitda_margin=[0.3] * 10, nwc_to_revenue=[0.1] * 10, opening_nwc=50.0)
    assert evaluate(a, _history()).fcff[0] == pytest.approx(200.0 - 50.0)


def test_negative_nwc_level_is_supported() -> None:
    a = _assumptions(nwc_to_revenue=[-0.1] * 10)
    h = _history()
    assert evaluate(a, h).fcff == pytest.approx(reference_dcf(a, BASE_REVENUE).fcff)
