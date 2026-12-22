"""Общие сценарии: API и CLI вызывают одни и те же функции."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from dcf.assumptions.baseline import apply_overrides, build_baseline
from dcf.data.adapter_fmp import load_company
from dcf.data.adapter_sec import load_sec_facts
from dcf.data.fmp import FmpClient
from dcf.data.quality import IncompleteDataError, assess
from dcf.data.sec import SecClient
from dcf.engine.evaluate import evaluate, export_xlsx
from dcf.reverse import ValuationReport, build_report
from dcf.schema import Assumptions, CompanyData, History


class BaselinePackage(BaseModel):
    symbol: str
    assumptions: Assumptions
    report: ValuationReport


def prepare_baseline(
    fmp: FmpClient, sec: SecClient, symbol: str
) -> tuple[CompanyData, Assumptions]:
    """Данные FMP и SEC, baseline и правило пропусков: один путь для API и CLI."""
    data = load_company(fmp, symbol)
    h = data.history
    facts = load_sec_facts(sec, h.symbol, h.last_period_end, h.years)
    data = data.model_copy(update={"facts": facts})
    assumptions = build_baseline(data)
    issues = assess(data, assumptions, evaluate(assumptions, h).ev)
    blocking = [issue for issue in issues if issue.blocking]
    if blocking:
        raise IncompleteDataError(h.symbol, blocking)
    notes = [f"Данные: {issue.reason}, граница {issue.bound_musd:,.0f} млн." for issue in issues]
    return data, assumptions.model_copy(update={"notes": [*assumptions.notes, *notes]})


def company_baseline(
    fmp: FmpClient, sec: SecClient, symbol: str, overrides: Mapping[str, Any] | None = None
) -> Assumptions:
    _, assumptions = prepare_baseline(fmp, sec, symbol)
    return apply_overrides(assumptions, overrides) if overrides else assumptions


def export_report(a: Assumptions, h: History, report: ValuationReport) -> bytes:
    return export_xlsx(a, h, report.probabilities, report.comparisons)


def build_package(
    fmp: FmpClient, sec: SecClient, symbol: str, overrides: Mapping[str, Any] | None = None
) -> tuple[BaselinePackage, bytes]:
    data, assumptions = prepare_baseline(fmp, sec, symbol)
    if overrides:
        assumptions = apply_overrides(assumptions, overrides)
    report = build_report(assumptions, data.history)
    package = BaselinePackage(symbol=data.history.symbol, assumptions=assumptions, report=report)
    return package, export_report(assumptions, data.history, report)
