"""Правило пропусков: блокирует цену только то, что может заметно её изменить."""

from dataclasses import dataclass

from pydantic import BaseModel

from dcf.schema import Assumptions, CompanyData


@dataclass(frozen=True)
class QualityParams:
    materiality_share: float = 0.05  # доля предварительного EV, допущение


DEFAULT_QUALITY_PARAMS = QualityParams()


class DataIssue(BaseModel):
    code: str
    field: str
    reason: str
    bound_musd: float
    blocking: bool


class IncompleteDataError(Exception):
    """Пропуск может изменить оценку сильнее порога существенности."""

    def __init__(self, symbol: str, issues: list[DataIssue]) -> None:
        self.symbol = symbol
        self.issues = issues
        fields = ", ".join(issue.field for issue in issues)
        super().__init__(f"{symbol}: цена не считается, нет существенных данных: {fields}")


def _bounds(data: CompanyData, tax_rate: float) -> list[tuple[str, str, str, float]]:
    h, facts, market = data.history, data.facts, data.market
    bounds = []
    if facts.operating_leases is None and facts.finance_leases is None:
        reason = "нет разделения аренды на операционную и финансовую"
        bounds.append(("lease_split", "finance_leases", reason, h.lease_obligations[-1]))
    if facts.long_term_securities is None and facts.equity_stakes is None:
        reason = "нет классификации долгосрочных вложений"
        bounds.append(("investments", "long_term_investments", reason, h.long_term_investments[-1]))
    if facts.loss_carryforward is None:
        losses = sum(max(-pretax, 0.0) for pretax in h.pretax_income)
        reason = "нет отчётного остатка налоговых убытков"
        bounds.append(("tax_losses", "opening_nol", reason, losses * tax_rate))
    if facts.cover_shares is None:
        gap = abs(market.market_cap / market.price - h.shares_diluted[-1]) * market.price
        reason = "нет числа акций с обложки 10-K"
        bounds.append(("cover_shares", "shares", reason, gap))
    return bounds


def assess(
    data: CompanyData,
    assumptions: Assumptions,
    provisional_ev: float,
    params: QualityParams = DEFAULT_QUALITY_PARAMS,
) -> list[DataIssue]:
    threshold = params.materiality_share * max(provisional_ev, 0.0)
    return [
        DataIssue(
            code=code, field=field, reason=reason, bound_musd=bound, blocking=bound > threshold
        )
        for code, field, reason, bound in _bounds(data, assumptions.tax_rate)
        if bound > 0
    ]
