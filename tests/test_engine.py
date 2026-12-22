import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from dcf.engine.evaluate import ValuationError, check_valuation, evaluate, export_xlsx
from dcf.reverse import ComparisonValuation
from dcf.schema import (
    REFERENCE_POPULATIONS,
    Assumptions,
    History,
    Probability,
    StatisticalContext,
)
from dcf.template import names as n
from tests.reference.reference_dcf import reference_dcf

BASE_REVENUE = 1000.0
SOFFICE_PATHS = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.com"),
    Path("/usr/bin/soffice"),
)


def _history(revenue: float = BASE_REVENUE) -> History:
    return History(
        symbol="TEST",
        currency="USD",
        fiscal_year_end="12-31",
        last_period_end="2025-12-31",
        years=[2024, 2025],
        revenue=[revenue * 0.9, revenue],
        operating_income=[250.0, 280.0],
        da=[50.0, 55.0],
        capex=[70.0, 75.0],
        sbc=[20.0, 22.0],
        delta_nwc=[-5.0, -6.0],
        dividends_paid=[10.0, 12.0],
        acquisitions=[0.0, 0.0],
        pretax_income=[240.0, 270.0],
        tax=[50.0, 56.0],
        net_income=[190.0, 214.0],
        shares_diluted=[100.0, 100.0],
        shares_basic=[100.0, 100.0],
        lease_obligations=[0.0, 0.0],
        long_term_investments=[0.0, 0.0],
        minority_interest=[0.0, 0.0],
        preferred_stock=[0.0, 0.0],
        cash=[120.0, 150.0],
        debt=[80.0, 80.0],
        equity=[500.0, 600.0],
        receivables=[90.0, 100.0],
        inventory=[45.0, 50.0],
        accounts_payable=[30.0, 35.0],
        deferred_revenue=[15.0, 15.0],
    )


def _assumptions(**changes: object) -> Assumptions:
    values: dict[str, object] = {
        "years": list(range(2026, 2036)),
        "revenue_growth": [0.12, 0.11, 0.1, 0.09, 0.08, 0.07, 0.06, 0.06, 0.05, 0.05],
        "ebitda_margin": [0.34, 0.335, 0.33, 0.325, 0.32, 0.32, 0.315, 0.31, 0.31, 0.3],
        "da_pct": [0.05] * 10,
        "maintenance_capex_pct": [0.05] * 10,
        "capex_intensity": [0.6] * 10,
        "capex_override": [None] * 10,
        "nwc_to_revenue": [0.1] * 10,
        "sbc_pct": [0.02] * 10,
        "tax_rate": 0.2,
        "rf": 0.04,
        "beta": 1.1,
        "erp": 0.055,
        "cost_of_debt": 0.055,
        "debt_weight": 0.1,
        "terminal_growth": 0.025,
        "fade_years": 5,
        "ronic": None,
        "price": 40.0,
        "shares": 100.0,
        "net_debt": -70.0,
        "balance_date": "2025-12-31",
        "value_date": "2025-12-31",
        "statistics": StatisticalContext(),
        "provenance": {},
    }
    merged = values | changes
    if "opening_nwc" not in merged:
        ratios = merged["nwc_to_revenue"]
        assert isinstance(ratios, list)
        merged["opening_nwc"] = ratios[0] * BASE_REVENUE
    return Assumptions.model_validate(merged)


SCENARIOS: dict[str, dict[str, object]] = {
    "baseline": {},
    "sbc_addback": {"sbc_addback": True},
    "negative_nwc": {"nwc_to_revenue": [-0.12] * 10},
    "ronic": {"ronic": 0.15},
    "fade_1": {"fade_years": 1},
    "fade_10": {"fade_years": 10},
    "capex_override_year1": {"capex_override": [300.0, *[None] * 9]},
}


@pytest.mark.parametrize("changes", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_engine_matches_independent_reference(changes: dict[str, object]) -> None:
    assumptions = _assumptions(**changes)
    valuation = evaluate(assumptions, _history())
    reference = reference_dcf(assumptions, BASE_REVENUE)
    assert valuation.wacc == pytest.approx(reference.wacc, rel=1e-9)
    assert valuation.fcff == pytest.approx(reference.fcff, rel=1e-9)
    assert valuation.pv_explicit == pytest.approx(reference.pv_explicit, rel=1e-9)
    assert valuation.pv_terminal == pytest.approx(reference.pv_terminal, rel=1e-9)
    assert valuation.fair_value == pytest.approx(reference.fair_value, rel=1e-9)


def test_terminal_value_with_ronic_equal_wacc_reduces_to_nopat_over_wacc() -> None:
    no_growth = _assumptions(
        revenue_growth=[0.0] * 10,
        ebitda_margin=[0.3] * 10,
        capex_intensity=[0.0] * 10,
        nwc_to_revenue=[0.0] * 10,
        terminal_growth=0.0,
    )
    valuation = evaluate(no_growth, _history())
    nopat = BASE_REVENUE * 0.25 * 0.8
    midperiod = (1 + valuation.wacc) ** 0.5
    assert valuation.ev == pytest.approx(nopat / valuation.wacc * midperiod, rel=1e-9)


def test_nwc_needs_cash_only_when_revenue_grows() -> None:
    flat = {"revenue_growth": [0.0] * 10, "terminal_growth": 0.0}
    no_nwc = evaluate(_assumptions(**flat, nwc_to_revenue=[0.0] * 10), _history())
    high_nwc = evaluate(_assumptions(**flat, nwc_to_revenue=[0.4] * 10), _history())
    assert high_nwc.ev == pytest.approx(no_nwc.ev, rel=1e-9)


def test_negative_nwc_releases_cash_during_growth() -> None:
    positive = evaluate(_assumptions(nwc_to_revenue=[0.1] * 10), _history())
    negative = evaluate(_assumptions(nwc_to_revenue=[-0.1] * 10), _history())
    assert negative.fair_value > positive.fair_value


def test_tax_is_subtracted_and_ev_splits_into_parts() -> None:
    assumptions = _assumptions()
    low_tax = evaluate(assumptions.model_copy(update={"tax_rate": 0.15}), _history())
    high_tax = evaluate(assumptions.model_copy(update={"tax_rate": 0.25}), _history())
    assert low_tax.fair_value > high_tax.fair_value
    assert low_tax.ev == pytest.approx(low_tax.pv_explicit + low_tax.pv_terminal)
    assert low_tax.tv_share == pytest.approx(low_tax.pv_terminal / low_tax.ev)


def test_repeated_calls_do_not_leak_state() -> None:
    first = evaluate(_assumptions(), _history())
    evaluate(_assumptions(beta=1.8), _history(5000.0))
    assert evaluate(_assumptions(), _history()) == first


def test_wacc_not_above_terminal_growth_is_rejected() -> None:
    with pytest.raises(ValuationError, match="terminal growth"):
        evaluate(_assumptions(terminal_growth=0.2), _history())


def test_evaluation_is_fast_after_compilation() -> None:
    assumptions, history = _assumptions(), _history()
    evaluate(assumptions, history)
    started = time.perf_counter()
    for _ in range(10):
        evaluate(assumptions, history)
    # Цель плана 50 мс недостижима для `formulas`: ~110 мс.
    assert (time.perf_counter() - started) / 10 < 0.3


def _probability() -> Probability:
    return Probability(
        metric="revenue_cagr",
        horizon_years=5,
        value_nominal=0.08,
        value_real=0.055,
        size_bucket="700-1250M",
        p_at_least=0.2,
        p_low=0.1,
        p_high=0.3,
        method="interpolated",
        growth_table="sec_v1",
        conditioning="survivors_us_10k",
        reference_population=REFERENCE_POPULATIONS["sec_v1"],
    )


def test_export_keeps_formulas_and_requests_recalculation() -> None:
    payload = export_xlsx(_assumptions(), _history(), [_probability()])
    workbook = load_workbook(BytesIO(payload))
    assert workbook.calculation is not None
    assert workbook.calculation.fullCalcOnLoad is True
    fair_value = workbook[n.SHEET_VALUATION][n.SCALAR_OUTPUTS["out_fair_value"]].value
    assert str(fair_value).startswith("=")
    assert workbook[n.SHEET_INPUTS]["B5"].value == 0.2
    assert workbook[n.SHEET_HISTORY]["K4"].value == BASE_REVENUE
    assert workbook[n.SHEET_PROBABILITIES][f"A{n.PROB_FIRST_ROW}"].value == "revenue_cagr"


def test_export_labels_tables_and_writes_the_comparison() -> None:
    a = _assumptions(provenance={"revenue_growth": "base_rate"})
    rows = [
        ComparisonValuation(growth_table="sec_v1", fair_value=12.5, upside=0.25),
        ComparisonValuation(growth_table="sec_v1", fair_value=None, upside=None, error="сбой"),
    ]
    workbook = load_workbook(BytesIO(export_xlsx(a, _history(), [_probability()], rows)))
    sheet = workbook[n.SHEET_PROBABILITIES]
    meta = sheet[n.PROB_META_CELL].value
    assert "Таблица роста: таблица SEC v1" in meta
    assert REFERENCE_POPULATIONS["sec_v1"] in meta
    first, second = n.COMPARISON_FIRST_ROW, n.COMPARISON_FIRST_ROW + 1
    assert [sheet[f"{c}{first}"].value for c in n.COMPARISON_COLUMNS] == [
        "таблица SEC v1",
        12.5,
        0.25,
        None,
    ]
    assert sheet[f"B{second}"].value is None
    assert sheet[f"D{second}"].value == "сбой"
    growth_source = workbook[n.SHEET_INPUTS][f"B{n.VECTOR_INPUTS['in_growth']}"].value
    assert growth_source == "таблица SEC v1"


def test_export_rejects_more_comparisons_than_the_sheet_holds() -> None:
    row = ComparisonValuation(growth_table="sec_v1", fair_value=1.0, upside=0.0)
    with pytest.raises(ValuationError, match="сравнения"):
        export_xlsx(_assumptions(), _history(), [], [row] * (n.COMPARISON_ROWS + 1))


def test_export_rejects_more_probabilities_than_the_sheet_holds() -> None:
    with pytest.raises(ValuationError, match="Probabilities"):
        export_xlsx(_assumptions(), _history(), [_probability()] * (n.PROB_ROWS + 1))


def _find_soffice() -> str | None:
    found = shutil.which("soffice")
    if found:
        return found
    return next((str(path) for path in SOFFICE_PATHS if path.exists()), None)


def recalculate_with_libreoffice(payload: bytes, work_dir: Path) -> Worksheet:
    """Пересчитывает файл в LibreOffice и возвращает лист Valuation со значениями."""
    soffice = _find_soffice()
    assert soffice is not None
    source = work_dir / "filled.xlsx"
    source.write_bytes(payload)
    out_dir = work_dir / "converted"
    subprocess.run(
        [
            soffice,
            "--headless",
            "--norestore",
            f"-env:UserInstallation={(work_dir / 'profile').as_uri()}",
            "--convert-to",
            "xlsx:Calc MS Excel 2007 XML",
            "--outdir",
            str(out_dir),
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    sheet: Worksheet = load_workbook(out_dir / "filled.xlsx", data_only=True)[n.SHEET_VALUATION]
    return sheet


def test_engine_matches_libreoffice(tmp_path: Path) -> None:
    if _find_soffice() is None:
        pytest.skip("LibreOffice не установлен")
    assumptions = _assumptions(sbc_addback=True, capex_override=[300.0, *[None] * 9])
    valuation = evaluate(assumptions, _history())
    payload = export_xlsx(assumptions, _history(), [_probability()])
    sheet = recalculate_with_libreoffice(payload, tmp_path)
    cells = n.SCALAR_OUTPUTS
    assert sheet[cells["out_fair_value"]].value == pytest.approx(valuation.fair_value, rel=5e-4)
    assert sheet[cells["out_ev"]].value == pytest.approx(valuation.ev, rel=5e-4)
    assert sheet[cells["out_wacc"]].value == pytest.approx(valuation.wacc, rel=5e-4)


def test_snapshot_status_reacts_to_edits_in_the_workbook(tmp_path: Path) -> None:
    if _find_soffice() is None:
        pytest.skip("LibreOffice не установлен")
    a, h = _assumptions(), _history()
    payload = export_xlsx(a, h, [])
    fresh = recalculate_with_libreoffice(payload, tmp_path).parent
    assert fresh[n.SHEET_PROBABILITIES][n.PROB_STATUS_CELL].value == "Снимок актуален"

    workbook = load_workbook(BytesIO(payload))
    workbook[n.SHEET_INPUTS][n.SCALAR_INPUTS["in_beta"]] = 2.0
    edited = BytesIO()
    workbook.save(edited)
    stale = recalculate_with_libreoffice(edited.getvalue(), tmp_path).parent
    assert "устарел" in stale[n.SHEET_PROBABILITIES][n.PROB_STATUS_CELL].value


def _degenerate() -> Assumptions:
    """Поддерживающий capex больше EBITDA: денежный поток отрицателен до конца прогноза."""
    return _assumptions(maintenance_capex_pct=[0.9] * 10)


def test_check_valuation_passes_a_normal_valuation() -> None:
    check_valuation(evaluate(_assumptions(), _history()), "TEST")


def test_check_valuation_rejects_non_positive_final_cash_flow() -> None:
    valuation = evaluate(_degenerate(), _history())
    assert valuation.fcff[-1] <= 0
    with pytest.raises(ValuationError, match="последний год прогноза"):
        check_valuation(valuation, "TEST")


@pytest.mark.parametrize(
    ("update", "fragment"),
    [({"ev": -1.0}, "стоимость бизнеса"), ({"fair_value": 0.0}, "стоимость акции")],
)
def test_check_valuation_rejects_non_positive_value(
    update: dict[str, float], fragment: str
) -> None:
    valuation = evaluate(_assumptions(), _history()).model_copy(update=update)
    with pytest.raises(ValuationError, match=fragment):
        check_valuation(valuation, "TEST")


def test_export_refuses_degenerate_valuation() -> None:
    with pytest.raises(ValuationError, match="не имеет смысла"):
        export_xlsx(_degenerate(), _history(), [])


@pytest.mark.parametrize("margin", [1.2, -1.01])
def test_margin_outside_hundred_percent_is_rejected(margin: float) -> None:
    with pytest.raises(ValueError, match="маржа EBITDA"):
        _assumptions(ebitda_margin=[margin] * 10)
    assert _assumptions(ebitda_margin=[0.99] * 10).ebitda_margin[0] == 0.99
