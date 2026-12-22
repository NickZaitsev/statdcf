import pytest

from dcf.assumptions.baseline import build_baseline
from dcf.data.quality import DataIssue, QualityParams, assess
from dcf.schema import CompanyData, Fact, SecFacts
from tests.test_baseline import _data


def _fact(value: float) -> Fact:
    return Fact(value=value, period_end="2025-12-31", accession="a", filed="2026-02-20", tag="T")


def _issues(data: CompanyData, ev: float, share: float = 0.05) -> list[DataIssue]:
    return assess(data, build_baseline(data), ev, QualityParams(materiality_share=share))


def _leased(**changes: object) -> CompanyData:
    return _data(lease_obligations=[50.0] * 4, **changes)


def _complete() -> SecFacts:
    return SecFacts(cover_shares=_fact(100.0), loss_carryforward=_fact(0.0))


def test_threshold_is_inclusive_for_warnings() -> None:
    data = _leased().model_copy(update={"facts": _complete()})
    assert not _issues(data, 1000.0)[0].blocking
    assert _issues(data, 999.0)[0].blocking


def test_issue_without_exposure_is_dropped() -> None:
    data = _data().model_copy(update={"facts": _complete()})
    assert _issues(data, 1000.0) == []


def test_negative_ev_blocks_any_exposure() -> None:
    data = _leased().model_copy(update={"facts": _complete()})
    assert _issues(data, -5.0)[0].blocking


def test_split_of_leases_needs_only_one_side() -> None:
    facts = _complete().model_copy(update={"operating_leases": _fact(40.0)})
    assert _issues(_leased().model_copy(update={"facts": facts}), 1.0) == []


def test_visible_losses_are_bounded_by_tax() -> None:
    data = _data(pretax_income=[-100.0, 200.0, 250.0, 280.0])
    data = data.model_copy(update={"facts": SecFacts(cover_shares=_fact(100.0))})
    a = build_baseline(data)
    issue = _issues(data, 1e9)[0]
    assert issue.field == "opening_nol"
    assert issue.bound_musd == pytest.approx(100 * a.tax_rate)


def test_share_gap_is_valued_at_market() -> None:
    issue = _issues(_data(), 1e9)[0]
    assert issue.field == "shares"
    assert issue.bound_musd == pytest.approx(abs(4700 / 50 - 100) * 50)
