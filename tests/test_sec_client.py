from pathlib import Path

import httpx
import pytest

from dcf.data.cache import DiskCache
from dcf.data.sec import (
    MAX_RETRY_AFTER_S,
    SecClient,
    SecConfigError,
    SecNotFoundError,
    SecRequestError,
)

AGENT = "statDTF tests contact@example.com"
TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL"}, "1": {"cik_str": 1, "ticker": "BRK-B"}}


def _client(
    tmp_path: Path, handler: httpx.MockTransport, delays: list[float] | None = None
) -> SecClient:
    log = delays if delays is not None else []
    return SecClient(
        AGENT,
        DiskCache(tmp_path),
        http=httpx.Client(transport=handler),
        min_interval_s=0.0,
        sleep=log.append,
    )


def test_user_agent_needs_a_contact(tmp_path: Path) -> None:
    with pytest.raises(SecConfigError, match="SEC_USER_AGENT"):
        SecClient("statDTF", DiskCache(tmp_path))


def test_from_env_reports_missing_contact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(SecConfigError):
        SecClient.from_env()


def test_contact_is_sent_and_ticker_found(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["User-Agent"])
        return httpx.Response(200, json=TICKERS)

    client = _client(tmp_path, httpx.MockTransport(handler))
    assert client.cik_for("aapl") == 320193
    assert client.cik_for("BRK.B") == 1
    assert seen == [AGENT]


def test_transient_errors_are_retried_with_capped_delay(tmp_path: Path) -> None:
    answers = [
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "600"}),
        httpx.Response(200, json={"cik": 1}),
    ]
    delays: list[float] = []
    client = _client(tmp_path, httpx.MockTransport(lambda _: answers.pop(0)), delays)
    assert client.company_facts(1) == {"cik": 1}
    assert delays == [0.5, MAX_RETRY_AFTER_S]


def test_attempts_are_bounded(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("нет сети")

    with pytest.raises(SecRequestError) as error:
        _client(tmp_path, httpx.MockTransport(handler)).company_facts(1)
    assert len(calls) == 4
    assert AGENT not in str(error.value)


def test_not_found_is_final(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    with pytest.raises(SecNotFoundError):
        _client(tmp_path, httpx.MockTransport(handler)).company_facts(1)
    assert len(calls) == 1


def test_forbidden_is_an_outage_without_retry(tmp_path: Path) -> None:
    client = _client(tmp_path, httpx.MockTransport(lambda _: httpx.Response(403)))
    with pytest.raises(SecRequestError) as error:
        client.company_facts(1)
    assert error.value.status_code == 403


def test_broken_json_is_an_error(tmp_path: Path) -> None:
    client = _client(tmp_path, httpx.MockTransport(lambda _: httpx.Response(200, content=b"<html")))
    with pytest.raises(SecRequestError, match="JSON"):
        client.company_facts(1)


def test_second_read_comes_from_cache(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"cik": 1})

    client = _client(tmp_path, httpx.MockTransport(handler))
    client.company_facts(1)
    client.company_facts(1)
    assert len(calls) == 1
