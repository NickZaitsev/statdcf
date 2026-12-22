"""Клиент Financial Modeling Prep (stable API) с дисковым кэшем и учётом квоты."""

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx

from dcf.data.cache import DiskCache, QuotaCounter

logger = logging.getLogger(__name__)

BASE_URL = "https://financialmodelingprep.com/stable/"
DEFAULT_CACHE_DIR = Path(".cache/fmp")
FREE_TIER_DAILY_LIMIT = 250
# Бесплатный тариф отдаёт не больше 5 записей; на платном задайте FMP_HISTORY_LIMIT=10.
FREE_TIER_HISTORY_LIMIT = 5

Rows = list[dict[str, Any]]

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_NO_SYMBOL_KEY = "_"
_STATEMENT_TTL = timedelta(days=7)
_PRICE_TTL = timedelta(hours=24)


class FmpError(Exception):
    """Базовая ошибка слоя FMP."""


class FmpConfigError(FmpError):
    """Клиент не настроен: например, нет ключа."""


class FmpRequestError(FmpError):
    """FMP не вернул пригодный ответ."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class FmpQuotaExceededError(FmpError):
    """Суточная квота исчерпана; `retry_after` — секунд до следующей попытки."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Квота FMP исчерпана, повторите через {retry_after} с")
        self.retry_after = retry_after


@dataclass(frozen=True)
class _Endpoint:
    path: str
    ttl: timedelta
    params: tuple[tuple[str, str], ...] = ()
    limited: bool = False


_ANNUAL = (("period", "annual"),)

INCOME_STATEMENT = _Endpoint("income-statement", _STATEMENT_TTL, _ANNUAL, limited=True)
BALANCE_SHEET = _Endpoint("balance-sheet-statement", _STATEMENT_TTL, _ANNUAL, limited=True)
CASH_FLOW = _Endpoint("cash-flow-statement", _STATEMENT_TTL, _ANNUAL, limited=True)
ANALYST_ESTIMATES = _Endpoint(
    "analyst-estimates", _STATEMENT_TTL, (*_ANNUAL, ("page", "0")), limited=True
)
QUOTE = _Endpoint("quote", _PRICE_TTL)
PROFILE = _Endpoint("profile", _PRICE_TTL)
TREASURY_RATES = _Endpoint("treasury-rates", _PRICE_TTL)


def normalize_symbol(symbol: str) -> str:
    """Проверяет тикер: он попадает в путь кэша, поэтому формат строгий."""
    normalized = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(normalized):
        raise ValueError(f"Некорректный тикер: {symbol!r}")
    return normalized


class FmpClient:
    def __init__(
        self,
        api_key: str,
        cache: DiskCache,
        quota: QuotaCounter,
        *,
        http: httpx.Client | None = None,
        history_limit: int = FREE_TIER_HISTORY_LIMIT,
        max_attempts: int = 4,
        backoff_base_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise FmpConfigError("Не задан FMP_API_KEY")
        self._api_key = api_key
        self._cache = cache
        self._quota = quota
        self._http = http or httpx.Client(timeout=30.0)
        self._history_limit = history_limit
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._sleep = sleep

    @classmethod
    def from_env(cls, cache_dir: Path = DEFAULT_CACHE_DIR) -> Self:
        raw_limit = os.environ.get("FMP_HISTORY_LIMIT", str(FREE_TIER_HISTORY_LIMIT))
        if not raw_limit.isdecimal() or int(raw_limit) == 0:
            raise FmpConfigError(f"FMP_HISTORY_LIMIT должен быть целым > 0: {raw_limit!r}")
        return cls(
            os.environ.get("FMP_API_KEY", ""),
            DiskCache(cache_dir),
            QuotaCounter(cache_dir / "quota.json", FREE_TIER_DAILY_LIMIT),
            history_limit=int(raw_limit),
        )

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

    def quota_remaining(self) -> int:
        return self._quota.remaining()

    def income_statement(self, symbol: str) -> Rows:
        return self._fetch(INCOME_STATEMENT, normalize_symbol(symbol))

    def balance_sheet(self, symbol: str) -> Rows:
        return self._fetch(BALANCE_SHEET, normalize_symbol(symbol))

    def cash_flow(self, symbol: str) -> Rows:
        return self._fetch(CASH_FLOW, normalize_symbol(symbol))

    def analyst_estimates(self, symbol: str) -> Rows:
        return self._fetch(ANALYST_ESTIMATES, normalize_symbol(symbol))

    def quote(self, symbol: str) -> Rows:
        return self._fetch(QUOTE, normalize_symbol(symbol))

    def profile(self, symbol: str) -> Rows:
        return self._fetch(PROFILE, normalize_symbol(symbol))

    def treasury_rates(self) -> Rows:
        return self._fetch(TREASURY_RATES, None)

    def _fetch(self, endpoint: _Endpoint, symbol: str | None) -> Rows:
        cache_key = symbol or _NO_SYMBOL_KEY
        cached: Rows | None = self._cache.get(endpoint.path, cache_key, endpoint.ttl)
        if cached is not None:
            return cached
        params = dict(endpoint.params)
        if endpoint.limited:
            params["limit"] = str(self._history_limit)
        if symbol is not None:
            params["symbol"] = symbol
        rows = self._request(endpoint.path, params)
        # Пустой ответ не кэшируем: иначе временный сбой FMP закрепится на весь TTL.
        if rows:
            self._cache.put(endpoint.path, cache_key, rows)
        return rows

    def _request(self, path: str, params: dict[str, str]) -> Rows:
        last_error: FmpRequestError | None = None
        retry_after: int | None = None
        for attempt in range(self._max_attempts):
            if attempt:
                self._sleep(retry_after or self._backoff_base_s * 2 ** (attempt - 1))
            if not self._quota.try_acquire():
                raise FmpQuotaExceededError(self._quota.seconds_until_reset())
            try:
                # Ключ только в заголовке: URL попадает в логи и тексты исключений httpx.
                response = self._http.get(
                    BASE_URL + path, params=params, headers={"apikey": self._api_key}
                )
            except httpx.TransportError as exc:
                last_error = FmpRequestError(f"{path}: сетевая ошибка {type(exc).__name__}")
                retry_after = None
                logger.warning("FMP %s: попытка %d: %s", path, attempt + 1, last_error)
                continue
            if response.status_code in _RETRYABLE_STATUSES:
                retry_after = _parse_retry_after(response)
                last_error = FmpRequestError(
                    f"{path}: HTTP {response.status_code}", response.status_code
                )
                logger.warning("FMP %s: попытка %d: %s", path, attempt + 1, last_error)
                continue
            if response.status_code != httpx.codes.OK:
                raise FmpRequestError(
                    f"{path}: HTTP {response.status_code}: {self._safe_body(response)}",
                    response.status_code,
                )
            return self._parse_rows(path, response)
        if last_error is not None and last_error.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise FmpQuotaExceededError(retry_after or self._quota.seconds_until_reset())
        raise last_error or FmpRequestError(f"{path}: запрос не выполнен")

    def _parse_rows(self, path: str, response: httpx.Response) -> Rows:
        try:
            payload = response.json()
        except ValueError as exc:
            raise FmpRequestError(f"{path}: ответ не JSON") from exc
        if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
            raise FmpRequestError(f"{path}: неожиданный ответ: {self._safe_body(response)}")
        return payload

    def _safe_body(self, response: httpx.Response) -> str:
        return response.text[:300].replace(self._api_key, "***")


def _parse_retry_after(response: httpx.Response) -> int | None:
    value = response.headers.get("retry-after", "")
    return int(value) if value.isdecimal() else None
