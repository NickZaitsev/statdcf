import re

import pytest
from openpyxl import load_workbook

from dcf.template import names as n
from dcf.template.build import build_workbook


def _formulas() -> list[str]:
    workbook = build_workbook()
    return [
        cell.value
        for sheet in workbook.worksheets
        for row in sheet.iter_rows()
        for cell in row
        if isinstance(cell.value, str) and cell.value.startswith("=")
    ]


def test_committed_template_matches_builder() -> None:
    committed = load_workbook(n.TEMPLATE_PATH)
    built = build_workbook()
    assert committed.sheetnames == built.sheetnames
    for sheet in built.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                assert committed[sheet.title][cell.coordinate].value == cell.value


def test_template_has_every_named_range() -> None:
    defined = set(build_workbook().defined_names)
    expected = {
        *n.SCALAR_INPUTS,
        *n.VECTOR_INPUTS,
        *n.HISTORY_ROWS,
        *n.SCALAR_OUTPUTS,
        "out_fcff",
        "prob_table",
    }
    assert expected <= defined


@pytest.mark.parametrize("sheet", [n.SHEET_FORECAST, n.SHEET_TERMINAL, n.SHEET_VALUATION])
def test_calculation_sheets_have_formulas(sheet: str) -> None:
    worksheet = build_workbook()[sheet]
    assert any(
        isinstance(cell.value, str) and cell.value.startswith("=")
        for row in worksheet.iter_rows()
        for cell in row
    )


def test_only_allowed_functions_are_used() -> None:
    allowed = {"SUM", "SUMPRODUCT", "MIN", "MAX", "IF", "INDEX", "ABS"}
    used = {name for formula in _formulas() for name in re.findall(r"([A-Z][A-Z0-9.]*)\(", formula)}
    assert used <= allowed
