"""Дисковый кэш ответов FMP и суточный счётчик запросов."""

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(text)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class DiskCache:
    """Кэш `{root}/{endpoint}/{key}.json`; его сбой не должен ронять запрос."""

    def __init__(self, root: Path, clock: Clock = utc_now) -> None:
        self._root = root
        self._clock = clock

    def _path(self, endpoint: str, key: str) -> Path:
        return self._root / endpoint / f"{key}.json"

    def get(self, endpoint: str, key: str, ttl: timedelta) -> Any | None:
        path = self._path(endpoint, key)
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            if self._clock() - modified > ttl:
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.warning("Кэш %s не прочитан, идём в сеть: %s", path, exc)
            return None

    def put(self, endpoint: str, key: str, payload: Any) -> None:
        path = self._path(endpoint, key)
        try:
            _write_atomic(path, json.dumps(payload, ensure_ascii=False))
        except OSError as exc:
            logger.warning("Кэш %s не записан: %s", path, exc)


class QuotaCounter:
    """Счётчик запросов за сутки UTC: переживает перезапуск процесса."""

    def __init__(self, path: Path, daily_limit: int, clock: Clock = utc_now) -> None:
        self._path = path
        self._daily_limit = daily_limit
        self._clock = clock
        self._lock = threading.Lock()

    @property
    def daily_limit(self) -> int:
        return self._daily_limit

    def _today(self) -> date:
        return self._clock().date()

    def _read_used(self) -> int:
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            if state["date"] == self._today().isoformat():
                return int(state["used"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Счётчик квоты %s сброшен: %s", self._path, exc)
        return 0

    def remaining(self) -> int:
        with self._lock:
            return max(self._daily_limit - self._read_used(), 0)

    def try_acquire(self) -> bool:
        """Резервирует один запрос; False — суточный лимит исчерпан."""
        with self._lock:
            used = self._read_used()
            if used >= self._daily_limit:
                return False
            state = {"date": self._today().isoformat(), "used": used + 1}
            try:
                _write_atomic(self._path, json.dumps(state))
            except OSError as exc:
                logger.warning("Счётчик квоты %s не записан: %s", self._path, exc)
            return True

    def seconds_until_reset(self) -> int:
        now = self._clock()
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
        return max(int((midnight - now).total_seconds()), 1)
