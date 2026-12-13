from contextlib import aclosing, asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import logging
import os
import threading
import time
from typing import AsyncIterator, Literal
from uuid import UUID

from fastapi import (
    Depends,
    File,
    Form,
    FastAPI,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from backend.alert_scheduler import create_alert_scheduler
from backend.alerts import poll_alerts
from backend.auth import (
    get_current_user,
    router as auth_router,
    verify_request_origin,
    verify_websocket_origin,
)
from backend.database import get_db
from backend.discovery import (
    AnalyzeDiscoveryRequest,
    AnnualReportCandidateResponse,
    AnnualReportResponse,
    CreateDiscoveryInvestigationRequest,
    CreateDiscoveryRelationshipRequest,
    DiscoveryAnalysisResponse,
    DiscoveryInstrumentInput,
    DiscoveryInstrumentResponse,
    DiscoveryInvestigationResponse,
    DiscoveryInvestigationSummary,
    DiscoveryRelationshipResponse,
    EvidenceEdge,
    ReviewAnnualReportCandidateRequest,
    analyze_discovery_paths,
)
from backend.models import (
    Alert,
    AlertEvent,
    BacktestRun,
    BacktestTrade as BacktestTradeRecord,
    DiscoveryInvestigation,
    DiscoveryRelationship,
    AnnualReportCandidate,
    AnnualReportRecord,
    InstrumentRecord,
    Portfolio,
    PortfolioTransaction,
    SavedScreen,
    User,
    Watchlist,
    WatchlistItem,
)
from backend.annual_reports import (
    MAX_PDF_BYTES,
    AnnualReportError,
    extract_pdf_pages,
    identify_relationships,
    report_digest,
)
from backend.portfolio import (
    PortfolioRisk,
    PortfolioTransactionInput,
    calculate_ledger,
    calculate_portfolio_risk,
)
from backend.market_data import (
    HistoricalCandles,
    InstrumentMetadata,
    MARKET_TIMEZONE,
    MarketQuote,
    ProviderUnavailable,
    get_market_data_provider,
    historical_freshness,
)
from backend.backtesting import BacktestResult, StrategyConfig, run_backtest
from backend.screener import (
    AdvancedScreenerRequest,
    AdvancedScreenerResponse,
    screen_historical_instruments,
)
from backend.analytics import (
    HistoricalPerformance,
    PatternDetection,
    calculate_indicators,
    calculate_historical_performance,
    detect_range_breakouts,
)
from backend.news import (
    NewsServiceError,
    NewsServiceUnavailable,
    explain_risk_meter_with_gemini,
    fetch_financial_news,
    summarize_research_with_gemini,
    summarize_news_with_gemini,
)
from backend.risk_meter import (
    RiskMeterPortfolioContext,
    RiskMeterResponse,
    apply_ai_explanation,
    build_risk_meter,
)

logger = logging.getLogger(__name__)


def provider_http_exception(error: ProviderUnavailable) -> HTTPException:
    headers = (
        {"Retry-After": str(error.retry_after)}
        if error.retry_after is not None
        else None
    )
    return HTTPException(
        status_code=error.status_code,
        detail=str(error),
        headers=headers,
    )


class ScreenerRequest(BaseModel):
    min_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    min_change_percent: float | None = Field(default=None, allow_inf_nan=False)
    max_change_percent: float | None = Field(default=None, allow_inf_nan=False)
    min_volume: int | None = Field(default=None, ge=0)
    exchange: Literal["NSE", "BSE"] | None = None
    combine: Literal["AND", "OR"] = "AND"

    @model_validator(mode="after")
    def validate_ranges(self) -> "ScreenerRequest":
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price must be less than or equal to max_price")
        if (
            self.min_change_percent is not None
            and self.max_change_percent is not None
            and self.min_change_percent > self.max_change_percent
        ):
            raise ValueError(
                "min_change_percent must be less than or equal to max_change_percent"
            )
        return self


class SavedScreenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    filters: AdvancedScreenerRequest


class SavedScreenResponse(BaseModel):
    id: str
    name: str
    filters: dict
    created_at: datetime
    updated_at: datetime


class IndicatorResponse(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    timeframe: Literal["1d"]
    data_status: Literal["HISTORICAL"]
    freshness_status: Literal["RECENT_HISTORY", "STALE_HISTORY", "UNKNOWN"]
    source: str
    data_as_of: datetime | None
    indicators: dict[str, list[float | None]]
    performance: HistoricalPerformance


class PatternResponse(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    timeframe: Literal["1d"]
    data_status: Literal["HISTORICAL"]
    freshness_status: Literal["RECENT_HISTORY", "STALE_HISTORY", "UNKNOWN"]
    source: str
    data_as_of: datetime | None
    patterns: list[PatternDetection]


class NewsArticleResponse(BaseModel):
    source: str
    source_id: str
    headline: str
    summary: str
    url: str
    published_at: datetime
    related_symbols: list[str]


class NewsResponse(BaseModel):
    data_status: Literal["NEWS"]
    source: str
    articles: list[NewsArticleResponse]
    ai_status: Literal["NOT_REQUESTED", "NO_ARTICLES", "UNAVAILABLE", "AVAILABLE"]
    ai_summary: str | None


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=32)
    exchange: Literal["NSE", "BSE"]
    period: Literal["1M", "3M", "6M", "1Y"] = "3M"

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        return InstrumentMetadata(symbol=value, exchange="NSE", name=value).symbol


class RiskMeterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=32)
    exchange: Literal["NSE", "BSE"]
    period: Literal["1M", "3M", "6M", "1Y"] = "3M"
    portfolio_id: UUID | None = None
    include_ai_explanation: bool = False

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        return InstrumentMetadata(symbol=value, exchange="NSE", name=value).symbol


class ResearchSourceReference(BaseModel):
    kind: Literal["HISTORICAL_DATA", "NEWS"]
    source: str
    title: str
    url: str | None = None
    as_of: datetime | None = None


class ResearchDataResponse(BaseModel):
    status: Literal["HISTORICAL", "UNAVAILABLE", "ERROR"]
    source: str | None
    freshness_status: Literal["RECENT_HISTORY", "STALE_HISTORY", "UNKNOWN"] | None
    data_as_of: datetime | None
    candle_count: int
    period_return_percent: float | None
    annualized_volatility_percent: float | None
    daily_return_observations: int
    indicators: dict[str, float | None]
    message: str | None


class ResearchNewsResponse(BaseModel):
    status: Literal["AVAILABLE", "NO_ARTICLES", "UNAVAILABLE", "ERROR"]
    source: str | None
    articles: list[NewsArticleResponse]
    message: str | None


class ResearchAIResponse(BaseModel):
    status: Literal["AVAILABLE", "NOT_CONFIGURED", "NO_SOURCES", "ERROR"]
    summary: str | None
    message: str | None


class ResearchResponse(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    period: Literal["1M", "3M", "6M", "1Y"]
    data: ResearchDataResponse
    news: ResearchNewsResponse
    ai: ResearchAIResponse
    risk_considerations: list[str]
    source_references: list[ResearchSourceReference]
    limitations: list[str]


class CreateWatchlistRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class WatchlistInstrumentRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    exchange: Literal["NSE", "BSE"]

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        return InstrumentMetadata(
            symbol=value, exchange="NSE", name=value
        ).symbol


class WatchlistInstrumentResponse(BaseModel):
    id: str
    symbol: str
    exchange: Literal["NSE", "BSE"]
    added_at: datetime


class WatchlistResponse(BaseModel):
    id: str
    name: str
    created_at: datetime
    instruments: list[WatchlistInstrumentResponse]


class CreateAlertRequest(WatchlistInstrumentRequest):
    operator: Literal["ABOVE", "BELOW"]
    target_price: float = Field(gt=0, allow_inf_nan=False)
    cooldown_seconds: int = Field(default=3600, ge=60, le=604800)


class AlertResponse(BaseModel):
    id: str
    symbol: str
    exchange: Literal["NSE", "BSE"]
    operator: Literal["ABOVE", "BELOW"]
    target_price: float
    cooldown_seconds: int
    enabled: bool
    created_at: datetime


class UpdateAlertRequest(BaseModel):
    enabled: bool


class AlertEventResponse(BaseModel):
    id: str
    alert_id: str
    symbol: str
    exchange: Literal["NSE", "BSE"]
    message: str
    triggered_value: float
    data_status: Literal["HISTORICAL", "UNAVAILABLE"]
    data_as_of: datetime | None
    created_at: datetime
    read_at: datetime | None


class AlertPollResponse(BaseModel):
    created_events: int
    skipped_alerts: int
    data_status: Literal["HISTORICAL"]
    message: str


class RunBacktestRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    exchange: Literal["NSE", "BSE"]
    start: date | None = None
    end: date | None = None
    strategy: StrategyConfig

    @model_validator(mode="after")
    def validate_date_range(self) -> "RunBacktestRequest":
        if self.start and self.end and self.start > self.end:
            raise ValueError("start date must be on or before end date")
        return self


class RunBacktestResponse(BaseModel):
    id: str
    symbol: str
    exchange: Literal["NSE", "BSE"]
    source: str
    result: BacktestResult


class CreatePortfolioRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    initial_cash: float = Field(default=0, ge=0, allow_inf_nan=False)


class PortfolioResponse(BaseModel):
    id: str
    name: str
    currency: str
    initial_cash: float
    created_at: datetime


class HoldingResponse(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    quantity: float
    average_cost: float
    invested_amount: float
    historical_last_close: float | None
    market_value: float | None
    realized_pnl: float
    unrealized_pnl: float | None
    allocation_percent: float | None
    price_status: Literal["HISTORICAL", "UNAVAILABLE"]
    price_message: str | None
    price_as_of: datetime | None
    freshness_status: Literal["RECENT_HISTORY", "STALE_HISTORY", "UNKNOWN"]


class PortfolioOverviewResponse(BaseModel):
    portfolio_id: str
    initial_cash: float
    cash_balance: float
    total_invested_capital: float
    cash_allocation_percent: float | None
    total_value: float | None
    realized_pnl: float
    unrealized_pnl: float | None
    valuation_status: Literal["HISTORICAL", "PARTIAL", "UNAVAILABLE", "CASH_ONLY"]
    price_source: str
    freshness_status: Literal[
        "RECENT_HISTORY", "STALE_HISTORY", "MIXED_HISTORY", "UNKNOWN"
    ]
    data_as_of: datetime | None
    holdings: list[HoldingResponse]
    risk: PortfolioRisk


class PortfolioTransactionResponse(BaseModel):
    id: str
    symbol: str
    exchange: Literal["NSE", "BSE"]
    side: Literal["BUY", "SELL"]
    quantity: float
    price: float
    fees: float
    transacted_at: datetime


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    scheduler = create_alert_scheduler()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.stop()


app = FastAPI(
    title="FinSight AI API",
    version="0.1.0",
    description="FinSight AI API with explicitly selected market-data providers.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv(
            "AUTH_ALLOWED_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000",
        ).split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(auth_router, prefix="/api/v1")

@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "finsight-api"}


@app.get("/api/v1/health/ready")
def readiness(database: Session = Depends(get_db)) -> dict[str, str]:
    try:
        database.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        raise HTTPException(
            status_code=503, detail="Database readiness check failed."
        ) from error
    return {"status": "ready", "database": "ok"}


@app.get("/api/v1/instruments")
def list_instruments() -> None:
    raise HTTPException(
        status_code=410,
        detail="This legacy endpoint served illustrative demo records. Use /api/v1/market-data/instruments/search.",
    )


@app.post("/api/v1/screener")
def screen_instruments(_filters: ScreenerRequest) -> None:
    raise HTTPException(
        status_code=410,
        detail="This legacy endpoint screened illustrative demo records. Use /api/v1/market-data/screener.",
    )


@app.get("/api/v1/instruments/{symbol}")
def get_instrument(symbol: str) -> None:
    raise HTTPException(
        status_code=410,
        detail="This legacy endpoint served illustrative demo records. Use /api/v1/market-data/instruments/search.",
    )


@app.get("/api/v1/market-data/status")
def market_data_status() -> dict[str, object]:
    return get_market_data_provider().status()


@app.get(
    "/api/v1/market-data/instruments/{exchange}/{symbol}/quote",
    response_model=MarketQuote,
)
def market_quote(
    exchange: Literal["NSE", "BSE"],
    symbol: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"),
) -> MarketQuote:
    try:
        return get_market_data_provider().market_quote(symbol, exchange)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.websocket(
    "/api/v1/market-data/instruments/{exchange}/{symbol}/stream",
    dependencies=[Depends(verify_websocket_origin), Depends(get_current_user)],
)
async def stream_market_data(
    websocket: WebSocket,
    exchange: Literal["NSE", "BSE"],
    symbol: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"),
) -> None:
    await websocket.accept()
    stream_quotes = getattr(get_market_data_provider(), "stream_quotes", None)
    if not callable(stream_quotes):
        await websocket.send_json(
            {"detail": "The selected market-data provider does not support streaming."}
        )
        await websocket.close(code=1013)
        return
    try:
        stream = stream_quotes(symbol, exchange)
        async with aclosing(stream):
            async for quote in stream:
                await websocket.send_json(quote.model_dump(mode="json"))
    except ProviderUnavailable as error:
        try:
            await websocket.send_json(
                {"detail": str(error), "status_code": error.status_code}
            )
            await websocket.close(code=1011)
        except WebSocketDisconnect:
            return
    except WebSocketDisconnect:
        return


@app.get("/api/v1/news", response_model=NewsResponse)
def financial_news(
    limit: int = Query(default=20, ge=1, le=50),
    symbol: str | None = Query(default=None, min_length=1, max_length=32),
    summarize_ai: bool = False,
) -> NewsResponse:
    try:
        articles = fetch_financial_news(limit=limit, symbol=symbol)
    except NewsServiceUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except NewsServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    summary = None
    if summarize_ai and articles:
        try:
            summary = summarize_news_with_gemini(articles)
        except NewsServiceError as error:
            logger.warning("Gemini news summary unavailable: %s", error)
    return NewsResponse(
        data_status="NEWS",
        source="Finnhub",
        articles=articles,
        ai_status=(
            "NOT_REQUESTED"
            if not summarize_ai
            else "NO_ARTICLES"
            if not articles
            else "AVAILABLE"
            if summary
            else "UNAVAILABLE"
        ),
        ai_summary=summary,
    )


RESEARCH_RATE_WINDOW_SECONDS = 60
RESEARCH_RATE_LIMIT = 5
research_attempts: dict[str, list[float]] = {}
research_attempts_lock = threading.Lock()


def _check_research_rate_limit(user: User) -> None:
    now = time.monotonic()
    with research_attempts_lock:
        for user_id in list(research_attempts):
            recent = [
                stamp
                for stamp in research_attempts[user_id]
                if now - stamp < RESEARCH_RATE_WINDOW_SECONDS
            ]
            if recent:
                research_attempts[user_id] = recent
            else:
                research_attempts.pop(user_id, None)
        recent = research_attempts.get(user.id, [])
        if len(recent) >= RESEARCH_RATE_LIMIT:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Research request limit reached. Try again shortly.",
                headers={"Retry-After": str(RESEARCH_RATE_WINDOW_SECONDS)},
            )
        recent.append(now)
        research_attempts[user.id] = recent


@app.post(
    "/api/v1/research",
    response_model=ResearchResponse,
    dependencies=[Depends(verify_request_origin)],
)
def financial_research(
    payload: ResearchRequest,
    user: User = Depends(get_current_user),
) -> ResearchResponse:
    _check_research_rate_limit(user)
    today = datetime.now(MARKET_TIMEZONE).date()
    period_days = {"1M": 30, "3M": 90, "6M": 180, "1Y": 365}[payload.period]
    start = today - timedelta(days=period_days)
    provider = get_market_data_provider()
    candles = []
    data_status: Literal["HISTORICAL", "UNAVAILABLE", "ERROR"] = "UNAVAILABLE"
    data_message: str | None = None
    try:
        candles = provider.historical_daily_candles(
            payload.symbol, payload.exchange, start, today
        )[-500:]
        data_status = "HISTORICAL" if candles else "UNAVAILABLE"
        if not candles:
            data_message = "No historical candles were returned for this symbol and period."
    except ProviderUnavailable as error:
        data_status = (
            "UNAVAILABLE" if provider.status().get("configured") is False else "ERROR"
        )
        data_message = str(error)
    except ValueError as error:
        data_status = "ERROR"
        data_message = str(error)

    performance = calculate_historical_performance(candles)
    calculated = calculate_indicators(candles)

    def latest_value(name: str) -> float | None:
        return next(
            (value for value in reversed(calculated[name]) if value is not None),
            None,
        )

    data_as_of = candles[-1].timestamp if candles else None
    data = ResearchDataResponse(
        status=data_status,
        source=provider.source_label if candles else None,
        freshness_status=(
            historical_freshness(data_as_of) if candles else None
        ),
        data_as_of=data_as_of,
        candle_count=len(candles),
        period_return_percent=performance.period_return_percent,
        annualized_volatility_percent=performance.annualized_volatility_percent,
        daily_return_observations=performance.daily_return_observations,
        indicators={
            "sma_20": latest_value("sma"),
            "ema_20": latest_value("ema"),
            "rsi_14": latest_value("rsi"),
            "macd": latest_value("macd"),
            "macd_signal": latest_value("macd_signal"),
        },
        message=data_message,
    )

    articles: list[dict] = []
    news_status: Literal["AVAILABLE", "NO_ARTICLES", "UNAVAILABLE", "ERROR"]
    news_message: str | None = None
    try:
        articles = fetch_financial_news(
            limit=10, symbol=f"{payload.exchange}:{payload.symbol}"
        )
        news_status = "AVAILABLE" if articles else "NO_ARTICLES"
        if not articles:
            news_message = "The news provider returned no articles for this symbol."
    except NewsServiceUnavailable as error:
        news_status = "UNAVAILABLE"
        news_message = str(error)
    except NewsServiceError as error:
        news_status = "ERROR"
        news_message = str(error)
    except ValueError as error:
        news_status = "ERROR"
        news_message = str(error)

    references = []
    if candles:
        references.append(
            ResearchSourceReference(
                kind="HISTORICAL_DATA",
                source=provider.source_label,
                title=f"{payload.exchange}:{payload.symbol} daily historical candles",
                as_of=data_as_of,
            )
        )
    news_articles = [NewsArticleResponse.model_validate(article) for article in articles]
    for index, article in enumerate(news_articles, start=1):
        references.append(
            ResearchSourceReference(
                kind="NEWS",
                source=article.source,
                title=f"[{index}] {article.headline}",
                url=article.url,
                as_of=article.published_at,
            )
        )

    has_sources = bool(candles or articles)
    ai_status: Literal["AVAILABLE", "NOT_CONFIGURED", "NO_SOURCES", "ERROR"]
    ai_summary: str | None = None
    ai_message: str | None = None
    if not has_sources:
        ai_status = "NO_SOURCES"
        ai_message = "No historical data or source articles are available to analyze."
    elif not os.getenv("GEMINI_API_KEY", "").strip():
        ai_status = "NOT_CONFIGURED"
        ai_message = "Gemini is not configured; no AI-generated analysis was produced."
    else:
        research_input = {
            "symbol": payload.symbol,
            "exchange": payload.exchange,
            "period": payload.period,
            "historical_data": {
                "status": data.status,
                "source": data.source,
                "freshness_status": data.freshness_status,
                "data_as_of": data.data_as_of.isoformat() if data.data_as_of else None,
                "candle_count": data.candle_count,
                "period_return_percent": data.period_return_percent,
                "annualized_volatility_percent": data.annualized_volatility_percent,
                "indicators": data.indicators,
                "message": data.message,
            },
            "news": [
                {
                    "source_number": index,
                    "source": article.source,
                    "headline": article.headline,
                    "excerpt": article.summary[:1200],
                    "url": article.url,
                    "published_at": article.published_at.isoformat(),
                }
                for index, article in enumerate(news_articles, start=1)
            ],
        }
        try:
            ai_summary = summarize_research_with_gemini(research_input)
            ai_status = "AVAILABLE" if ai_summary else "NOT_CONFIGURED"
            if not ai_summary:
                ai_message = "Gemini did not produce an analysis."
        except NewsServiceError as error:
            ai_status = "ERROR"
            ai_message = str(error)

    risk_considerations = [
        "Historical returns and volatility describe the selected past period; they are not forecasts.",
        "Daily history may be stale and may omit sessions; verify the source and as-of timestamp.",
        "Metrics use available closes and do not account for dividends, corporate actions, taxes, or trading costs.",
        "This research is informational and is not personalized financial advice.",
    ]
    if data.freshness_status == "STALE_HISTORY":
        risk_considerations.append("The latest available historical candle is marked stale.")
    limitations = [
        "This workflow uses daily historical candles only; it provides no live or delayed prices.",
        "News availability, exchange coverage, and data rights depend on the configured provider and account.",
        "AI-generated text can be incomplete or incorrect; verify claims against the linked source data.",
    ]
    return ResearchResponse(
        symbol=payload.symbol,
        exchange=payload.exchange,
        period=payload.period,
        data=data,
        news=ResearchNewsResponse(
            status=news_status,
            source="Finnhub" if articles else None,
            articles=news_articles,
            message=news_message,
        ),
        ai=ResearchAIResponse(
            status=ai_status, summary=ai_summary, message=ai_message
        ),
        risk_considerations=risk_considerations,
        source_references=references,
        limitations=limitations,
    )


def _watchlist_for_user(
    watchlist_id: UUID, user: User, database: Session
) -> Watchlist:
    watchlist = database.scalar(
        select(Watchlist).where(
            Watchlist.id == str(watchlist_id),
            Watchlist.user_id == user.id,
        )
    )
    if not watchlist:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return watchlist


def _alert_for_user(alert_id: UUID, user: User, database: Session) -> Alert:
    alert = database.scalar(
        select(Alert).where(Alert.id == str(alert_id), Alert.user_id == user.id)
    )
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


def _alert_response(alert: Alert, instrument: InstrumentRecord) -> AlertResponse:
    return AlertResponse(
        id=alert.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        operator=alert.condition["operator"],
        target_price=float(alert.condition["target_price"]),
        cooldown_seconds=alert.cooldown_seconds,
        enabled=alert.enabled,
        created_at=alert.created_at,
    )


@app.post(
    "/api/v1/watchlists",
    response_model=WatchlistResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_watchlist(
    payload: CreateWatchlistRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> WatchlistResponse:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Watchlist name cannot be empty")
    watchlist = Watchlist(user_id=user.id, name=name)
    database.add(watchlist)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="A watchlist with this name already exists"
        ) from error
    database.refresh(watchlist)
    return WatchlistResponse(
        id=watchlist.id,
        name=watchlist.name,
        created_at=watchlist.created_at,
        instruments=[],
    )


@app.get("/api/v1/watchlists", response_model=list[WatchlistResponse])
def list_watchlists(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[WatchlistResponse]:
    watchlists = list(
        database.scalars(
            select(Watchlist)
            .where(Watchlist.user_id == user.id)
            .order_by(Watchlist.created_at, Watchlist.id)
        )
    )
    if not watchlists:
        return []
    items = database.execute(
        select(WatchlistItem, InstrumentRecord)
        .join(InstrumentRecord, InstrumentRecord.id == WatchlistItem.instrument_id)
        .where(WatchlistItem.watchlist_id.in_([item.id for item in watchlists]))
        .order_by(WatchlistItem.added_at, WatchlistItem.id)
    ).all()
    instruments_by_watchlist: dict[str, list[WatchlistInstrumentResponse]] = {
        watchlist.id: [] for watchlist in watchlists
    }
    for item, instrument in items:
        instruments_by_watchlist[item.watchlist_id].append(
            WatchlistInstrumentResponse(
                id=item.id,
                symbol=instrument.symbol,
                exchange=instrument.exchange,
                added_at=item.added_at,
            )
        )
    return [
        WatchlistResponse(
            id=watchlist.id,
            name=watchlist.name,
            created_at=watchlist.created_at,
            instruments=instruments_by_watchlist[watchlist.id],
        )
        for watchlist in watchlists
    ]


@app.delete(
    "/api/v1/watchlists/{watchlist_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_request_origin)],
)
def delete_watchlist(
    watchlist_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Response:
    watchlist = _watchlist_for_user(watchlist_id, user, database)
    database.execute(
        delete(WatchlistItem).where(WatchlistItem.watchlist_id == watchlist.id)
    )
    database.delete(watchlist)
    database.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/watchlists/{watchlist_id}/items",
    response_model=WatchlistInstrumentResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def add_watchlist_instrument(
    watchlist_id: UUID,
    payload: WatchlistInstrumentRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> WatchlistInstrumentResponse:
    watchlist = _watchlist_for_user(watchlist_id, user, database)
    instrument = _instrument_for_transaction(
        payload.symbol, payload.exchange, database
    )
    item = WatchlistItem(
        watchlist_id=watchlist.id,
        instrument_id=instrument.id,
    )
    database.add(item)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="Instrument is already in this watchlist"
        ) from error
    database.refresh(item)
    return WatchlistInstrumentResponse(
        id=item.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        added_at=item.added_at,
    )


@app.delete(
    "/api/v1/watchlists/{watchlist_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_request_origin)],
)
def remove_watchlist_instrument(
    watchlist_id: UUID,
    item_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Response:
    watchlist = _watchlist_for_user(watchlist_id, user, database)
    item = database.scalar(
        select(WatchlistItem).where(
            WatchlistItem.id == str(item_id),
            WatchlistItem.watchlist_id == watchlist.id,
        )
    )
    if not item:
        raise HTTPException(status_code=404, detail="Watchlist instrument not found")
    database.delete(item)
    database.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/alerts",
    response_model=AlertResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_alert(
    payload: CreateAlertRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AlertResponse:
    instrument = _instrument_for_transaction(
        payload.symbol, payload.exchange, database
    )
    alert = Alert(
        user_id=user.id,
        instrument_id=instrument.id,
        condition={
            "operator": payload.operator,
            "target_price": payload.target_price,
        },
        cooldown_seconds=payload.cooldown_seconds,
        enabled=True,
    )
    database.add(alert)
    database.commit()
    database.refresh(alert)
    return _alert_response(alert, instrument)


@app.get("/api/v1/alerts", response_model=list[AlertResponse])
def list_alerts(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[AlertResponse]:
    rows = database.execute(
        select(Alert, InstrumentRecord)
        .join(InstrumentRecord, InstrumentRecord.id == Alert.instrument_id)
        .where(Alert.user_id == user.id)
        .order_by(Alert.created_at.desc(), Alert.id)
    ).all()
    return [_alert_response(alert, instrument) for alert, instrument in rows]


@app.patch(
    "/api/v1/alerts/{alert_id}",
    response_model=AlertResponse,
    dependencies=[Depends(verify_request_origin)],
)
def update_alert(
    alert_id: UUID,
    payload: UpdateAlertRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AlertResponse:
    alert = _alert_for_user(alert_id, user, database)
    alert.enabled = payload.enabled
    database.commit()
    database.refresh(alert)
    instrument = database.get(InstrumentRecord, alert.instrument_id)
    if instrument is None:
        raise HTTPException(status_code=404, detail="Alert instrument not found")
    return _alert_response(alert, instrument)


@app.delete(
    "/api/v1/alerts/{alert_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_request_origin)],
)
def delete_alert(
    alert_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Response:
    alert = _alert_for_user(alert_id, user, database)
    database.execute(delete(AlertEvent).where(AlertEvent.alert_id == alert.id))
    database.delete(alert)
    database.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/alerts/poll",
    response_model=AlertPollResponse,
    dependencies=[Depends(verify_request_origin)],
)
def poll_user_alerts(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AlertPollResponse:
    provider = get_market_data_provider()
    provider_status = provider.status()
    if not provider_status.get("configured", False):
        raise HTTPException(
            status_code=503,
            detail=str(provider_status.get("message", "Historical data is unavailable.")),
        )
    try:
        result = poll_alerts(database, provider, user_id=user.id)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return AlertPollResponse(
        created_events=result.created_events,
        skipped_alerts=result.skipped_alerts,
        data_status="HISTORICAL",
        message=(
            f"Evaluated newly timestamped daily bars from {provider.source_label}. "
            "This is not live-price monitoring."
            + (
                f" {result.skipped_alerts} alerts were skipped because their history was unavailable or invalid."
                if result.skipped_alerts
                else ""
            )
        ),
    )


@app.get("/api/v1/alerts/events", response_model=list[AlertEventResponse])
def list_alert_events(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[AlertEventResponse]:
    rows = database.execute(
        select(AlertEvent, Alert, InstrumentRecord)
        .join(Alert, Alert.id == AlertEvent.alert_id)
        .join(InstrumentRecord, InstrumentRecord.id == Alert.instrument_id)
        .where(Alert.user_id == user.id)
        .order_by(AlertEvent.created_at.desc(), AlertEvent.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        AlertEventResponse(
            id=event.id,
            alert_id=alert.id,
            symbol=instrument.symbol,
            exchange=instrument.exchange,
            message=event.message,
            triggered_value=float(event.triggered_value),
            data_status="HISTORICAL" if event.data_timestamp else "UNAVAILABLE",
            data_as_of=event.data_timestamp,
            created_at=event.created_at,
            read_at=event.read_at,
        )
        for event, alert, instrument in rows
    ]


@app.put(
    "/api/v1/alerts/events/{event_id}/read",
    response_model=AlertEventResponse,
    dependencies=[Depends(verify_request_origin)],
)
def mark_alert_event_read(
    event_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AlertEventResponse:
    row = database.execute(
        select(AlertEvent, Alert, InstrumentRecord)
        .join(Alert, Alert.id == AlertEvent.alert_id)
        .join(InstrumentRecord, InstrumentRecord.id == Alert.instrument_id)
        .where(AlertEvent.id == str(event_id), Alert.user_id == user.id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Alert event not found")
    event, alert, instrument = row
    event.read_at = datetime.now(timezone.utc)
    database.commit()
    return AlertEventResponse(
        id=event.id,
        alert_id=alert.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        message=event.message,
        triggered_value=float(event.triggered_value),
        data_status="HISTORICAL" if event.data_timestamp else "UNAVAILABLE",
        data_as_of=event.data_timestamp,
        created_at=event.created_at,
        read_at=event.read_at,
    )


@app.post(
    "/api/v1/market-data/screener",
    response_model=AdvancedScreenerResponse,
)
def screen_historical_data(
    filters: AdvancedScreenerRequest,
) -> AdvancedScreenerResponse:
    try:
        return screen_historical_instruments(
            get_market_data_provider(), filters
        )
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/api/v1/market-data/instruments/search", response_model=list[InstrumentMetadata])
def search_market_instruments(
    query: str = Query(default="", max_length=64),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[InstrumentMetadata]:
    try:
        return get_market_data_provider().search_instruments(query, limit)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error


def _discovery_instrument_response(
    instrument: InstrumentRecord,
) -> DiscoveryInstrumentResponse:
    return DiscoveryInstrumentResponse(
        id=instrument.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        name=instrument.name,
    )


def _discovery_relationship_response(
    relationship_record: DiscoveryRelationship,
) -> DiscoveryRelationshipResponse:
    return DiscoveryRelationshipResponse(
        id=relationship_record.id,
        source=_discovery_instrument_response(relationship_record.source_instrument),
        target=_discovery_instrument_response(relationship_record.target_instrument),
        relation_type=relationship_record.relation_type,
        polarity=relationship_record.polarity,
        source_ref=relationship_record.source_ref,
        evidence_quote=relationship_record.evidence_quote,
        evidence_page=relationship_record.evidence_page,
        source_published_at=relationship_record.source_published_at,
        effective_from=relationship_record.effective_from,
        effective_to=relationship_record.effective_to,
        analyst_strength=float(relationship_record.analyst_strength),
        created_at=relationship_record.created_at,
    )


def _discovery_investigation_for_user(
    investigation_id: UUID,
    user: User,
    database: Session,
) -> DiscoveryInvestigation:
    investigation = database.scalar(
        select(DiscoveryInvestigation).where(
            DiscoveryInvestigation.id == str(investigation_id),
            DiscoveryInvestigation.user_id == user.id,
        )
    )
    if investigation is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    return investigation


def _get_or_create_discovery_instrument(
    instrument_input: DiscoveryInstrumentInput,
    database: Session,
) -> InstrumentRecord:
    instrument = database.scalar(
        select(InstrumentRecord).where(
            InstrumentRecord.exchange == instrument_input.exchange,
            InstrumentRecord.symbol == instrument_input.symbol,
        )
    )
    if instrument is not None:
        return instrument

    instrument = InstrumentRecord(
        symbol=instrument_input.symbol,
        exchange=instrument_input.exchange,
        name=instrument_input.name,
        currency="INR",
        data_source="discovery_investigation",
    )
    database.add(instrument)
    database.flush()
    return instrument


def _annual_report_candidate_response(
    candidate: AnnualReportCandidate,
) -> AnnualReportCandidateResponse:
    return AnnualReportCandidateResponse(
        id=candidate.id,
        entity_name=candidate.entity_name,
        relation_type=candidate.relation_type,
        quote=candidate.quote,
        page_number=candidate.page_number,
        status=candidate.status,
        created_at=candidate.created_at,
        reviewed_at=candidate.reviewed_at,
        graph_relationship_id=candidate.graph_relationship_id,
    )


def _annual_report_for_user(
    report_id: UUID, user: User, database: Session
) -> AnnualReportRecord:
    report = database.scalar(
        select(AnnualReportRecord)
        .join(DiscoveryInvestigation)
        .where(
            AnnualReportRecord.id == str(report_id),
            DiscoveryInvestigation.user_id == user.id,
        )
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Annual report not found")
    return report


def _annual_report_response(
    report: AnnualReportRecord, database: Session
) -> AnnualReportResponse:
    candidates = list(
        database.scalars(
            select(AnnualReportCandidate)
            .where(AnnualReportCandidate.report_id == report.id)
            .order_by(AnnualReportCandidate.created_at, AnnualReportCandidate.id)
        )
    )
    return AnnualReportResponse(
        id=report.id,
        filename=report.filename,
        fiscal_year=report.fiscal_year,
        issuer=_discovery_instrument_response(report.issuer_instrument),
        created_at=report.created_at,
        candidates=[_annual_report_candidate_response(item) for item in candidates],
    )


@app.post(
    "/api/v1/discovery/investigations/{investigation_id}/annual-reports",
    response_model=AnnualReportResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
async def ingest_discovery_annual_report(
    investigation_id: UUID,
    file: UploadFile = File(...),
    issuer_symbol: str = Form(..., min_length=1, max_length=32),
    issuer_exchange: Literal["NSE", "BSE"] = Form(...),
    issuer_name: str = Form(..., min_length=1, max_length=255),
    fiscal_year: str = Form(..., min_length=4, max_length=16),
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AnnualReportResponse:
    investigation = _discovery_investigation_for_user(investigation_id, user, database)
    filename = (file.filename or "annual-report.pdf").replace("\\", "/").split("/")[-1][:255]
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=415, detail="Upload must have a .pdf filename")
    content = await file.read(MAX_PDF_BYTES + 1)
    try:
        pages = extract_pdf_pages(content)
        findings = identify_relationships(pages)
        issuer_input = DiscoveryInstrumentInput(
            symbol=issuer_symbol, exchange=issuer_exchange, name=issuer_name
        )
    except AnnualReportError as error:
        raise HTTPException(status_code=503 if "not configured" in str(error).lower() else 422, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    digest = report_digest(content)
    duplicate = database.scalar(
        select(AnnualReportRecord).where(
            AnnualReportRecord.investigation_id == investigation.id,
            AnnualReportRecord.sha256 == digest,
        )
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="This annual report was already ingested")
    issuer = _get_or_create_discovery_instrument(issuer_input, database)
    report = AnnualReportRecord(
        investigation_id=investigation.id,
        issuer_instrument_id=issuer.id,
        filename=filename,
        fiscal_year=fiscal_year.strip(),
        sha256=digest,
        page_text=pages,
    )
    database.add(report)
    database.flush()
    candidates = [
        AnnualReportCandidate(
            report_id=report.id,
            entity_name=item["entity_name"],
            relation_type=item["relation_type"],
            quote=item["quote"],
            page_number=item["page_number"],
            status="UNVERIFIED",
        )
        for item in findings
    ]
    database.add_all(candidates)
    database.commit()
    database.refresh(report)
    return _annual_report_response(report, database)


@app.get(
    "/api/v1/discovery/investigations/{investigation_id}/annual-reports",
    response_model=list[AnnualReportResponse],
)
def list_discovery_annual_reports(
    investigation_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[AnnualReportResponse]:
    investigation = _discovery_investigation_for_user(investigation_id, user, database)
    reports = list(
        database.scalars(
            select(AnnualReportRecord)
            .where(AnnualReportRecord.investigation_id == investigation.id)
            .order_by(AnnualReportRecord.created_at.desc(), AnnualReportRecord.id)
            .limit(100)
        )
    )
    return [_annual_report_response(report, database) for report in reports]


@app.get(
    "/api/v1/discovery/annual-reports/{report_id}",
    response_model=AnnualReportResponse,
)
def get_discovery_annual_report(
    report_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AnnualReportResponse:
    return _annual_report_response(_annual_report_for_user(report_id, user, database), database)


@app.post(
    "/api/v1/discovery/annual-reports/candidates/{candidate_id}/review",
    response_model=AnnualReportCandidateResponse,
    dependencies=[Depends(verify_request_origin)],
)
def review_discovery_annual_report_candidate(
    candidate_id: UUID,
    payload: ReviewAnnualReportCandidateRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AnnualReportCandidateResponse:
    candidate = database.scalar(
        select(AnnualReportCandidate)
        .join(AnnualReportRecord)
        .join(DiscoveryInvestigation)
        .where(
            AnnualReportCandidate.id == str(candidate_id),
            DiscoveryInvestigation.user_id == user.id,
        )
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="Annual report candidate not found")
    if candidate.status != "UNVERIFIED":
        raise HTTPException(status_code=409, detail="Candidate has already been reviewed")
    report = database.get(AnnualReportRecord, candidate.report_id)
    investigation = database.get(DiscoveryInvestigation, report.investigation_id)
    if payload.action == "REJECT":
        candidate.status = "REJECTED"
        candidate.reviewed_at = datetime.now(timezone.utc)
        database.commit()
        database.refresh(candidate)
        return _annual_report_candidate_response(candidate)

    assert payload.target is not None
    source = report.issuer_instrument
    if (payload.target.exchange, payload.target.symbol) == (source.exchange, source.symbol):
        raise HTTPException(status_code=422, detail="A relationship must connect two instruments")
    target = _get_or_create_discovery_instrument(payload.target, database)
    graph_relationship = DiscoveryRelationship(
        investigation_id=investigation.id,
        source_instrument_id=source.id,
        target_instrument_id=target.id,
        relation_type=candidate.relation_type.lower(),
        polarity="SUPPORTS",
        source_ref=f"annual-report:{report.filename}#page={candidate.page_number}",
        evidence_quote=candidate.quote,
        evidence_page=candidate.page_number,
        source_published_at=payload.source_published_at,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        analyst_strength=payload.analyst_strength,
    )
    database.add(graph_relationship)
    database.flush()
    candidate.status = "APPROVED"
    candidate.reviewed_at = datetime.now(timezone.utc)
    candidate.graph_relationship_id = graph_relationship.id
    database.commit()
    database.refresh(candidate)
    return _annual_report_candidate_response(candidate)


@app.post(
    "/api/v1/discovery/investigations",
    response_model=DiscoveryInvestigationSummary,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_discovery_investigation(
    payload: CreateDiscoveryInvestigationRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> DiscoveryInvestigationSummary:
    investigation = DiscoveryInvestigation(user_id=user.id, name=payload.name)
    database.add(investigation)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="An investigation with this name already exists"
        ) from error
    database.refresh(investigation)
    return DiscoveryInvestigationSummary(
        id=investigation.id,
        name=investigation.name,
        created_at=investigation.created_at,
        relationship_count=0,
    )


@app.get(
    "/api/v1/discovery/investigations",
    response_model=list[DiscoveryInvestigationSummary],
)
def list_discovery_investigations(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[DiscoveryInvestigationSummary]:
    investigations = list(
        database.scalars(
            select(DiscoveryInvestigation)
            .where(DiscoveryInvestigation.user_id == user.id)
            .order_by(DiscoveryInvestigation.created_at, DiscoveryInvestigation.id)
        )
    )
    counts = dict(
        database.execute(
            select(
                DiscoveryRelationship.investigation_id,
                func.count(DiscoveryRelationship.id),
            )
            .where(
                DiscoveryRelationship.investigation_id.in_(
                    [item.id for item in investigations]
                )
            )
            .group_by(DiscoveryRelationship.investigation_id)
        ).all()
    ) if investigations else {}
    return [
        DiscoveryInvestigationSummary(
            id=item.id,
            name=item.name,
            created_at=item.created_at,
            relationship_count=counts.get(item.id, 0),
        )
        for item in investigations
    ]


@app.get(
    "/api/v1/discovery/investigations/{investigation_id}",
    response_model=DiscoveryInvestigationResponse,
)
def get_discovery_investigation(
    investigation_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> DiscoveryInvestigationResponse:
    investigation = _discovery_investigation_for_user(
        investigation_id, user, database
    )
    relationship_records = list(
        database.scalars(
            select(DiscoveryRelationship)
            .where(DiscoveryRelationship.investigation_id == investigation.id)
            .order_by(DiscoveryRelationship.created_at, DiscoveryRelationship.id)
        )
    )
    return DiscoveryInvestigationResponse(
        id=investigation.id,
        name=investigation.name,
        created_at=investigation.created_at,
        relationship_count=len(relationship_records),
        relationships=[
            _discovery_relationship_response(item) for item in relationship_records
        ],
    )


@app.post(
    "/api/v1/discovery/investigations/{investigation_id}/relationships",
    response_model=DiscoveryRelationshipResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def add_discovery_relationship(
    investigation_id: UUID,
    payload: CreateDiscoveryRelationshipRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> DiscoveryRelationshipResponse:
    investigation = _discovery_investigation_for_user(
        investigation_id, user, database
    )
    if (
        payload.source.exchange == payload.target.exchange
        and payload.source.symbol == payload.target.symbol
    ):
        raise HTTPException(
            status_code=422, detail="A relationship must connect two instruments"
        )

    source = _get_or_create_discovery_instrument(payload.source, database)
    target = _get_or_create_discovery_instrument(payload.target, database)
    relationship_record = DiscoveryRelationship(
        investigation_id=investigation.id,
        source_instrument_id=source.id,
        target_instrument_id=target.id,
        relation_type=payload.relation_type,
        polarity=payload.polarity,
        source_ref=payload.source_ref,
        source_published_at=payload.source_published_at,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        analyst_strength=payload.analyst_strength,
    )
    database.add(relationship_record)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="The relationship evidence could not be saved"
        ) from error
    database.refresh(relationship_record)
    return _discovery_relationship_response(relationship_record)


@app.post(
    "/api/v1/discovery/investigations/{investigation_id}/analyze",
    response_model=DiscoveryAnalysisResponse,
    dependencies=[Depends(verify_request_origin)],
)
def analyze_discovery_investigation(
    investigation_id: UUID,
    payload: AnalyzeDiscoveryRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> DiscoveryAnalysisResponse:
    investigation = _discovery_investigation_for_user(
        investigation_id, user, database
    )
    source = database.scalar(
        select(InstrumentRecord).where(
            InstrumentRecord.exchange == payload.source.exchange,
            InstrumentRecord.symbol == payload.source.symbol,
        )
    )
    if source is None:
        raise HTTPException(
            status_code=404, detail="Starting instrument is not in this investigation"
        )

    relationship_count = database.scalar(
        select(func.count(DiscoveryRelationship.id)).where(
            DiscoveryRelationship.investigation_id == investigation.id
        )
    ) or 0
    if relationship_count > 200:
        raise HTTPException(
            status_code=413,
            detail=(
                "Evidence trace is limited to 200 relationship records per analysis; "
                "create a narrower investigation."
            ),
        )

    relationship_records = list(
        database.scalars(
            select(DiscoveryRelationship)
            .where(DiscoveryRelationship.investigation_id == investigation.id)
            .order_by(DiscoveryRelationship.id)
        )
    )
    edges = [
        EvidenceEdge(
            id=item.id,
            source_id=item.source_instrument_id,
            source=_discovery_instrument_response(item.source_instrument),
            target_id=item.target_instrument_id,
            target=_discovery_instrument_response(item.target_instrument),
            relation_type=item.relation_type,
            polarity=item.polarity,
            source_ref=item.source_ref,
            evidence_quote=item.evidence_quote,
            evidence_page=item.evidence_page,
            source_published_at=item.source_published_at,
            effective_from=item.effective_from,
            effective_to=item.effective_to,
            analyst_strength=float(item.analyst_strength),
        )
        for item in relationship_records
    ]
    return analyze_discovery_paths(
        edges,
        source.id,
        payload.as_of or datetime.now(MARKET_TIMEZONE).date(),
    )


@app.get(
    "/api/v1/market-data/instruments/{exchange}/{symbol}/candles",
    response_model=HistoricalCandles,
)
def historical_candles(
    exchange: Literal["NSE", "BSE"],
    symbol: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"),
    start: date | None = None,
    end: date | None = None,
    limit: int = Query(default=2000, ge=1, le=5000),
) -> HistoricalCandles:
    provider = get_market_data_provider()
    try:
        candles = provider.historical_daily_candles(symbol, exchange, start, end)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    candles = candles[-limit:]
    return HistoricalCandles(
        symbol=symbol.upper(),
        exchange=exchange,
        timeframe="1d",
        candles=candles,
        data_status="HISTORICAL",
        freshness_status=historical_freshness(
            candles[-1].timestamp if candles else None
        ),
        source=provider.source_label,
        data_as_of=candles[-1].timestamp if candles else None,
        provenance_note=provider.provenance_note,
    )


@app.get(
    "/api/v1/market-data/instruments/{exchange}/{symbol}/indicators",
    response_model=IndicatorResponse,
)
def instrument_indicators(
    exchange: Literal["NSE", "BSE"],
    symbol: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"),
    sma_period: int = Query(default=20, ge=1, le=252),
    ema_period: int = Query(default=20, ge=1, le=252),
    rsi_period: int = Query(default=14, ge=1, le=252),
    start: date | None = None,
    end: date | None = None,
    limit: int = Query(default=2000, ge=1, le=5000),
) -> IndicatorResponse:
    provider = get_market_data_provider()
    try:
        candles = provider.historical_daily_candles(symbol, exchange, start, end)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    candles = candles[-limit:]
    return IndicatorResponse(
        symbol=symbol.upper(),
        exchange=exchange,
        timeframe="1d",
        data_status="HISTORICAL",
        freshness_status=historical_freshness(
            candles[-1].timestamp if candles else None
        ),
        source=provider.source_label,
        data_as_of=candles[-1].timestamp if candles else None,
        indicators=calculate_indicators(
            candles, sma_period=sma_period, ema_period=ema_period, rsi_period=rsi_period
        ),
        performance=calculate_historical_performance(candles),
    )


@app.get(
    "/api/v1/market-data/instruments/{exchange}/{symbol}/patterns",
    response_model=PatternResponse,
)
def instrument_patterns(
    exchange: Literal["NSE", "BSE"],
    symbol: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"),
    lookback: int = Query(default=20, ge=2, le=252),
    volume_multiplier: float = Query(default=1.5, gt=0, le=100),
    start: date | None = None,
    end: date | None = None,
    limit: int = Query(default=2000, ge=1, le=5000),
) -> PatternResponse:
    provider = get_market_data_provider()
    try:
        candles = provider.historical_daily_candles(symbol, exchange, start, end)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    candles = candles[-limit:]
    return PatternResponse(
        symbol=symbol.upper(),
        exchange=exchange,
        timeframe="1d",
        data_status="HISTORICAL",
        freshness_status=historical_freshness(
            candles[-1].timestamp if candles else None
        ),
        source=provider.source_label,
        data_as_of=candles[-1].timestamp if candles else None,
        patterns=detect_range_breakouts(
            candles, lookback=lookback, volume_multiplier=volume_multiplier
        ),
    )


@app.post(
    "/api/v1/backtests/run",
    response_model=RunBacktestResponse,
    dependencies=[Depends(verify_request_origin)],
)
def run_historical_backtest(
    payload: RunBacktestRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> RunBacktestResponse:
    provider = get_market_data_provider()
    try:
        candles = provider.historical_daily_candles(
            payload.symbol, payload.exchange, payload.start, payload.end
        )
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if len(candles) < 2:
        raise HTTPException(
            status_code=422, detail="At least two historical daily candles are required."
        )
    if len(candles) > 5000:
        raise HTTPException(
            status_code=422,
            detail="Backtests are limited to 5,000 daily candles. Narrow the selected date range.",
        )
    try:
        result = run_backtest(candles, payload.strategy)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    run = BacktestRun(
        user_id=user.id,
        configuration={
            **payload.model_dump(mode="json", exclude={"strategy"}),
            "strategy": payload.strategy.model_dump(mode="json"),
        },
        results=result.model_dump(mode="json"),
    )
    database.add(run)
    database.flush()
    database.add_all(
        [
            BacktestTradeRecord(
                run_id=run.id,
                entry_at=trade.entry_at,
                exit_at=trade.exit_at,
                quantity=trade.quantity,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                net_pnl=trade.net_pnl,
            )
            for trade in result.trades
        ]
    )
    database.commit()
    return RunBacktestResponse(
        id=run.id,
        symbol=payload.symbol.upper(),
        exchange=payload.exchange,
        source=provider.source_label,
        result=result,
    )


def _portfolio_for_user(
    portfolio_id: UUID, user: User, database: Session
) -> Portfolio:
    portfolio = database.scalar(
        select(Portfolio).where(
            Portfolio.id == str(portfolio_id),
            Portfolio.user_id == user.id,
        )
    )
    if not portfolio:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return portfolio


def _transaction_input(
    transaction: PortfolioTransaction, instrument: InstrumentRecord
) -> PortfolioTransactionInput:
    transacted_at = transaction.transacted_at
    if transacted_at.tzinfo is None:
        transacted_at = transacted_at.replace(tzinfo=timezone.utc)
    return PortfolioTransactionInput(
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        side=transaction.side,
        quantity=float(transaction.quantity),
        price=float(transaction.price),
        fees=float(transaction.fees),
        transacted_at=transacted_at,
    )


def _portfolio_transaction_rows(
    portfolio_id: str, database: Session
) -> list[tuple[PortfolioTransaction, InstrumentRecord]]:
    return list(
        database.execute(
            select(PortfolioTransaction, InstrumentRecord)
            .join(InstrumentRecord, InstrumentRecord.id == PortfolioTransaction.instrument_id)
            .where(PortfolioTransaction.portfolio_id == portfolio_id)
            .order_by(PortfolioTransaction.transacted_at, PortfolioTransaction.id)
        ).all()
    )


def _instrument_for_transaction(
    symbol: str, exchange: str, database: Session
) -> InstrumentRecord:
    instrument = database.scalar(
        select(InstrumentRecord).where(
            InstrumentRecord.symbol == symbol,
            InstrumentRecord.exchange == exchange,
        )
    )
    if instrument:
        return instrument
    instrument = InstrumentRecord(
        symbol=symbol,
        exchange=exchange,
        name=symbol,
        currency="INR",
        data_source="user_entered",
    )
    database.add(instrument)
    database.flush()
    return instrument


@app.post(
    "/api/v1/portfolios",
    response_model=PortfolioResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_portfolio(
    payload: CreatePortfolioRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Portfolio:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Portfolio name cannot be empty")
    portfolio = Portfolio(
        user_id=user.id,
        name=name,
        currency="INR",
        initial_cash=payload.initial_cash,
    )
    database.add(portfolio)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="A portfolio with this name already exists"
        ) from error
    database.refresh(portfolio)
    return portfolio


@app.get("/api/v1/portfolios", response_model=list[PortfolioResponse])
def list_portfolios(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[Portfolio]:
    return list(
        database.scalars(
            select(Portfolio)
            .where(Portfolio.user_id == user.id)
            .order_by(Portfolio.created_at.desc())
        )
    )


@app.post(
    "/api/v1/portfolios/{portfolio_id}/transactions",
    response_model=PortfolioTransactionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_portfolio_transaction(
    portfolio_id: UUID,
    payload: PortfolioTransactionInput,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> PortfolioTransactionResponse:
    portfolio = _portfolio_for_user(portfolio_id, user, database)
    rows = _portfolio_transaction_rows(portfolio.id, database)
    entries = [_transaction_input(transaction, instrument) for transaction, instrument in rows]
    try:
        calculate_ledger(float(portfolio.initial_cash), [*entries, payload])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    instrument = _instrument_for_transaction(
        payload.symbol, payload.exchange, database
    )
    transaction = PortfolioTransaction(
        portfolio_id=portfolio.id,
        instrument_id=instrument.id,
        side=payload.side,
        quantity=payload.quantity,
        price=payload.price,
        fees=payload.fees,
        transacted_at=payload.transacted_at,
    )
    database.add(transaction)
    database.commit()
    database.refresh(transaction)
    return PortfolioTransactionResponse(
        id=transaction.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        side=transaction.side,
        quantity=float(transaction.quantity),
        price=float(transaction.price),
        fees=float(transaction.fees),
        transacted_at=transaction.transacted_at.replace(tzinfo=timezone.utc)
        if transaction.transacted_at.tzinfo is None
        else transaction.transacted_at,
    )


@app.get(
    "/api/v1/portfolios/{portfolio_id}/transactions",
    response_model=list[PortfolioTransactionResponse],
)
def list_portfolio_transactions(
    portfolio_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[PortfolioTransactionResponse]:
    portfolio = _portfolio_for_user(portfolio_id, user, database)
    rows = _portfolio_transaction_rows(portfolio.id, database)
    return [
        PortfolioTransactionResponse(
            id=transaction.id,
            symbol=instrument.symbol,
            exchange=instrument.exchange,
            side=transaction.side,
            quantity=float(transaction.quantity),
            price=float(transaction.price),
            fees=float(transaction.fees),
            transacted_at=transaction.transacted_at.replace(tzinfo=timezone.utc)
            if transaction.transacted_at.tzinfo is None
            else transaction.transacted_at,
        )
        for transaction, instrument in rows[offset : offset + limit]
    ]


@app.put(
    "/api/v1/portfolios/{portfolio_id}/transactions/{transaction_id}",
    response_model=PortfolioTransactionResponse,
    dependencies=[Depends(verify_request_origin)],
)
def update_portfolio_transaction(
    portfolio_id: UUID,
    transaction_id: UUID,
    payload: PortfolioTransactionInput,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> PortfolioTransactionResponse:
    portfolio = _portfolio_for_user(portfolio_id, user, database)
    target = database.scalar(
        select(PortfolioTransaction).where(
            PortfolioTransaction.id == str(transaction_id),
            PortfolioTransaction.portfolio_id == portfolio.id,
        )
    )
    if not target:
        raise HTTPException(status_code=404, detail="Transaction not found")
    rows = _portfolio_transaction_rows(portfolio.id, database)
    entries = [
        _transaction_input(transaction, instrument)
        for transaction, instrument in rows
        if transaction.id != target.id
    ]
    try:
        calculate_ledger(float(portfolio.initial_cash), [*entries, payload])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    instrument = _instrument_for_transaction(
        payload.symbol, payload.exchange, database
    )
    target.instrument_id = instrument.id
    target.side = payload.side
    target.quantity = payload.quantity
    target.price = payload.price
    target.fees = payload.fees
    target.transacted_at = payload.transacted_at
    database.commit()
    database.refresh(target)
    return PortfolioTransactionResponse(
        id=target.id,
        symbol=instrument.symbol,
        exchange=instrument.exchange,
        side=target.side,
        quantity=float(target.quantity),
        price=float(target.price),
        fees=float(target.fees),
        transacted_at=target.transacted_at.replace(tzinfo=timezone.utc)
        if target.transacted_at.tzinfo is None
        else target.transacted_at,
    )


@app.delete(
    "/api/v1/portfolios/{portfolio_id}/transactions/{transaction_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_request_origin)],
)
def delete_portfolio_transaction(
    portfolio_id: UUID,
    transaction_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Response:
    portfolio = _portfolio_for_user(portfolio_id, user, database)
    target = database.scalar(
        select(PortfolioTransaction).where(
            PortfolioTransaction.id == str(transaction_id),
            PortfolioTransaction.portfolio_id == portfolio.id,
        )
    )
    if not target:
        raise HTTPException(status_code=404, detail="Transaction not found")
    rows = _portfolio_transaction_rows(portfolio.id, database)
    entries = [
        _transaction_input(transaction, instrument)
        for transaction, instrument in rows
        if transaction.id != target.id
    ]
    try:
        calculate_ledger(float(portfolio.initial_cash), entries)
    except ValueError as error:
        raise HTTPException(
            status_code=409,
            detail=f"Transaction cannot be removed because the remaining ledger is invalid: {error}",
        ) from error
    database.delete(target)
    database.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get(
    "/api/v1/portfolios/{portfolio_id}/overview",
    response_model=PortfolioOverviewResponse,
)
def portfolio_overview(
    portfolio_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> PortfolioOverviewResponse:
    portfolio = _portfolio_for_user(portfolio_id, user, database)
    rows = _portfolio_transaction_rows(portfolio.id, database)
    inputs = [_transaction_input(transaction, instrument) for transaction, instrument in rows]
    try:
        ledger = calculate_ledger(float(portfolio.initial_cash), inputs)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=f"Portfolio ledger is invalid: {error}") from error

    provider = get_market_data_provider()
    holdings: list[HoldingResponse] = []
    history: dict[str, list[tuple[datetime, float]]] = {}
    weights: dict[str, float] = {}
    data_dates = []
    unavailable_count = 0
    total_market_value = 0.0
    total_invested_capital = 0.0
    total_unrealized = 0.0
    for instrument_key, state in ledger.holdings.items():
        if state.quantity <= 0:
            continue
        exchange, symbol = instrument_key.split(":", 1)
        instrument = database.scalar(
            select(InstrumentRecord).where(
                InstrumentRecord.exchange == exchange,
                InstrumentRecord.symbol == symbol,
            )
        )
        if not instrument:
            raise HTTPException(
                status_code=409,
                detail=f"Instrument metadata missing for portfolio holding {instrument_key}.",
            )
        total_invested_capital += float(state.cost_basis)
        last_price = None
        price_as_of = None
        price_message = None
        try:
            candles = provider.historical_daily_candles(
                instrument.symbol, instrument.exchange, None, None
            )
        except ProviderUnavailable:
            candles = []
            price_message = (
                "The configured historical provider failed; valuation is unavailable."
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        candles = candles[-5000:]
        if candles:
            last_price = candles[-1].close
            price_as_of = candles[-1].timestamp
            data_dates.append(price_as_of)
            history[instrument_key] = [
                (candle.timestamp, candle.close) for candle in candles
            ]
            market_value = float(state.quantity) * last_price
            unrealized = (last_price - float(state.average_cost)) * float(state.quantity)
            weights[instrument_key] = market_value
            total_market_value += market_value
            total_unrealized += unrealized
        else:
            unavailable_count += 1
            market_value = None
            unrealized = None
            if price_message is None:
                price_message = "No historical candles are available for valuation."
        holdings.append(
            HoldingResponse(
                symbol=instrument.symbol,
                exchange=instrument.exchange,
                quantity=float(state.quantity),
                average_cost=float(state.average_cost),
                invested_amount=float(state.cost_basis),
                historical_last_close=last_price,
                market_value=market_value,
                realized_pnl=float(state.realized_pnl),
                unrealized_pnl=unrealized,
                allocation_percent=None,
                price_status="HISTORICAL" if last_price is not None else "UNAVAILABLE",
                price_message=price_message,
                price_as_of=price_as_of,
                freshness_status=historical_freshness(price_as_of),
            )
        )

    all_prices_available = unavailable_count == 0
    total_value = (
        float(ledger.cash_balance) + total_market_value if all_prices_available else None
    )
    if not holdings:
        valuation_status = "CASH_ONLY"
        unrealized_total = 0.0
        total_value = float(ledger.cash_balance)
    elif unavailable_count == 0:
        valuation_status = "HISTORICAL"
        unrealized_total = total_unrealized
    elif unavailable_count < len(holdings):
        valuation_status = "PARTIAL"
        unrealized_total = None
    else:
        valuation_status = "UNAVAILABLE"
        unrealized_total = None

    if total_value is not None and total_value > 0:
        for holding in holdings:
            if holding.market_value is not None:
                holding.allocation_percent = holding.market_value / total_value * 100
    risk = calculate_portfolio_risk(history, weights)
    freshness_states = {
        holding.freshness_status
        for holding in holdings
        if holding.price_status == "HISTORICAL"
    }
    freshness_status = (
        "UNKNOWN"
        if not freshness_states
        else next(iter(freshness_states))
        if len(freshness_states) == 1
        else "MIXED_HISTORY"
    )
    return PortfolioOverviewResponse(
        portfolio_id=portfolio.id,
        initial_cash=float(portfolio.initial_cash),
        cash_balance=float(ledger.cash_balance),
        total_invested_capital=total_invested_capital,
        cash_allocation_percent=(
            float(ledger.cash_balance) / total_value * 100
            if total_value is not None and total_value > 0
            else None
        ),
        total_value=total_value,
        realized_pnl=float(ledger.realized_pnl),
        unrealized_pnl=unrealized_total,
        valuation_status=valuation_status,
        price_source=provider.source_label,
        freshness_status=freshness_status,
        data_as_of=max(data_dates, default=None),
        holdings=holdings,
        risk=risk,
    )


@app.post(
    "/api/v1/risk-meter",
    response_model=RiskMeterResponse,
    dependencies=[Depends(verify_request_origin)],
)
def risk_meter(
    payload: RiskMeterRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> RiskMeterResponse:
    provider = get_market_data_provider()
    provider_status = provider.status()
    if not provider_status.get("configured", False):
        raise HTTPException(
            status_code=503,
            detail="Risk assessment unavailable because no configured historical market-data provider is available.",
        )

    period_days = {"1M": 30, "3M": 90, "6M": 180, "1Y": 365}
    end = datetime.now(MARKET_TIMEZONE).date()
    start = end - timedelta(days=period_days[payload.period])
    try:
        candles = provider.historical_daily_candles(
            payload.symbol, payload.exchange, start, end
        )[-500:]
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    performance = calculate_historical_performance(candles)
    calculated = calculate_indicators(candles)

    def latest_value(name: str) -> float | None:
        return next(
            (value for value in reversed(calculated[name]) if value is not None),
            None,
        )

    data_as_of = candles[-1].timestamp if candles else None
    freshness = historical_freshness(data_as_of) if candles else None
    portfolio_context = None
    if payload.portfolio_id is not None:
        overview = portfolio_overview(payload.portfolio_id, user, database)
        holding = next(
            (
                item
                for item in overview.holdings
                if item.symbol == payload.symbol and item.exchange == payload.exchange
            ),
            None,
        )
        portfolio = _portfolio_for_user(payload.portfolio_id, user, database)
        portfolio_context = RiskMeterPortfolioContext(
            portfolio_name=portfolio.name,
            allocation_percent=(
                holding.allocation_percent if holding is not None else None
            ),
            annualized_volatility_percent=(
                overview.risk.annualized_volatility_percent
            ),
            maximum_drawdown_percent=overview.risk.maximum_drawdown_percent,
            data_as_of=overview.data_as_of,
        )

    assessment = build_risk_meter(
        symbol=payload.symbol,
        exchange=payload.exchange,
        period=payload.period,
        latest_close=candles[-1].close if candles else None,
        indicators={
            "sma_20": latest_value("sma"),
            "ema_20": latest_value("ema"),
            "rsi_14": latest_value("rsi"),
            "macd": latest_value("macd"),
            "macd_signal": latest_value("macd_signal"),
        },
        period_return_percent=performance.period_return_percent,
        annualized_volatility_percent=performance.annualized_volatility_percent,
        daily_return_observations=performance.daily_return_observations,
        source=provider.source_label if candles else None,
        data_as_of=data_as_of,
        freshness_status=freshness,
        candle_count=len(candles),
        portfolio_context=portfolio_context,
    )
    if payload.include_ai_explanation:
        if not os.getenv("GEMINI_API_KEY", "").strip():
            return apply_ai_explanation(assessment, configured=False)
        try:
            explanation = explain_risk_meter_with_gemini(
                assessment.model_dump(mode="json", exclude={"ai_explanation"})
            )
            return apply_ai_explanation(assessment, summary=explanation)
        except NewsServiceError as error:
            return apply_ai_explanation(assessment, error_message=str(error))
    return assessment


@app.get("/api/v1/screens", response_model=list[SavedScreenResponse])
def list_saved_screens(
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> list[SavedScreen]:
    return list(
        database.scalars(
            select(SavedScreen)
            .where(SavedScreen.user_id == user.id)
            .order_by(SavedScreen.updated_at.desc())
        )
    )


@app.get("/api/v1/screens/{screen_id}/results", response_model=AdvancedScreenerResponse)
def run_saved_screen(
    screen_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> AdvancedScreenerResponse:
    screen = database.scalar(
        select(SavedScreen).where(
            SavedScreen.id == str(screen_id),
            SavedScreen.user_id == user.id,
        )
    )
    if not screen:
        raise HTTPException(status_code=404, detail="Saved screen not found")
    filters = AdvancedScreenerRequest.model_validate(screen.filters)
    try:
        return screen_historical_instruments(get_market_data_provider(), filters)
    except ProviderUnavailable as error:
        raise provider_http_exception(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/v1/screens",
    response_model=SavedScreenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def save_screen(
    payload: SavedScreenRequest,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> SavedScreen:
    screen = SavedScreen(
        user_id=user.id,
        name=payload.name.strip(),
        filters=payload.filters.model_dump(exclude_none=True),
    )
    if not screen.name:
        raise HTTPException(status_code=422, detail="Screen name cannot be empty")
    database.add(screen)
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=409, detail="A screen with this name already exists"
        ) from error
    database.refresh(screen)
    return screen


@app.delete(
    "/api/v1/screens/{screen_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_request_origin)],
)
def delete_saved_screen(
    screen_id: UUID,
    user: User = Depends(get_current_user),
    database: Session = Depends(get_db),
) -> Response:
    screen = database.scalar(
        select(SavedScreen).where(
            SavedScreen.id == str(screen_id),
            SavedScreen.user_id == user.id,
        )
    )
    if not screen:
        raise HTTPException(status_code=404, detail="Saved screen not found")
    database.delete(screen)
    database.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
