"""Считает оценку формулами шаблона: математики DCF в Python нет."""

import logging
import math
import threading
from collections.abc import Sequence
from functools import lru_cache
from io import BytesIO
from typing import Any, Protocol

import formulas
from openpyxl import load_workbook

from dcf.schema import (
    GROWTH_TABLE_LABELS,
    REFERENCE_POPULATIONS,
    Assumptions,
    GrowthTable,
    History,
    Probability,
    Valuation,
    check_assumptions,
)
from dcf.template import names as n

logger = logging.getLogger(__name__)

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_PROVENANCE_LABELS = {
    "consensus": "консенсус",
    "history": "история",
    "market": "рынок",
    "config": "настройка",
    "override": "вручную",
}


class ComparisonRow(Protocol):
    """Строка сравнения из отчёта: движок не зависит от модуля обратного DCF."""

    growth_table: GrowthTable
    fair_value: float | None
    upside: float | None
    error: str | None


def _provenance_label(a: Assumptions, source: str) -> str:
    if source == "base_rate":
        return GROWTH_TABLE_LABELS[a.statistics.growth_table]
    return _PROVENANCE_LABELS.get(source, "")


DAYS_IN_YEAR = 365

_calculation_lock = threading.Lock()


class ValuationError(Exception):
    """Допущения не дают осмысленной оценки."""


def _input_cells(a: Assumptions, h: History) -> dict[tuple[str, str], float]:
    """Значения входных ячеек: общие для расчёта и для экспорта."""
    if not h.revenue:
        raise ValuationError(f"{h.symbol}: нет истории выручки")
    scalars: dict[str, float] = {
        "in_base_revenue": h.revenue[-1],
        "in_tax": a.tax_rate,
        "in_rf": a.rf,
        "in_beta": a.beta,
        "in_erp": a.erp,
        "in_kd": a.cost_of_debt,
        "in_wd": a.debt_weight,
        "in_tg": a.terminal_growth,
        "in_fade": a.fade_years,
        "in_ronic": a.ronic or 0.0,
        "in_price": a.price,
        "in_shares": a.shares,
        "in_net_debt": a.net_debt,
        "in_sbc_addback": 1 if a.sbc_addback else 0,
        "in_opening_nwc": a.opening_nwc,
        "in_opening_nol": a.opening_nol,
        "in_nol_limit": a.nol_usage_limit,
        "in_roll_years": max((a.value_date - a.balance_date).days, 0) / DAYS_IN_YEAR,
        "in_dps": a.dividends_per_share,
    }
    vectors: dict[str, Sequence[float]] = {
        "in_years": a.years,
        "in_growth": a.revenue_growth,
        "in_margin": a.ebitda_margin,
        "in_da_pct": a.da_pct,
        "in_maint_pct": a.maintenance_capex_pct,
        "in_capex_int": a.capex_intensity,
        "in_capex_override": [value or 0.0 for value in a.capex_override],
        "in_capex_use_override": [0 if value is None else 1 for value in a.capex_override],
        "in_nwc_rev": a.nwc_to_revenue,
        "in_sbc_pct": a.sbc_pct,
    }
    cells = {(n.SHEET_INPUTS, n.SCALAR_INPUTS[name]): value for name, value in scalars.items()}
    for name, values in vectors.items():
        for column, value in zip(n.YEAR_COLUMNS, values, strict=True):
            cells[(n.SHEET_INPUTS, f"{column}{n.VECTOR_INPUTS[name]}")] = value
    return cells


def _node(sheet: str, cell: str) -> str:
    return f"'[{n.TEMPLATE_PATH.name}]{sheet.upper()}'!{cell}"


_INPUT_ADDRESSES = (
    *((n.SHEET_INPUTS, cell) for cell in n.SCALAR_INPUTS.values()),
    *(
        (n.SHEET_INPUTS, f"{column}{row}")
        for row in n.VECTOR_INPUTS.values()
        for column in n.YEAR_COLUMNS
    ),
)
_OUTPUT_NAMES = tuple(n.SCALAR_OUTPUTS)
_OUTPUT_NODES = (
    *(_node(n.SHEET_VALUATION, cell) for cell in n.SCALAR_OUTPUTS.values()),
    *(_node(n.SHEET_VALUATION, f"{column}{n.OUT_FCFF_ROW}") for column in n.YEAR_COLUMNS),
)


@lru_cache(maxsize=1)
def _compiled_model() -> Any:
    logger.info("Компиляция шаблона %s", n.TEMPLATE_PATH)
    model = formulas.ExcelModel().loads(str(n.TEMPLATE_PATH)).finish()
    inputs = [_node(sheet, cell) for sheet, cell in _INPUT_ADDRESSES]
    return model.compile(inputs, list(_OUTPUT_NODES))


def _scalar(output: Any) -> float:
    value = float(output.value[0, 0])
    if not math.isfinite(value):
        raise ValuationError(f"Шаблон вернул нечисловое значение: {output}")
    return value


def evaluate(a: Assumptions, h: History) -> Valuation:
    try:
        check_assumptions(a)
    except ValueError as exc:
        raise ValuationError(f"{h.symbol}: {exc}") from exc
    cells = _input_cells(a, h)
    model = _compiled_model()
    with _calculation_lock:
        results = model(*(cells[address] for address in _INPUT_ADDRESSES))
    try:
        numbers = [_scalar(output) for output in results[: len(_OUTPUT_NAMES)]]
        values = dict(zip(_OUTPUT_NAMES, numbers, strict=True))
        if values["out_wacc"] <= a.terminal_growth:
            raise ValuationError(
                f"{h.symbol}: WACC {values['out_wacc']:.4f} не выше terminal growth "
                f"{a.terminal_growth:.4f}"
            )
        if values["out_terminal_nopat"] <= 0:
            raise ValuationError(
                f"{h.symbol}: прибыль в конце прогноза не положительная, "
                "вечная модель роста неприменима"
            )
        fcff = [_scalar(output) for output in results[len(_OUTPUT_NAMES) :]]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValuationError(f"{h.symbol}: шаблон не посчитался: {exc}") from exc
    return Valuation(
        fair_value=values["out_fair_value"],
        upside=values["out_upside"],
        ev=values["out_ev"],
        pv_explicit=values["out_pv_explicit"],
        pv_terminal=values["out_pv_terminal"],
        tv_share=values["out_tv_share"],
        fcff=fcff,
        wacc=values["out_wacc"],
    )


def check_valuation(v: Valuation, symbol: str) -> None:
    """Вырожденная оценка: шаблон посчитал число, но справедливой ценой оно не является.

    Поиск обратного DCF эту проверку не вызывает: там перебираются гипотетические пути роста.
    """
    problems = []
    if v.fcff[-1] <= 0:
        problems.append(
            f"свободный денежный поток в последний год прогноза не положительный "
            f"({v.fcff[-1]:,.0f} млн), а на нём строится терминальная стоимость"
        )
    if v.ev <= 0:
        problems.append(f"стоимость бизнеса не положительная ({v.ev:,.0f} млн)")
    if v.fair_value <= 0:
        problems.append(f"стоимость акции не положительная ({v.fair_value:,.2f})")
    if problems:
        raise ValuationError(f"{symbol}: справедливая цена не имеет смысла: {'; '.join(problems)}")


def export_xlsx(
    a: Assumptions,
    h: History,
    probabilities: Sequence[Probability],
    comparisons: Sequence[ComparisonRow] = (),
) -> bytes:
    """Файл с формулами шаблона: значения Excel пересчитает при открытии."""
    if len(comparisons) > n.COMPARISON_ROWS:
        raise ValuationError(f"Лист Probabilities вмещает {n.COMPARISON_ROWS} строк сравнения")
    valuation = evaluate(a, h)
    check_valuation(valuation, h.symbol)
    workbook = load_workbook(n.TEMPLATE_PATH)
    for (sheet, cell), value in _input_cells(a, h).items():
        workbook[sheet][cell] = value

    inputs_sheet = workbook[n.SHEET_INPUTS]
    for name, field in n.SCALAR_FIELDS.items():
        cell = f"C{n.SCALAR_INPUTS[name][1:]}"
        inputs_sheet[cell] = _provenance_label(a, a.provenance.get(field, ""))
    for name, field in n.VECTOR_FIELDS.items():
        cell = f"B{n.VECTOR_INPUTS[name]}"
        inputs_sheet[cell] = _provenance_label(a, a.provenance.get(field, ""))
    for offset, note in enumerate(a.notes, start=1):
        inputs_sheet[f"A{n.NOTES_HEADER_ROW + offset}"] = note

    history_sheet = workbook[n.SHEET_HISTORY]
    columns = n.HISTORY_COLUMNS[-len(h.years) :]
    for name, row in n.HISTORY_ROWS.items():
        series = getattr(h, name.removeprefix("hist_"))[-len(columns) :]
        for column, amount in zip(columns, series, strict=True):
            history_sheet[f"{column}{row}"] = amount

    if len(probabilities) > n.PROB_ROWS:
        raise ValuationError(f"Лист Probabilities вмещает {n.PROB_ROWS} строк")
    prob_sheet = workbook[n.SHEET_PROBABILITIES]
    tables = dict.fromkeys(
        [a.statistics.growth_table, *(probability.growth_table for probability in probabilities)]
    )
    populations = " ".join(
        f"{GROWTH_TABLE_LABELS[table]}: {REFERENCE_POPULATIONS[table]}." for table in tables
    )
    prob_sheet[n.PROB_META_CELL] = (
        f"Дата оценки {a.value_date}. Таблица роста: "
        f"{GROWTH_TABLE_LABELS[a.statistics.growth_table]}. {populations} "
        f"Инфляция {a.statistics.inflation:.1%}. {a.statistics.size_deflator_note}."
    )
    prob_sheet[n.SNAPSHOT_FAIR_VALUE_CELL] = valuation.fair_value
    prob_sheet[n.SNAPSHOT_PRICE_CELL] = a.price
    for column, growth in zip(n.YEAR_COLUMNS, a.revenue_growth, strict=True):
        prob_sheet[f"{column}{n.SNAPSHOT_GROWTH_ROW}"] = growth
    for row, probability in enumerate(probabilities, start=n.PROB_FIRST_ROW):
        fields: tuple[str | int | float, ...] = (
            probability.metric,
            probability.horizon_years,
            probability.value_nominal,
            probability.value_real,
            probability.size_bucket,
            "" if probability.p_at_least is None else probability.p_at_least,
            probability.p_low,
            probability.p_high,
            probability.method,
            probability.conditioning,
        )
        for column, item in zip(n.PROB_COLUMNS, fields, strict=True):
            prob_sheet[f"{column}{row}"] = item
        for column in ("C", "D", "F", "G", "H"):
            prob_sheet[f"{column}{row}"].number_format = "0.0%"
    for row, comparison in enumerate(comparisons, start=n.COMPARISON_FIRST_ROW):
        values: tuple[str | float, ...] = (
            GROWTH_TABLE_LABELS[comparison.growth_table],
            "" if comparison.fair_value is None else comparison.fair_value,
            "" if comparison.upside is None else comparison.upside,
            comparison.error or "",
        )
        for column, item in zip(n.COMPARISON_COLUMNS, values, strict=True):
            prob_sheet[f"{column}{row}"] = item
        prob_sheet[f"C{row}"].number_format = "0.0%"

    workbook.calculation.fullCalcOnLoad = True
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
