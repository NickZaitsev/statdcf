"""Загрузка таблиц base rates SEC v1."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dcf.schema import GrowthTable

RESOURCES_DIR = Path(__file__).resolve().parents[1] / "resources" / "base_rates"
GROWTH_TABLE_FILES: dict[GrowthTable, str] = {
    "sec_v1": "sales_growth_sec_v1.csv",
}
_COMMENT = "#"


class BaseRateDataError(Exception):
    """Таблица base rates отсутствует или повреждена."""


@dataclass(frozen=True)
class SalesGrowthRow:
    """Строка таблицы роста: рост в реальных %, доли компаний в %."""

    bucket: str
    size_min_musd: float
    size_max_musd: float | None
    horizon_years: int
    mean: float
    median: float
    stdev: float
    p_ge_15: float
    p_ge_25: float


def _parse_row(raw: dict[str, str]) -> SalesGrowthRow:
    max_size = raw["size_max_musd"]
    return SalesGrowthRow(
        bucket=raw["bucket"],
        size_min_musd=float(raw["size_min_musd"]),
        size_max_musd=float(max_size) if max_size else None,
        horizon_years=int(raw["horizon_years"]),
        mean=float(raw["mean"]),
        median=float(raw["median"]),
        stdev=float(raw["stdev"]),
        p_ge_15=float(raw["p_ge_15"]),
        p_ge_25=float(raw["p_ge_25"]),
    )


@lru_cache(maxsize=len(GROWTH_TABLE_FILES))
def load_sales_growth(table: GrowthTable) -> tuple[SalesGrowthRow, ...]:
    path = RESOURCES_DIR / GROWTH_TABLE_FILES[table]
    try:
        with path.open(encoding="utf-8", newline="") as csv_file:
            lines = (line for line in csv_file if not line.startswith(_COMMENT))
            return tuple(_parse_row(raw) for raw in csv.DictReader(lines))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise BaseRateDataError(f"Не удалось прочитать {path}: {exc}") from exc
