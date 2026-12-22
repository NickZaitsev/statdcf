"""Клиент открытых данных SEC: тикеры и XBRL company facts с дисковым кэшем."""

import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx

from dcf.data.cache import DiskCache
from dcf.data.fmp import normalize_symbol

logger = logging.getLogger(__name__)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
DEFAULT_CACHE_DIR = Path(".cache/sec")
# SEC разрешает 10 запросов в секунду на пользователя: держим запас.
MIN_REQUEST_INTERVAL_S = 0.2
MAX_RETRY_AFTER_S = 30.0

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_HTTP_NOT_FOUND = 404
_TTL = timedelta(days=1)
_NO_KEY = "_"


class SecError(Exception):
    """Базовая ошибка слоя SEC."""


class SecConfigError(SecError):
    """Клиент не настроен: SEC требует контакт в User-Agent."""


class SecRequestError(SecError):
    """SEC недоступен или вернул непригодный ответ."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SecNotFoundError(SecError):
    """Компании нет в данных SEC."""


def _retry_delay(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After", "")
    try:
        return min(float(raw), MAX_RETRY_AFTER_S) if raw else None
    except ValueError:
        return None


class SecClient:
    def __init__(
        self,
        user_agent: str,
        cache: DiskCache,
        *,
        http: httpx.Client | None = None,
        max_attempts: int = 4,
        backoff_base_s: float = 0.5,
        min_interval_s: float = MIN_REQUEST_INTERVAL_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if "@" not in user_agent:
            raise SecConfigError("SEC_USER_AGENT должен содержать контактный email")
        self._user_agent = user_agent
        self._cache = cache
        self._http = http or httpx.Client(timeout=60.0, follow_redirects=True)
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._min_interval_s = min_interval_s
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_request = 0.0

    @classmethod
    def from_env(cls, cache_dir: Path = DEFAULT_CACHE_DIR) -> Self:
        return cls(os.environ.get("SEC_USER_AGENT", ""), DiskCache(cache_dir))

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def cik_for(self, symbol: str) -> int:
        tickers: dict[str, Any] = self._cached("tickers", _NO_KEY, TICKERS_URL)
        # У SEC класс акции пишется через дефис: BRK-B, а не BRK.B.
        wanted = normalize_symbol(symbol).replace(".", "-")
        for row in tickers.values():
            if str(row.get("ticker", "")).upper() == wanted:
                return int(row["cik_str"])
        raise SecNotFoundError(f"{wanted}: тикера нет в списке SEC")

    def company_facts(self, cik: int) -> dict[str, Any]:
        facts: dict[str, Any] = self._cached(
            "companyfacts", f"{cik:010d}", FACTS_URL.format(cik=cik)
        )
        return facts

    def _cached(self, endpoint: str, key: str, url: str) -> Any:
        cached = self._cache.get(endpoint, key, _TTL)
        if cached is not None:
            return cached
        payload = self._request(endpoint, url)
        self._cache.put(endpoint, key, payload)
        return payload

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last_request + self._min_interval_s - time.monotonic()
            if wait > 0:
                self._sleep(wait)
            self._last_request = time.monotonic()

    def _request(self, endpoint: str, url: str) -> Any:
        last_error = SecRequestError(f"{endpoint}: запрос не выполнен")
        delay: float | None = None
        for attempt in range(self._max_attempts):
            if attempt:
                self._sleep(delay or self._backoff_base_s * 2 ** (attempt - 1))
            self._throttle()
            try:
                response = self._http.get(
                    url, headers={"User-Agent": self._user_agent, "Accept": "application/json"}
                )
            except httpx.TransportError as exc:
                last_error = SecRequestError(f"{endpoint}: сетевая ошибка {type(exc).__name__}")
                delay = None
                logger.warning("SEC попытка %d: %s", attempt + 1, last_error)
                continue
            if response.status_code in _RETRYABLE_STATUSES:
                delay = _retry_delay(response)
                last_error = SecRequestError(
                    f"{endpoint}: HTTP {response.status_code}", response.status_code
                )
                logger.warning("SEC попытка %d: %s", attempt + 1, last_error)
                continue
            if response.status_code == _HTTP_NOT_FOUND:
                raise SecNotFoundError(f"{endpoint}: нет данных")
            if response.is_error:
                raise SecRequestError(
                    f"{endpoint}: HTTP {response.status_code}", response.status_code
                )
            try:
                return response.json()
            except ValueError as exc:
                raise SecRequestError(f"{endpoint}: ответ не JSON") from exc
        raise last_error
