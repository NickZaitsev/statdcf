"""Генератор dcf_template.xlsx. Запуск: uv run python -m dcf.template.build."""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.worksheet import Worksheet

from dcf.template import names as n

_TITLE_FONT = Font(bold=True, size=13)
_HEADER_FONT = Font(bold=True)
_INPUT_FONT = Font(color="0000FF")
_INPUT_FILL = PatternFill("solid", fgColor="FFF8E1")
_MONEY = "#,##0"
_PERCENT = "0.0%"
_PER_SHARE = "0.00"

# Демонстрационные значения: без них неоконченный шаблон показывал бы #DIV/0!.
_SCALAR_SAMPLES = {
    "in_base_revenue": 1000.0,
    "in_tax": 0.21,
    "in_rf": 0.04,
    "in_beta": 1.0,
    "in_erp": 0.055,
    "in_kd": 0.055,
    "in_wd": 0.1,
    "in_tg": 0.02,
    "in_fade": 5,
    "in_ronic": 0,
    "in_price": 10.0,
    "in_shares": 100.0,
    "in_net_debt": 0.0,
    "in_sbc_addback": 0,
    "in_opening_nwc": 100.0,
    "in_opening_nol": 0.0,
    "in_nol_limit": 0.8,
    "in_roll_years": 0.0,
    "in_dps": 0.0,
}
_VECTOR_SAMPLES = {
    "in_growth": 0.05,
    "in_margin": 0.3,
    "in_da_pct": 0.05,
    "in_maint_pct": 0.05,
    "in_capex_int": 0.5,
    "in_capex_override": 0.0,
    "in_capex_use_override": 0,
    "in_nwc_rev": 0.1,
    "in_sbc_pct": 0.02,
}
_SCALAR_LABELS = {
    "in_base_revenue": "Выручка последнего отчётного года, млн",
    "in_tax": "Ставка налога",
    "in_rf": "Безрисковая ставка",
    "in_beta": "Бета",
    "in_erp": "Премия за риск акций",
    "in_kd": "Стоимость долга до налога",
    "in_wd": "Доля долга",
    "in_tg": "Terminal growth",
    "in_fade": "Лет затухания после прогноза",
    "in_ronic": "RONIC (0 = равен WACC)",
    "in_price": "Цена акции",
    "in_shares": "Акций, млн",
    "in_net_debt": "Чистый долг, млн",
    "in_sbc_addback": "Прибавлять SBC к FCFF (1 = да)",
    "in_opening_nwc": "Операционный NWC на дату баланса, млн",
    "in_opening_nol": "Налоговые убытки на дату баланса, млн",
    "in_nol_limit": "Доля прибыли, закрываемая убытками",
    "in_roll_years": "Лет от даты баланса до даты оценки",
    "in_dps": "Дивиденды на акцию в год",
}
_VECTOR_LABELS = {
    "in_years": "Год",
    "in_growth": "Рост выручки",
    "in_margin": "Маржа EBITDA",
    "in_da_pct": "Амортизация, % выручки",
    "in_maint_pct": "Поддерживающий capex, % выручки",
    "in_capex_int": "Capex на $1 положительного прироста выручки",
    "in_capex_override": "Capex вручную, млн",
    "in_capex_use_override": "Брать capex вручную (1 = да)",
    "in_nwc_rev": "Операционный NWC, % выручки",
    "in_sbc_pct": "SBC, % выручки",
}
_HISTORY_LABELS = {
    "hist_years": "Фин. год",
    "hist_revenue": "Выручка",
    "hist_operating_income": "Операционная прибыль",
    "hist_da": "Амортизация",
    "hist_capex": "Capex",
    "hist_sbc": "SBC",
    "hist_delta_nwc": "Изменение NWC (эффект на деньги)",
    "hist_pretax_income": "Прибыль до налога",
    "hist_tax": "Налог",
    "hist_net_income": "Чистая прибыль",
    "hist_shares_diluted": "Акции, разводнённые",
    "hist_cash": "Деньги и краткосрочные вложения",
    "hist_debt": "Долг",
    "hist_equity": "Собственный капитал",
    "hist_receivables": "Дебиторская задолженность",
    "hist_inventory": "Запасы",
    "hist_accounts_payable": "Кредиторская задолженность",
    "hist_deferred_revenue": "Отложенная выручка",
    "hist_dividends_paid": "Выплаченные дивиденды",
}
_PROB_HEADERS = (
    "Показатель",
    "Горизонт, лет",
    "Номинал",
    "Реально",
    "Корзина",
    "P(не меньше)",
    "P нижняя граница",
    "P верхняя граница",
    "Метод",
    "Условие",
)
_COMPARISON_HEADERS = ("Таблица роста", "Справедливая цена", "Потенциал", "Причина пропуска")


def _title(sheet: Worksheet, text: str) -> None:
    sheet["A1"] = text
    sheet["A1"].font = _TITLE_FONT
    sheet.column_dimensions["A"].width = 42


def _name(workbook: Workbook, name: str, ref: str) -> None:
    workbook.defined_names[name] = DefinedName(name, attr_text=ref)


def _vector_ref(sheet: str, columns: tuple[str, ...], row: int) -> str:
    return f"{sheet}!${columns[0]}${row}:${columns[-1]}${row}"


def _cell_ref(sheet: str, cell: str) -> str:
    return f"{sheet}!${cell[0]}${cell[1:]}"


def _build_inputs(workbook: Workbook, sheet: Worksheet) -> None:
    _title(sheet, "Допущения (синие ячейки заполняет сервис)")
    sheet["A3"] = "Общие"
    sheet["A3"].font = _HEADER_FONT
    sheet["C3"] = "Источник"
    sheet["C3"].font = _HEADER_FONT
    sheet[f"B{n.VECTOR_HEADER_ROW}"] = "Источник"
    sheet[f"B{n.VECTOR_HEADER_ROW}"].font = _HEADER_FONT
    sheet[f"A{n.NOTES_HEADER_ROW}"] = "Примечания"
    sheet[f"A{n.NOTES_HEADER_ROW}"].font = _HEADER_FONT
    for name, cell in n.SCALAR_INPUTS.items():
        sheet[f"A{cell[1:]}"] = _SCALAR_LABELS[name]
        sheet[cell] = _SCALAR_SAMPLES[name]
        sheet[cell].font = _INPUT_FONT
        sheet[cell].fill = _INPUT_FILL
        _name(workbook, name, _cell_ref(n.SHEET_INPUTS, cell))
    for name, row in n.VECTOR_INPUTS.items():
        sheet[f"A{row}"] = _VECTOR_LABELS[name]
        for index, column in enumerate(n.YEAR_COLUMNS):
            cell = sheet[f"{column}{row}"]
            cell.value = 1 + index if name == "in_years" else _VECTOR_SAMPLES[name]
            cell.font = _INPUT_FONT
            cell.fill = _INPUT_FILL
            if name not in {"in_years", "in_capex_use_override", "in_capex_override"}:
                cell.number_format = _PERCENT if name != "in_capex_int" else _PER_SHARE
        _name(workbook, name, _vector_ref(n.SHEET_INPUTS, n.YEAR_COLUMNS, row))


def _build_history(workbook: Workbook, sheet: Worksheet) -> None:
    _title(sheet, "История, млн")
    for name, row in n.HISTORY_ROWS.items():
        sheet[f"A{row}"] = _HISTORY_LABELS[name]
        _name(workbook, name, _vector_ref(n.SHEET_HISTORY, n.HISTORY_COLUMNS, row))


def _input_at(name: str, column: str) -> str:
    return f"{n.SHEET_INPUTS}!{column}${n.VECTOR_INPUTS[name]}"


def _build_forecast(sheet: Worksheet) -> None:
    _title(sheet, "Прогноз FCFF, млн")
    labels = {
        3: "Год",
        4: "Рост выручки",
        5: "Выручка",
        6: "EBITDA",
        7: "Амортизация",
        8: "EBIT",
        9: "Налог на EBIT",
        10: "NOPAT",
        11: "SBC, прибавленный обратно",
        12: "Capex",
        13: "Инвестиции в NWC",
        14: "FCFF",
        15: "Операционный NWC",
        16: "Налоговые убытки на начало года",
        17: "Новые убытки",
        18: "Использовано убытков",
        19: "Налоговые убытки на конец года",
    }
    for row, label in labels.items():
        sheet[f"A{row}"] = label
    sheet["B3"] = "База"
    sheet["B5"] = "=in_base_revenue"
    sheet["B15"] = "=in_opening_nwc"
    sheet["B19"] = "=in_opening_nol"
    previous = "B"
    for column in n.YEAR_COLUMNS:
        sheet[f"{column}3"] = f"={_input_at('in_years', column)}"
        sheet[f"{column}4"] = f"={_input_at('in_growth', column)}"
        sheet[f"{column}5"] = f"={previous}5*(1+{column}4)"
        sheet[f"{column}6"] = f"={column}5*{_input_at('in_margin', column)}"
        sheet[f"{column}7"] = f"={column}5*{_input_at('in_da_pct', column)}"
        sheet[f"{column}8"] = f"={column}6-{column}7"
        sheet[f"{column}9"] = f"=(MAX(0,{column}8)-{column}18)*in_tax"
        sheet[f"{column}10"] = f"={column}8-{column}9"
        sheet[f"{column}11"] = f"={column}5*{_input_at('in_sbc_pct', column)}*in_sbc_addback"
        sheet[f"{column}12"] = (
            f"=IF({_input_at('in_capex_use_override', column)}=1,"
            f"{_input_at('in_capex_override', column)},"
            f"{column}5*{_input_at('in_maint_pct', column)}"
            f"+{_input_at('in_capex_int', column)}*MAX(0,{column}5-{previous}5))"
        )
        sheet[f"{column}13"] = f"={column}15-{previous}15"
        sheet[f"{column}14"] = f"={column}10+{column}7+{column}11-{column}12-{column}13"
        sheet[f"{column}15"] = f"={column}5*{_input_at('in_nwc_rev', column)}"
        sheet[f"{column}16"] = f"={previous}19"
        sheet[f"{column}17"] = f"=MAX(0,-{column}8)"
        sheet[f"{column}18"] = f"=MIN({column}16,MAX(0,{column}8)*in_nol_limit)"
        sheet[f"{column}19"] = f"={column}16+{column}17-{column}18"
        for row in (5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19):
            sheet[f"{column}{row}"].number_format = _MONEY
        sheet[f"{column}4"].number_format = _PERCENT
        previous = column


def _build_terminal(sheet: Worksheet) -> None:
    _title(sheet, "Затухание и terminal value, млн")
    labels = {
        3: "Год затухания",
        4: "Активен",
        5: "Рост выручки",
        6: "Выручка",
        7: "EBITDA",
        8: "Амортизация",
        9: "EBIT",
        10: "NOPAT",
        11: "SBC, прибавленный обратно",
        12: "Capex",
        13: "Инвестиции в NWC",
        14: "FCFF",
        16: "Нормализованный NOPAT последнего года затухания",
        17: "NOPAT следующего года",
        18: "RONIC",
        19: "Terminal value",
        20: "Налоговая выгода остатка убытков",
        21: "Операционный NWC",
        22: "Налоговые убытки на начало года",
        23: "Новые убытки",
        24: "Использовано убытков",
        25: "Налоговые убытки на конец года",
    }
    for row, label in labels.items():
        sheet[f"A{row}"] = label
    last = n.YEAR_COLUMNS[-1]
    sheet["B5"] = f"={n.SHEET_FORECAST}!{last}4"
    sheet["B6"] = f"={n.SHEET_FORECAST}!{last}5"
    sheet["B21"] = f"={n.SHEET_FORECAST}!{last}15"
    sheet["B25"] = f"={n.SHEET_FORECAST}!{last}19"
    previous = "B"
    for index, column in enumerate(n.YEAR_COLUMNS, start=1):
        sheet[f"{column}3"] = index
        sheet[f"{column}4"] = f"=IF({column}3<=in_fade,1,0)"
        sheet[f"{column}5"] = f"=IF({column}4=1,$B$5+(in_tg-$B$5)*{column}3/in_fade,in_tg)"
        sheet[f"{column}6"] = f"={previous}6*(1+{column}5)"
        sheet[f"{column}7"] = f"={column}6*{_input_at('in_margin', '$' + last)}"
        sheet[f"{column}8"] = f"={column}6*{_input_at('in_da_pct', '$' + last)}"
        sheet[f"{column}9"] = f"={column}7-{column}8"
        sheet[f"{column}10"] = f"={column}9-(MAX(0,{column}9)-{column}24)*in_tax"
        sheet[f"{column}11"] = f"={column}6*{_input_at('in_sbc_pct', '$' + last)}*in_sbc_addback"
        sheet[f"{column}12"] = (
            f"={column}6*{_input_at('in_maint_pct', '$' + last)}"
            f"+{_input_at('in_capex_int', '$' + last)}*MAX(0,{column}6-{previous}6)"
        )
        sheet[f"{column}13"] = f"={column}21-{previous}21"
        sheet[f"{column}14"] = f"=({column}10+{column}8+{column}11-{column}12-{column}13)*{column}4"
        sheet[f"{column}21"] = f"={column}6*{_input_at('in_nwc_rev', '$' + last)}"
        sheet[f"{column}22"] = f"={previous}25"
        sheet[f"{column}23"] = f"=MAX(0,-{column}9)"
        sheet[f"{column}24"] = f"=MIN({column}22,MAX(0,{column}9)*in_nol_limit)"
        sheet[f"{column}25"] = f"={column}22+{column}23-{column}24"
        for row in (6, 7, 8, 9, 10, 11, 12, 13, 14, 21, 22, 23, 24, 25):
            sheet[f"{column}{row}"].number_format = _MONEY
        sheet[f"{column}5"].number_format = _PERCENT
        previous = column
    first, final = n.YEAR_COLUMNS[0], n.YEAR_COLUMNS[-1]
    wacc = f"{n.SHEET_VALUATION}!{n.SCALAR_OUTPUTS['out_wacc']}"
    # Terminal value считается с полным налогом: убытки конечны и не прикрывают вечность.
    sheet["B16"] = f"=INDEX({first}9:{final}9,in_fade)*(1-in_tax)"
    sheet["B17"] = "=B16*(1+in_tg)"
    sheet["B18"] = f"=IF(in_ronic>0,in_ronic,{wacc})"
    sheet["B19"] = f"=B17*(1-in_tg/B18)/({wacc}-in_tg)"
    sheet["B20"] = f"=INDEX({first}25:{final}25,in_fade)*in_tax"
    for row in (16, 17, 19, 20):
        sheet[f"B{row}"].number_format = _MONEY
    sheet["B18"].number_format = _PERCENT


def _build_valuation(workbook: Workbook, sheet: Worksheet) -> None:
    _title(sheet, "Оценка")
    first, final = n.YEAR_COLUMNS[0], n.YEAR_COLUMNS[-1]
    rows = {
        3: ("Стоимость капитала", "=in_rf+in_beta*in_erp", _PERCENT),
        4: ("Стоимость долга после налога", "=in_kd*(1-in_tax)", _PERCENT),
        5: ("WACC", "=(1-in_wd)*B3+in_wd*B4", _PERCENT),
        17: ("PV прогнозных лет, млн", f"=SUM({first}10:{final}10)", _MONEY),
        18: ("PV лет затухания, млн", f"=SUM({first}14:{final}14)", _MONEY),
        19: (
            "Фактор дисконтирования конца затухания",
            f"=INDEX({first}12:{final}12,in_fade)",
            "0.0000",
        ),
        20: (
            "PV terminal value, млн",
            f"=({n.SHEET_TERMINAL}!B19+{n.SHEET_TERMINAL}!B20)*B19",
            _MONEY,
        ),
        21: ("PV за горизонтом, млн", "=B18+B20", _MONEY),
        22: ("EV на дату баланса, млн", "=B17+B21", _MONEY),
        23: ("Чистый долг, млн", "=in_net_debt", _MONEY),
        24: ("Стоимость капитала акционеров, млн", "=B22-B23", _MONEY),
        25: ("Акций, млн", "=in_shares", _MONEY),
        26: (
            "Справедливая цена акции на дату оценки",
            "=B29*(1+B3)^in_roll_years-in_dps*in_roll_years",
            _PER_SHARE,
        ),
        27: ("Потенциал к цене", "=B26/in_price-1", _PERCENT),
        28: ("Доля стоимости за горизонтом", "=B21/B22", _PERCENT),
        29: ("Цена на дату баланса", "=B24/B25", _PER_SHARE),
        30: ("Нормализованный NOPAT, млн", f"={n.SHEET_TERMINAL}!B16", _MONEY),
    }
    for row, (label, formula, number_format) in rows.items():
        sheet[f"A{row}"] = label
        sheet[f"B{row}"] = formula
        sheet[f"B{row}"].number_format = number_format
    for row, label in {
        7: "Год прогноза",
        8: "Фактор дисконтирования",
        9: "FCFF",
        10: "PV FCFF",
        11: "Год затухания",
        12: "Фактор дисконтирования",
        13: "FCFF",
        14: "PV FCFF",
    }.items():
        sheet[f"A{row}"] = label
    sheet["A31"] = "Дисконт на середину периода. События после даты баланса не учтены."
    previous_factor = "1"
    for index, column in enumerate(n.YEAR_COLUMNS):
        power = "^0.5" if index == 0 else ""
        sheet[f"{column}7"] = f"={n.SHEET_FORECAST}!{column}3"
        sheet[f"{column}8"] = f"={previous_factor}/(1+$B$5){power}"
        sheet[f"{column}9"] = f"={n.SHEET_FORECAST}!{column}14"
        sheet[f"{column}10"] = f"={column}9*{column}8"
        previous_factor = f"{column}8"
    for column in n.YEAR_COLUMNS:
        sheet[f"{column}11"] = f"={n.SHEET_TERMINAL}!{column}3"
        sheet[f"{column}12"] = f"={previous_factor}/(1+$B$5)"
        sheet[f"{column}13"] = f"={n.SHEET_TERMINAL}!{column}14"
        sheet[f"{column}14"] = f"={column}13*{column}12"
        previous_factor = f"{column}12"
    for column in n.YEAR_COLUMNS:
        for row in (9, 10, 13, 14):
            sheet[f"{column}{row}"].number_format = _MONEY
        for row in (8, 12):
            sheet[f"{column}{row}"].number_format = "0.0000"
    for name, cell in n.SCALAR_OUTPUTS.items():
        _name(workbook, name, _cell_ref(n.SHEET_VALUATION, cell))
    _name(workbook, "out_fcff", _vector_ref(n.SHEET_VALUATION, n.YEAR_COLUMNS, n.OUT_FCFF_ROW))


def _build_probabilities(workbook: Workbook, sheet: Worksheet) -> None:
    _title(sheet, "Снимок вероятностей исходного сценария")
    sheet["A2"] = "Числа не пересчитываются. Выборка: только дожившие компании, не весь рынок."
    sheet[n.SNAPSHOT_FAIR_VALUE_CELL.replace("B", "A")] = "Снимок: справедливая цена"
    sheet[n.SNAPSHOT_PRICE_CELL.replace("B", "A")] = "Снимок: цена акции"
    sheet[f"A{n.SNAPSHOT_GROWTH_ROW}"] = "Снимок: рост выручки"
    first, final = n.YEAR_COLUMNS[0], n.YEAR_COLUMNS[-1]
    fair, price = n.SNAPSHOT_FAIR_VALUE_CELL, n.SNAPSHOT_PRICE_CELL
    growth = f"{first}{n.SNAPSHOT_GROWTH_ROW}:{final}{n.SNAPSHOT_GROWTH_ROW}"
    sheet[n.PROB_STATUS_CELL] = (
        f'=IF({fair}=0,"Снимок не заполнен",'
        f"IF(ABS(out_fair_value/{fair}-1)+ABS(in_price/{price}-1)"
        f"+SUMPRODUCT(ABS(in_growth-{growth}))<0.000001,"
        '"Снимок актуален","Снимок устарел: допущения изменены, сделайте новую выгрузку"))'
    )
    sheet[n.PROB_STATUS_CELL].font = _HEADER_FONT
    for column, header in zip(n.PROB_COLUMNS, _PROB_HEADERS, strict=True):
        cell = sheet[f"{column}{n.PROB_HEADER_ROW}"]
        cell.value = header
        cell.font = _HEADER_FONT
    last_row = n.PROB_FIRST_ROW + n.PROB_ROWS - 1
    ref = (
        f"{n.SHEET_PROBABILITIES}!${n.PROB_COLUMNS[0]}${n.PROB_FIRST_ROW}"
        f":${n.PROB_COLUMNS[-1]}${last_row}"
    )
    _name(workbook, "prob_table", ref)
    sheet[n.COMPARISON_TITLE_CELL] = (
        "Снимок сравнения: та же модель с другой таблицей роста. Не пересчитывается."
    )
    sheet[n.COMPARISON_TITLE_CELL].font = _HEADER_FONT
    for column, header in zip(n.COMPARISON_COLUMNS, _COMPARISON_HEADERS, strict=True):
        cell = sheet[f"{column}{n.COMPARISON_HEADER_ROW}"]
        cell.value = header
        cell.font = _HEADER_FONT


def build_workbook() -> Workbook:
    workbook = Workbook()
    inputs = workbook.active
    assert inputs is not None
    inputs.title = n.SHEET_INPUTS
    _build_inputs(workbook, inputs)
    _build_history(workbook, workbook.create_sheet(n.SHEET_HISTORY))
    _build_forecast(workbook.create_sheet(n.SHEET_FORECAST))
    _build_terminal(workbook.create_sheet(n.SHEET_TERMINAL))
    _build_valuation(workbook, workbook.create_sheet(n.SHEET_VALUATION))
    _build_probabilities(workbook, workbook.create_sheet(n.SHEET_PROBABILITIES))
    return workbook


def build_template(path: Path = n.TEMPLATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    build_workbook().save(path)


if __name__ == "__main__":
    build_template()
