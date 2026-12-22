"""HTTP API. Запуск: uv run --env-file .env uvicorn dcf.api.app:app."""

import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from dcf.assumptions.baseline import BaselineDataError
from dcf.baserates.probability import p_growth_at_least, size_bucket
from dcf.data.adapter_fmp import FmpDataError, UnsupportedCompanyError, load_company
from dcf.data.fmp import (
    FmpClient,
    FmpConfigError,
    FmpQuotaExceededError,
    FmpRequestError,
    normalize_symbol,
)
from dcf.data.quality import IncompleteDataError
from dcf.data.sec import SecClient, SecConfigError, SecRequestError
from dcf.engine.evaluate import XLSX_MEDIA_TYPE, ValuationError
from dcf.pipeline import company_baseline, export_report
from dcf.reverse import ReverseResult, ValuationReport, build_report, solve_implied_growth
from dcf.schema import (
    DEFAULT_GROWTH_TABLE,
    Assumptions,
    GrowthTable,
    History,
    MarketData,
    Probability,
    StatisticalContext,
)

logger = logging.getLogger(__name__)

ClientFactory = Callable[[], FmpClient]
SecFactory = Callable[[], SecClient]

HTTP_PAYMENT_REQUIRED = 402


class CompanyOverview(BaseModel):
    history: History
    market: MarketData


class BaselineRequest(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)


class ValuationRequest(BaseModel):
    symbol: str
    assumptions: Assumptions


class HealthResponse(BaseModel):
    status: str
    fmp_quota_remaining: int | None


class _ClientHolder[C: (FmpClient, SecClient)]:
    """Клиент создаётся при первом запросе: без настроек сервис всё равно отвечает на /health."""

    def __init__(self, factory: Callable[[], C]) -> None:
        self._factory: Callable[[], C] = factory
        self._client: C | None = None
        self._lock = threading.Lock()

    def get(self) -> C:
        with self._lock:
            if self._client is None:
                self._client = self._factory()
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


def _error(status: int, detail: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, **extra})


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(FmpDataError)
    async def _missing_fields(_: Request, exc: FmpDataError) -> JSONResponse:
        return _error(422, "В данных FMP нет нужных полей", missing=exc.missing)

    @app.exception_handler(UnsupportedCompanyError)
    async def _unsupported(_: Request, exc: UnsupportedCompanyError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(BaselineDataError)
    async def _baseline(_: Request, exc: BaselineDataError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(ValuationError)
    async def _valuation(_: Request, exc: ValuationError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(IncompleteDataError)
    async def _incomplete(_: Request, exc: IncompleteDataError) -> JSONResponse:
        issues = [issue.model_dump() for issue in exc.issues]
        return _error(422, "Нет существенных данных для оценки", issues=issues)

    @app.exception_handler(SecConfigError)
    async def _sec_config(_: Request, exc: SecConfigError) -> JSONResponse:
        logger.error("SEC не настроен: %s", exc)
        return _error(503, "Сервис данных SEC не настроен")

    @app.exception_handler(SecRequestError)
    async def _sec_upstream(_: Request, exc: SecRequestError) -> JSONResponse:
        logger.warning("Ошибка SEC: %s", exc)
        return _error(502, "SEC не ответил корректно")

    @app.exception_handler(FmpQuotaExceededError)
    async def _quota(_: Request, exc: FmpQuotaExceededError) -> JSONResponse:
        response = _error(503, "Суточная квота FMP исчерпана")
        response.headers["Retry-After"] = str(exc.retry_after)
        return response

    @app.exception_handler(FmpConfigError)
    async def _config(_: Request, exc: FmpConfigError) -> JSONResponse:
        logger.error("FMP не настроен: %s", exc)
        return _error(503, "Сервис данных не настроен")

    @app.exception_handler(FmpRequestError)
    async def _upstream(_: Request, exc: FmpRequestError) -> JSONResponse:
        logger.warning("Ошибка FMP: %s", exc)
        if exc.status_code == HTTP_PAYMENT_REQUIRED:
            return _error(422, "Тикер или параметр недоступен на текущем тарифе FMP")
        return _error(502, "FMP не ответил корректно")


def _symbol(symbol: str) -> str:
    try:
        return normalize_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def create_app(
    client_factory: ClientFactory = FmpClient.from_env,
    sec_factory: SecFactory = SecClient.from_env,
) -> FastAPI:
    holder = _ClientHolder(client_factory)
    sec_holder = _ClientHolder(sec_factory)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        holder.close()
        sec_holder.close()

    app = FastAPI(title="DCF Baseline API", version="0.1.0", lifespan=lifespan)
    _register_error_handlers(app)
    Client = Annotated[FmpClient, Depends(holder.get)]
    Sec = Annotated[SecClient, Depends(sec_holder.get)]

    def history_for(client: FmpClient, symbol: str) -> History:
        return load_company(client, _symbol(symbol)).history

    @app.get("/companies/{symbol}/history")
    def company_history(symbol: str, client: Client) -> CompanyOverview:
        data = load_company(client, _symbol(symbol))
        return CompanyOverview(history=data.history, market=data.market)

    @app.post("/companies/{symbol}/baseline")
    def company_baseline_route(
        symbol: str, client: Client, sec: Sec, body: BaselineRequest | None = None
    ) -> Assumptions:
        overrides = body.overrides if body else None
        return company_baseline(client, sec, _symbol(symbol), overrides)

    @app.post("/valuations")
    def create_valuation(body: ValuationRequest, client: Client) -> ValuationReport:
        return build_report(body.assumptions, history_for(client, body.symbol))

    @app.post("/valuations/reverse")
    def reverse_valuation(body: ValuationRequest, client: Client) -> list[ReverseResult]:
        history = history_for(client, body.symbol)
        return [
            solve_implied_growth(body.assumptions, history, path) for path in ("baseline", "flat")
        ]

    @app.post("/valuations/export")
    def export_valuation(body: ValuationRequest, client: Client) -> Response:
        symbol = _symbol(body.symbol)
        history = history_for(client, symbol)
        report = build_report(body.assumptions, history)
        return Response(
            content=export_report(body.assumptions, history, report),
            media_type=XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{symbol}_baseline.xlsx"'},
        )

    @app.get("/base-rates/probability")
    def base_rate_probability(
        cagr: float,
        horizon: int,
        revenue: Annotated[float, Query(gt=0)],
        inflation: float | None = None,
        growth_table: GrowthTable = DEFAULT_GROWTH_TABLE,
    ) -> Probability:
        context = StatisticalContext(growth_table=growth_table)
        if inflation is not None:
            context = context.model_copy(update={"inflation": inflation})
        try:
            return p_growth_at_least(cagr, horizon, size_bucket(revenue, context), context)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/health")
    def health() -> HealthResponse:
        try:
            return HealthResponse(status="ok", fmp_quota_remaining=holder.get().quota_remaining())
        except FmpConfigError:
            return HealthResponse(status="degraded", fmp_quota_remaining=None)

    return app


app = create_app()
