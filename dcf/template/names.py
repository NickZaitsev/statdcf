"""Адреса именованных диапазонов шаблона: единственный контракт Python и Excel."""

from pathlib import Path

TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "resources" / "dcf_template.xlsx"

SHEET_INPUTS = "Inputs"
SHEET_HISTORY = "History"
SHEET_FORECAST = "Forecast"
SHEET_TERMINAL = "Terminal"
SHEET_VALUATION = "Valuation"
SHEET_PROBABILITIES = "Probabilities"

YEAR_COLUMNS = tuple("CDEFGHIJKL")
HISTORY_COLUMNS = tuple("BCDEFGHIJK")

SCALAR_INPUTS = {
    "in_base_revenue": "B4",
    "in_tax": "B5",
    "in_rf": "B6",
    "in_beta": "B7",
    "in_erp": "B8",
    "in_kd": "B9",
    "in_wd": "B10",
    "in_tg": "B11",
    "in_fade": "B12",
    "in_ronic": "B13",  # 0 = RONIC равен WACC
    "in_price": "B14",
    "in_shares": "B15",
    "in_net_debt": "B16",
    "in_sbc_addback": "B17",
    "in_opening_nwc": "B18",
    "in_opening_nol": "B19",
    "in_nol_limit": "B20",
    "in_roll_years": "B21",
    "in_dps": "B22",
}

SCALAR_FIELDS = {
    "in_tax": "tax_rate",
    "in_rf": "rf",
    "in_beta": "beta",
    "in_erp": "erp",
    "in_kd": "cost_of_debt",
    "in_wd": "debt_weight",
    "in_tg": "terminal_growth",
    "in_fade": "fade_years",
    "in_ronic": "ronic",
    "in_price": "price",
    "in_shares": "shares",
    "in_net_debt": "net_debt",
    "in_sbc_addback": "sbc_addback",
    "in_opening_nwc": "opening_nwc",
    "in_opening_nol": "opening_nol",
    "in_nol_limit": "nol_usage_limit",
    "in_dps": "dividends_per_share",
}

VECTOR_HEADER_ROW = 24
VECTOR_INPUTS = {
    "in_years": 25,
    "in_growth": 26,
    "in_margin": 27,
    "in_da_pct": 28,
    "in_maint_pct": 29,
    "in_capex_int": 30,
    "in_capex_override": 31,
    "in_capex_use_override": 32,
    "in_nwc_rev": 33,
    "in_sbc_pct": 34,
}

VECTOR_FIELDS = {
    "in_years": "years",
    "in_growth": "revenue_growth",
    "in_margin": "ebitda_margin",
    "in_da_pct": "da_pct",
    "in_maint_pct": "maintenance_capex_pct",
    "in_capex_int": "capex_intensity",
    "in_capex_override": "capex_override",
    "in_nwc_rev": "nwc_to_revenue",
    "in_sbc_pct": "sbc_pct",
}

NOTES_HEADER_ROW = 36

HISTORY_ROWS = {
    "hist_years": 3,
    "hist_revenue": 4,
    "hist_operating_income": 5,
    "hist_da": 6,
    "hist_capex": 7,
    "hist_sbc": 8,
    "hist_delta_nwc": 9,
    "hist_pretax_income": 10,
    "hist_tax": 11,
    "hist_net_income": 12,
    "hist_shares_diluted": 13,
    "hist_cash": 14,
    "hist_debt": 15,
    "hist_equity": 16,
    "hist_receivables": 17,
    "hist_inventory": 18,
    "hist_accounts_payable": 19,
    "hist_deferred_revenue": 20,
    "hist_dividends_paid": 21,
}

SCALAR_OUTPUTS = {
    "out_wacc": "B5",
    "out_pv_explicit": "B17",
    "out_pv_terminal": "B21",
    "out_ev": "B22",
    "out_fair_value": "B26",
    "out_upside": "B27",
    "out_tv_share": "B28",
    "out_terminal_nopat": "B30",
}
OUT_FCFF_ROW = 9

PROB_STATUS_CELL = "A3"
PROB_META_CELL = "A4"
PROB_HEADER_ROW = 5
PROB_FIRST_ROW = 6
PROB_ROWS = 12
PROB_COLUMNS = tuple("ABCDEFGHIJ")
SNAPSHOT_FAIR_VALUE_CELL = "B19"
SNAPSHOT_PRICE_CELL = "B20"
SNAPSHOT_GROWTH_ROW = 21
COMPARISON_TITLE_CELL = "A23"
COMPARISON_HEADER_ROW = 24
COMPARISON_FIRST_ROW = 25
COMPARISON_ROWS = 2
COMPARISON_COLUMNS = tuple("ABCD")
