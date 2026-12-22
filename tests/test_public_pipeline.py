from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from dcf.api.app import create_app
from dcf.cli import main
from dcf.data.cache import DiskCache, QuotaCounter
from dcf.data.fmp import FmpClient
from dcf.data.sec import SecClient


def _fmp_response(request: httpx.Request) -> httpx.Response:
    endpoint = request.url.path.rsplit("/", 1)[-1]
    income, cash_flows, balances = [], [], []
    for year, revenue in [(2023, 800_000_000), (2024, 900_000_000), (2025, 1_000_000_000)]:
        fiscal_year = {"fiscalYear": str(year)}
        income.append(
            fiscal_year
            | {
                "date": f"{year}-12-31",
                "reportedCurrency": "USD",
                "revenue": revenue,
                "operatingIncome": revenue * 0.25,
                "incomeBeforeTax": revenue * 0.24,
                "incomeTaxExpense": revenue * 0.05,
                "netIncome": revenue * 0.19,
                "weightedAverageShsOutDil": 100_000_000,
                "weightedAverageShsOut": 100_000_000,
            }
        )
        cash_flows.append(
            fiscal_year
            | {
                "depreciationAndAmortization": revenue * 0.05,
                "capitalExpenditure": -revenue * 0.07,
                "stockBasedCompensation": revenue * 0.01,
                "changeInWorkingCapital": -10_000_000,
                "commonDividendsPaid": -10_000_000,
                "acquisitionsNet": 0,
            }
        )
        balances.append(
            fiscal_year
            | {
                "cashAndShortTermInvestments": 100_000_000,
                "totalDebt": 80_000_000,
                "capitalLeaseObligations": 0,
                "longTermInvestments": 0,
                "minorityInterest": 0,
                "preferredStock": 0,
                "totalStockholdersEquity": 500_000_000,
                "netReceivables": revenue * 0.1,
                "inventory": revenue * 0.05,
                "accountPayables": revenue * 0.04,
                "deferredRevenue": revenue * 0.01,
            }
        )
    payload = {
        "income-statement": income,
        "cash-flow-statement": cash_flows,
        "balance-sheet-statement": balances,
        "analyst-estimates": [
            {"date": "2026-12-31", "revenueAvg": 1_100_000_000, "numAnalystsRevenue": 4}
        ],
        "quote": [{"price": 25, "marketCap": 2_500_000_000, "timestamp": 1772496000}],
        "profile": [{"beta": 1.1, "sector": "Industrials"}],
        "treasury-rates": [{"date": "2026-03-02", "year10": 4.0}],
    }
    return httpx.Response(200, json=payload[endpoint])


def _sec_response(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("company_tickers.json"):
        return httpx.Response(200, json={"0": {"ticker": "DEMO", "cik_str": 1}})
    assert request.url.path.endswith("CIK0000000001.json")
    shares = {
        "end": "2026-02-13",
        "filed": "2026-02-20",
        "accn": "demo",
        "val": 100_000_000,
        "form": "10-K",
    }
    return httpx.Response(
        200,
        json={
            "facts": {
                "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [shares]}}}
            }
        },
    )


def test_api_and_cli_build_a_valuation_from_synthetic_responses(tmp_path: Path) -> None:
    fmp = FmpClient(
        "test-key",
        DiskCache(tmp_path / "fmp"),
        QuotaCounter(tmp_path / "quota.json", 250),
        http=httpx.Client(transport=httpx.MockTransport(_fmp_response)),
    )
    sec = SecClient(
        "DCF tests tests@example.com",
        DiskCache(tmp_path / "sec"),
        http=httpx.Client(transport=httpx.MockTransport(_sec_response)),
        min_interval_s=0,
    )
    try:
        with TestClient(create_app(lambda: fmp, lambda: sec)) as client:
            response = client.post("/companies/DEMO/baseline")
            assert response.status_code == 200, response.text
            assert response.json()["statistics"]["growth_table"] == "sec_v1"
        output = tmp_path / "out"
        assert main(["build", "DEMO", "--out", str(output)], lambda: fmp, lambda: sec) == 0
        assert (output / "DEMO_baseline.xlsx").read_bytes()[:2] == b"PK"
        assert (output / "DEMO_baseline.json").is_file()
    finally:
        fmp.close()
        sec.close()
