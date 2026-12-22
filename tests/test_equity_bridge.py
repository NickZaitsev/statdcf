import pytest

from dcf.assumptions.baseline import build_baseline
from dcf.schema import Fact, SecFacts
from tests.test_baseline import _data


def _fact(value: float, tag: str = "T") -> Fact:
    return Fact(value=value, period_end="2025-12-31", accession="a", filed="2026-02-20", tag=tag)


def test_without_sec_all_leases_stay_in_debt_and_investments_come_from_fmp() -> None:
    a = build_baseline(
        _data(
            lease_obligations=[50.0] * 4,
            long_term_investments=[30.0] * 4,
            minority_interest=[5.0] * 4,
            preferred_stock=[7.0] * 4,
        )
    )
    assert a.net_debt == pytest.approx(300 + 5 + 7 - 200 - 30)


def test_cover_shares_add_dilution() -> None:
    data = _data(shares_basic=[98.0] * 4)
    data = data.model_copy(update={"facts": SecFacts(cover_shares=_fact(95.0))})
    assert build_baseline(data).shares == pytest.approx(97.0)


def test_cover_shares_of_one_class_are_rejected() -> None:
    data = _data().model_copy(update={"facts": SecFacts(cover_shares=_fact(40.0))})
    a = build_baseline(data)
    assert a.shares == 100.0
    assert any("не похожа" in note for note in a.notes)


def test_acquisitions_raise_capex_intensity() -> None:
    plain = build_baseline(_data()).capex_intensity[0]
    bought = build_baseline(_data(acquisitions=[0.0, 50.0, 50.0, 50.0]))
    assert bought.capex_intensity[0] > plain
    assert any("поглощения" in note for note in bought.notes)


def test_acquisition_proceeds_do_not_lower_intensity() -> None:
    plain = build_baseline(_data()).capex_intensity[0]
    sold = build_baseline(_data(acquisitions=[0.0, -50.0, -50.0, -50.0]))
    assert sold.capex_intensity[0] == plain


def test_accruals_narrow_nwc_only_when_every_year_is_present() -> None:
    plain = build_baseline(_data())
    full = {year: _fact(14.52) for year in (2022, 2023, 2024, 2025)}
    data = _data().model_copy(update={"facts": SecFacts(accrued_liabilities=full)})
    assert build_baseline(data).opening_nwc == pytest.approx(plain.opening_nwc - 14.52)

    partial = {2025: _fact(14.52)}
    data = _data().model_copy(update={"facts": SecFacts(accrued_liabilities=partial)})
    narrow = build_baseline(data)
    assert narrow.opening_nwc == pytest.approx(plain.opening_nwc)
    assert any("узкое" in note for note in narrow.notes)


def test_reported_losses_replace_the_estimate() -> None:
    fact = _fact(500.0, "OperatingLossCarryforwards")
    data = _data().model_copy(update={"facts": SecFacts(loss_carryforward=fact)})
    assert build_baseline(data).opening_nol == 500.0


def test_tax_effect_of_losses_is_grossed_up() -> None:
    fact = _fact(50.0, "DeferredTaxAssetsOperatingLossCarryforwards")
    data = _data().model_copy(update={"facts": SecFacts(loss_carryforward=fact)})
    a = build_baseline(data)
    assert a.opening_nol == pytest.approx(50.0 / a.tax_rate)
