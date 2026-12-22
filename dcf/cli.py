"""Тонкая обёртка для разработки и тестов: вся логика в библиотеке."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dcf.assumptions.baseline import BaselineDataError
from dcf.data.fmp import FmpClient, FmpError
from dcf.data.quality import IncompleteDataError
from dcf.data.sec import SecClient, SecError
from dcf.engine.evaluate import ValuationError
from dcf.pipeline import build_package


def _load_overrides(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    overrides = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(overrides, dict):
        raise ValueError(f"{path}: нужен JSON-объект с полями допущений")
    return overrides


def build(
    symbol: str, out_dir: Path, overrides_path: Path | None, fmp: FmpClient, sec: SecClient
) -> list[Path]:
    package, workbook = build_package(fmp, sec, symbol, _load_overrides(overrides_path))
    out_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = out_dir / f"{package.symbol}_baseline.xlsx"
    json_path = out_dir / f"{package.symbol}_baseline.json"
    xlsx_path.write_bytes(workbook)
    json_path.write_text(package.model_dump_json(indent=2), encoding="utf-8")
    return [xlsx_path, json_path]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dcf", description="Статистический baseline DCF")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("build", help="собрать xlsx и json по тикеру")
    command.add_argument("symbol", help="тикер, например MSFT")
    command.add_argument("--out", type=Path, default=Path("out"), help="каталог результата")
    command.add_argument("--overrides", type=Path, help="JSON с изменёнными допущениями")
    return parser


def main(
    argv: Sequence[str] | None = None,
    client_factory: Callable[[], FmpClient] = FmpClient.from_env,
    sec_factory: Callable[[], SecClient] = SecClient.from_env,
) -> int:
    args = _parser().parse_args(argv)
    try:
        with client_factory() as fmp, sec_factory() as sec:
            paths = build(args.symbol, args.out, args.overrides, fmp, sec)
    except (
        FmpError,
        SecError,
        IncompleteDataError,
        BaselineDataError,
        ValuationError,
        OSError,
        ValueError,
    ) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
