import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from dcf.data.cache import DiskCache, QuotaCounter
from dcf.data.fmp import (
    FmpClient,
    FmpConfigError,
    FmpQuotaExceededError,
    FmpRequestError,
    normalize_symbol,
)

API_KEY = "secret-key"
ROWS = [{"symbol": "MSFT", "revenue": 1.0}]

Handler = Callable[[httpx.Request], httpx.Response]


class Harness:
    def __init__(self, tmp_path: Path, handler: Handler, daily_limit: int = 250) -> None:
        self.now = datetime(2026, 10, 30, 12, tzinfo=UTC)
        self.calls: list[httpx.Request] = []
        self.sleeps: list[float] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return handler(request)

        self.client = FmpClient(
            API_KEY,
            DiskCache(tmp_path / "cache", clock=lambda: self.now),
            QuotaCounter(tmp_path / "quota.json", daily_limit, clock=lambda: self.now),
            http=httpx.Client(transport=httpx.MockTransport(record)),
            sleep=self.sleeps.append,
        )


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=ROWS)


def responses(*items: httpx.Response | Exception) -> Handler:
    queue = list(items)

    def handler(_: httpx.Request) -> httpx.Response:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler


def test_sends_key_in_header_and_plan_params(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ok)

    assert harness.client.income_statement("msft") == ROWS

    request = harness.calls[0]
    assert request.headers["apikey"] == API_KEY
    assert API_KEY not in str(request.url)
    assert request.url.path == "/stable/income-statement"
    assert dict(request.url.params) == {"period": "annual", "limit": "5", "symbol": "MSFT"}


def test_history_limit_comes_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FMP_API_KEY", API_KEY)
    monkeypatch.setenv("FMP_HISTORY_LIMIT", "abc")

    with pytest.raises(FmpConfigError, match="FMP_HISTORY_LIMIT"):
        FmpClient.from_env(tmp_path)


def test_second_call_is_served_from_cache(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ok)

    harness.client.cash_flow("MSFT")
    harness.client.cash_flow("MSFT")

    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    ("fetch", "fresh", "expired"),
    [
        (FmpClient.income_statement, timedelta(days=6), timedelta(days=8)),
        (FmpClient.quote, timedelta(hours=23), timedelta(hours=25)),
    ],
)
def test_cache_ttl_depends_on_endpoint(
    tmp_path: Path,
    fetch: Callable[[FmpClient, str], object],
    fresh: timedelta,
    expired: timedelta,
) -> None:
    harness = Harness(tmp_path, ok)
    fetch(harness.client, "MSFT")
    start = datetime.now(UTC)

    harness.now = start + fresh
    fetch(harness.client, "MSFT")
    assert len(harness.calls) == 1

    harness.now = start + expired
    fetch(harness.client, "MSFT")
    assert len(harness.calls) == 2


def test_empty_response_is_not_cached(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path, responses(httpx.Response(200, json=[]), httpx.Response(200, json=ROWS))
    )

    assert harness.client.profile("MSFT") == []
    assert harness.client.profile("MSFT") == ROWS


def test_corrupted_cache_falls_back_to_network(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ok)
    harness.client.quote("MSFT")
    (tmp_path / "cache" / "quote" / "MSFT.json").write_text("{broken", encoding="utf-8")

    assert harness.client.quote("MSFT") == ROWS
    assert len(harness.calls) == 2


def test_treasury_rates_have_no_symbol(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ok)

    harness.client.treasury_rates()

    assert "symbol" not in harness.calls[0].url.params


def test_retries_transient_failures_with_exponential_backoff(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path,
        responses(
            httpx.Response(503),
            httpx.ConnectTimeout("timeout"),
            httpx.Response(429),
            httpx.Response(200, json=ROWS),
        ),
    )

    assert harness.client.quote("MSFT") == ROWS
    assert harness.sleeps == [0.5, 1.0, 2.0]


def test_retry_after_header_wins_over_backoff(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path,
        responses(
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json=ROWS),
        ),
    )

    harness.client.quote("MSFT")

    assert harness.sleeps == [7]


def test_exhausted_server_errors_raise_request_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path, lambda _: httpx.Response(500))

    with pytest.raises(FmpRequestError) as caught:
        harness.client.quote("MSFT")

    assert caught.value.status_code == 500
    assert len(harness.calls) == 4


def test_exhausted_429_raises_quota_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path, lambda _: httpx.Response(429, headers={"Retry-After": "60"}))

    with pytest.raises(FmpQuotaExceededError) as caught:
        harness.client.quote("MSFT")

    assert caught.value.retry_after == 60


def test_client_error_is_not_retried_and_hides_key(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path, lambda _: httpx.Response(403, json={"Error Message": f"bad key {API_KEY}"})
    )

    with pytest.raises(FmpRequestError) as caught:
        harness.client.quote("MSFT")

    assert len(harness.calls) == 1
    assert caught.value.status_code == 403
    assert API_KEY not in str(caught.value)


def test_non_list_payload_is_rejected(tmp_path: Path) -> None:
    harness = Harness(tmp_path, lambda _: httpx.Response(200, json={"Error Message": "nope"}))

    with pytest.raises(FmpRequestError, match="неожиданный ответ"):
        harness.client.quote("MSFT")


def test_local_quota_blocks_requests_until_reset(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ok, daily_limit=1)
    harness.client.quote("MSFT")

    with pytest.raises(FmpQuotaExceededError) as caught:
        harness.client.profile("MSFT")

    assert caught.value.retry_after == 12 * 3600
    assert len(harness.calls) == 1
    assert harness.client.quota_remaining() == 0

    harness.now += timedelta(days=1)
    assert harness.client.quota_remaining() == 1


def test_quota_survives_new_counter_instance(tmp_path: Path) -> None:
    path = tmp_path / "quota.json"
    now = datetime(2026, 10, 30, tzinfo=UTC)
    assert QuotaCounter(path, 5, clock=lambda: now).try_acquire()

    assert QuotaCounter(path, 5, clock=lambda: now).remaining() == 4


def test_corrupted_quota_file_resets_counter(tmp_path: Path) -> None:
    path = tmp_path / "quota.json"
    path.write_text(json.dumps({"date": 1}), encoding="utf-8")

    assert QuotaCounter(path, 5).remaining() == 5


def test_missing_key_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(FmpConfigError):
        FmpClient("", DiskCache(tmp_path), QuotaCounter(tmp_path / "quota.json", 1))


@pytest.mark.parametrize("symbol", ["", "../etc", "MS FT", "A/B", "TOOLONGSYMBOL"])
def test_invalid_symbols_are_rejected(symbol: str) -> None:
    with pytest.raises(ValueError, match="Некорректный тикер"):
        normalize_symbol(symbol)


def test_valid_symbol_is_normalized() -> None:
    assert normalize_symbol(" brk.b ") == "BRK.B"
