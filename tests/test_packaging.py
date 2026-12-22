import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SMOKE = """
from tests_smoke import run
run()
"""
SMOKE_MODULE = """
from datetime import date
from pathlib import Path

import dcf
from dcf.baserates.loader import load_sales_growth
from dcf.engine.evaluate import evaluate, export_xlsx
from dcf.schema import Assumptions, History, StatisticalContext


def run():
    assert "site-packages" in dcf.__file__ or ".venv" in dcf.__file__ or "venv" in dcf.__file__
    assert load_sales_growth("sec_v1")
    history = History(
        symbol="T", currency="USD", fiscal_year_end="12-31", last_period_end=date(2025, 12, 31),
        years=[2025], revenue=[1000.0], operating_income=[250.0], da=[50.0], capex=[60.0],
        sbc=[10.0], delta_nwc=[0.0], dividends_paid=[0.0], pretax_income=[250.0], tax=[50.0],
        net_income=[200.0], shares_diluted=[100.0], shares_basic=[100.0], acquisitions=[0.0],
        lease_obligations=[0.0], long_term_investments=[0.0], minority_interest=[0.0],
        preferred_stock=[0.0], cash=[10.0], debt=[10.0], equity=[100.0],
        receivables=[10.0], inventory=[10.0], accounts_payable=[10.0], deferred_revenue=[0.0],
    )
    assumptions = Assumptions(
        years=list(range(2026, 2036)), revenue_growth=[0.05] * 10, ebitda_margin=[0.3] * 10,
        da_pct=[0.05] * 10, maintenance_capex_pct=[0.05] * 10, capex_intensity=[0.5] * 10,
        capex_override=[None] * 10, nwc_to_revenue=[0.1] * 10, opening_nwc=100.0,
        sbc_pct=[0.01] * 10, tax_rate=0.2, rf=0.04, beta=1.0, erp=0.05, cost_of_debt=0.05,
        debt_weight=0.1, terminal_growth=0.02, fade_years=5, ronic=None, price=10.0,
        shares=100.0, net_debt=0.0, balance_date=date(2025, 12, 31),
        value_date=date(2026, 1, 31), statistics=StatisticalContext(), provenance={},
    )
    assert evaluate(assumptions, history).fair_value > 0
    assert export_xlsx(assumptions, history, [])[:2] == b"PK"
    print("ok")
"""


def _build_wheel(out_dir: Path) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv не установлен")
    subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(out_dir)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=180,
    )
    return next(out_dir.glob("*.whl"))


def test_wheel_contains_runtime_resources(tmp_path: Path) -> None:
    names = zipfile.ZipFile(_build_wheel(tmp_path)).namelist()
    assert "dcf/resources/dcf_template.xlsx" in names
    assert {name for name in names if name.startswith("dcf/resources/base_rates/")} == {
        "dcf/resources/base_rates/sales_growth_sec_v1.csv"
    }


def test_installed_wheel_calculates_outside_the_checkout(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path / "dist")
    uv = shutil.which("uv")
    assert uv is not None
    venv = tmp_path / "venv"
    subprocess.run(
        [uv, "venv", str(venv), "--python", sys.executable],
        check=True,
        capture_output=True,
        timeout=120,
    )
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    requirements = tmp_path / "requirements.txt"
    subprocess.run(
        [
            uv,
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--output-file",
            str(requirements),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=120,
    )
    subprocess.run(
        [uv, "pip", "sync", "--python", str(python), str(requirements)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    subprocess.run(
        [uv, "pip", "install", "--no-deps", "--python", str(python), str(wheel)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    work = tmp_path / "work"
    work.mkdir()
    (work / "tests_smoke.py").write_text(SMOKE_MODULE, encoding="utf-8")
    done = subprocess.run(
        [str(python), "-c", SMOKE], cwd=work, capture_output=True, text=True, timeout=180
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().endswith("ok")
