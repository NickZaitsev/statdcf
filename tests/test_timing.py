from datetime import date

import pytest

from dcf.engine.evaluate import evaluate
from tests.reference.reference_dcf import reference_dcf
from tests.test_engine import BASE_REVENUE, _assumptions, _history


def test_later_value_date_rolls_the_price_at_cost_of_equity() -> None:
    a = _assumptions()
    later = a.model_copy(update={"value_date": date(2026, 12, 31)})
    base = evaluate(a, _history())
    rolled = evaluate(later, _history())
    assert rolled.fair_value == pytest.approx(base.fair_value * (1 + 0.04 + 1.1 * 0.055))
    assert rolled.ev == pytest.approx(base.ev)


def test_dividends_paid_since_the_balance_date_reduce_the_price() -> None:
    a = _assumptions(value_date=date(2026, 12, 31))
    paid = a.model_copy(update={"dividends_per_share": 2.0})
    assert evaluate(paid, _history()).fair_value == pytest.approx(
        evaluate(a, _history()).fair_value - 2.0
    )


def test_value_date_before_the_balance_date_does_not_discount_back() -> None:
    a = _assumptions(value_date=date(2025, 1, 1))
    assert evaluate(a, _history()).fair_value == pytest.approx(
        evaluate(_assumptions(), _history()).fair_value
    )


def test_cash_flows_are_discounted_at_mid_period() -> None:
    a = _assumptions()
    valuation = evaluate(a, _history())
    first = valuation.fcff[0] / (1 + valuation.wacc) ** 0.5
    later = sum(
        flow / (1 + valuation.wacc) ** (year + 0.5)
        for year, flow in enumerate(valuation.fcff)
        if year
    )
    assert valuation.pv_explicit == pytest.approx(first + later)


def test_engine_matches_reference_after_roll_forward() -> None:
    a = _assumptions(value_date=date(2026, 10, 29), dividends_per_share=1.5)
    assert evaluate(a, _history()).fair_value == pytest.approx(
        reference_dcf(a, BASE_REVENUE).fair_value
    )
