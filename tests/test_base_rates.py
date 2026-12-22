import pytest
from fastapi.testclient import TestClient

from dcf.api.app import create_app
from dcf.baserates.loader import load_sales_growth
from dcf.baserates.probability import base_growth, p_growth_at_least, size_bucket, to_nominal
from dcf.schema import StatisticalContext

CONTEXT = StatisticalContext()


def test_sec_table_covers_each_size_at_all_supported_horizons() -> None:
    rows = load_sales_growth("sec_v1")
    assert {row.horizon_years for row in rows} == {1, 3, 5}
    for bucket in {row.bucket for row in rows}:
        bucket_rows = [row for row in rows if row.bucket == bucket]
        assert sorted(row.horizon_years for row in bucket_rows) == [1, 3, 5]
        for row in bucket_rows:
            assert 0 <= row.p_ge_25 <= row.p_ge_15 <= 50
            assert base_growth(bucket, row.horizon_years, CONTEXT) == pytest.approx(
                to_nominal(row.median / 100, CONTEXT.inflation)
            )


def test_sec_probability_identifies_its_sample() -> None:
    bucket = size_bucket(1000, CONTEXT)
    probability = p_growth_at_least(base_growth(bucket, 5, CONTEXT), 5, bucket, CONTEXT)
    assert probability.horizon_years == 5
    assert probability.p_at_least == pytest.approx(0.5)
    assert probability.growth_table == "sec_v1"
    assert probability.conditioning == "survivors_us_10k"


def test_api_returns_supported_probability_and_rejects_missing_horizon() -> None:
    with TestClient(create_app()) as client:
        params = {"cagr": 0.1, "revenue": 1000}
        response = client.get("/base-rates/probability", params=params | {"horizon": 5})
        assert response.status_code == 200
        assert response.json()["growth_table"] == "sec_v1"
        unavailable = client.get("/base-rates/probability", params=params | {"horizon": 10})
        assert unavailable.status_code == 422
