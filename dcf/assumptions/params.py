"""Все параметры baseline: меняются здесь и попадают в примечания к результату."""

from dataclasses import dataclass

from dcf.schema import DEFAULT_GROWTH_TABLE, GrowthTable


@dataclass(frozen=True)
class BaselineParams:
    inflation: float = 0.025
    growth_table: GrowthTable = DEFAULT_GROWTH_TABLE
    comparison_tables: tuple[GrowthTable, ...] = ()
    inflation_adj_to_2015: float = 1.35
    growth_horizon_years: int = 5
    min_analysts: int = 3
    growth_window_years: int = 5
    k_year1: float = 0.30  # корреляция роста за 1 год
    k_years_2_5: float = 0.19  # корреляция 5-летнего роста со следующими 5 годами
    k_years_6_10: float = 0.10  # допущение: данных дальше 5 лет нет
    consensus_weight_year2: float = 0.7  # допущение, веса не оценены по данным
    consensus_weight_year3: float = 0.4  # допущение, дальше только статистика
    margin_window_years: int = 10
    margin_phi: float = 0.90
    margin_own_weight: float = 0.5  # остальное — медиана сектора, если она задана
    pct_window_years: int = 3
    nwc_window_years: int = 5
    nwc_min_years: int = 3
    acquisition_note_share: float = 0.25  # выше этой доли вложений показываем примечание
    cover_shares_tolerance: float = 0.25  # допущение: сильнее обложка расходится только по классам
    nwc_transition_years: int = 5  # допущение: срок перехода от факта к медиане
    nwc_to_revenue_min: float = -0.25  # допущение: одна аномалия не должна дать большой приток
    nwc_to_revenue_max: float = 0.40
    nwc_outlier_mads: float = 3.0
    nwc_outlier_floor: float = 0.01  # на стабильных рядах MAD слишком мал
    tax_window_years: int = 5
    tax_min: float = 0.15
    tax_max: float = 0.26
    tax_default: float = 0.21  # для компаний без положительной прибыли до налога
    capex_window_years: int = 5
    capex_intensity_min: float = 0.0
    capex_intensity_max: float = 2.0
    # Гейты истории: за этими границами год почти наверняка взят не из того тега или не в том
    # масштабе, и оценка не считается.
    history_margin_min: float = -1.0
    history_margin_max: float = 1.0
    revenue_jump_max: float = 3.0  # допущение: органический рост втрое за год у нас редкость
    shares_jump_max: float = 50.0  # дробления бывают до 20:1, ошибки масштаба — от 1000 раз
    # Корректировка Блюма: бета = 0,67 · оценённая + 0,33 · 1,0, затем [beta_min, beta_max].
    beta_raw_weight: float = 0.67
    beta_min: float = 0.6
    beta_max: float = 2.0
    beta_default: float = 1.0
    erp: float = 0.055
    debt_spread: float = 0.015
    terminal_growth_cap: float = 0.025
    fade_years: int = 5


DEFAULT_PARAMS = BaselineParams()
