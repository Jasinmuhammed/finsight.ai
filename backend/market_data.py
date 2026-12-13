import csv
import asyncio
import gzip
import json
import logging
import math
import os
import re
import struct
import threading
import time
from collections.abc import AsyncIterator, Callable
from functools import lru_cache, wraps
from io import BytesIO
from typing import Any, TypeVar
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import yfinance
from curl_cffi.requests.exceptions import RequestException as CurlRequestException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from yfinance.exceptions import YFException

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,31}$")
MARKET_TIMEZONE = ZoneInfo("Asia/Kolkata")
CACHE_TTL_SECONDS = 300
MAX_CSV_ROWS = 100_000
MAX_INSTRUMENT_FILES = 1_000
MAX_CACHED_CANDLES = 5_000
MAX_PROVIDER_RESPONSE_BYTES = 2_000_000
MAX_INSTRUMENT_MASTER_BYTES = 25_000_000
MAX_INSTRUMENT_MASTER_UNCOMPRESSED_BYTES = 100_000_000
MAX_FINNHUB_UNIVERSE_SIZE = 50
FINNHUB_API_BASE = "https://finnhub.io/api/v1"
UPSTOX_API_BASE = "https://api.upstox.com/v3"
UPSTOX_INSTRUMENTS_BASE = "https://assets.upstox.com/market-quote/instruments/exchange"
PROVIDER_RETRY_ATTEMPTS = 3
PROVIDER_RETRY_DELAY_SECONDS = 0.1
INSTRUMENT_CACHE_TTL_SECONDS = 86_400
MAX_RECENT_HISTORY_AGE = timedelta(days=4)
LIVE_QUOTE_MAX_AGE = timedelta(minutes=2)
DELAYED_QUOTE_MAX_AGE = timedelta(minutes=15)
MAX_HISTORY_RANGE_DAYS = 365 * 20
YAHOO_NSE_TICKERS = {
    "RELIANCE": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "INFY": "INFY.NS",
}
logger = logging.getLogger(__name__)


class ProviderUnavailable(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = 503,
        retry_after: int | None = None,
        upstream_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.upstream_status = upstream_status


class ProviderHealth:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._health = "UNKNOWN"
        self._last_success_at: datetime | None = None
        self._last_error: str | None = None

    def record_success(self) -> None:
        with self._lock:
            self._health = "HEALTHY"
            self._last_success_at = datetime.now(timezone.utc)
            self._last_error = None

    def record_failure(self, error: ProviderUnavailable) -> None:
        with self._lock:
            self._health = "DEGRADED" if self._last_success_at else "UNAVAILABLE"
            self._last_error = str(error)

    def status_fields(self) -> dict[str, str | None]:
        with self._lock:
            return {
                "health": self._health,
                "last_success_at": (
                    self._last_success_at.isoformat()
                    if self._last_success_at
                    else None
                ),
                "last_error": self._last_error,
            }


class HealthTrackedProvider:
    def __init__(self) -> None:
        self._health = ProviderHealth()

    def _health_status(self) -> dict[str, str | None]:
        return self._health.status_fields()


R = TypeVar("R")


def _track_health(
    function: Callable[..., R],
) -> Callable[..., R]:
    @wraps(function)
    def wrapped(self: HealthTrackedProvider, *args: Any, **kwargs: Any) -> R:
        try:
            result = function(self, *args, **kwargs)
        except ProviderUnavailable as error:
            self._health.record_failure(error)
            raise
        else:
            self._health.record_success()
            return result

    return wrapped


def _http_error(
    provider: str,
    error: HTTPError,
) -> ProviderUnavailable:
    retry_after_header = error.headers.get("Retry-After") if error.headers else None
    try:
        retry_after = int(retry_after_header) if retry_after_header else None
    except ValueError:
        retry_after = None

    if error.code == 429:
        return ProviderUnavailable(
            f"{provider} rate limit reached; retry after the provider limit resets.",
            status_code=429,
            retry_after=retry_after,
            upstream_status=error.code,
        )
    if error.code in {401, 403}:
        return ProviderUnavailable(
            f"{provider} rejected the configured credentials or endpoint access.",
            status_code=502,
            upstream_status=error.code,
        )
    if error.code in {400, 404}:
        return ProviderUnavailable(
            f"{provider} does not have data for the requested instrument or range.",
            status_code=404,
            upstream_status=error.code,
        )
    if 500 <= error.code < 600:
        return ProviderUnavailable(
            f"{provider} service failed (HTTP {error.code}).",
            status_code=503,
            upstream_status=error.code,
        )
    return ProviderUnavailable(
        f"{provider} request failed (HTTP {error.code}).",
        status_code=502,
        upstream_status=error.code,
    )


def _request_bytes(
    request: Request,
    *,
    provider: str,
    max_bytes: int = MAX_PROVIDER_RESPONSE_BYTES,
) -> bytes:
    for attempt in range(PROVIDER_RETRY_ATTEMPTS):
        try:
            with urlopen(request, timeout=10) as response:
                payload = response.read(max_bytes + 1)
            if len(payload) > max_bytes:
                raise ProviderUnavailable(
                    f"{provider} response exceeded the size limit.",
                    status_code=502,
                )
            return payload
        except HTTPError as error:
            mapped_error = _http_error(provider, error)
            if mapped_error.status_code == 503 and attempt + 1 < PROVIDER_RETRY_ATTEMPTS:
                time.sleep(PROVIDER_RETRY_DELAY_SECONDS * (2**attempt))
                continue
            raise mapped_error from error
        except (URLError, TimeoutError) as error:
            if attempt + 1 < PROVIDER_RETRY_ATTEMPTS:
                time.sleep(PROVIDER_RETRY_DELAY_SECONDS * (2**attempt))
                continue
            raise ProviderUnavailable(
                f"{provider} service could not be reached.",
                status_code=503,
            ) from error
    raise ProviderUnavailable(f"{provider} service could not be reached.")


def _request_json(
    request: Request,
    *,
    provider: str,
    max_bytes: int = MAX_PROVIDER_RESPONSE_BYTES,
) -> dict:
    payload = _request_bytes(request, provider=provider, max_bytes=max_bytes)
    try:
        result = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ProviderUnavailable(
            f"{provider} returned invalid JSON.", status_code=502
        ) from error
    if not isinstance(result, dict):
        raise ProviderUnavailable(
            f"{provider} returned an unexpected response.", status_code=502
        )
    return result


def quote_data_status(timestamp: datetime) -> Literal["LIVE", "DELAYED", "HISTORICAL"]:
    age = datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)
    if age <= LIVE_QUOTE_MAX_AGE:
        return "LIVE"
    if age <= DELAYED_QUOTE_MAX_AGE:
        return "DELAYED"
    return "HISTORICAL"


def _protobuf_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while offset < len(data) and shift < 70:
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ProviderUnavailable("Upstox returned malformed streaming data.", status_code=502)


def _protobuf_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    fields: list[tuple[int, int, int | bytes]] = []
    offset = 0
    while offset < len(data):
        key, offset = _protobuf_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if number == 0:
            raise ProviderUnavailable("Upstox returned malformed streaming data.", status_code=502)
        if wire_type == 0:
            value, offset = _protobuf_varint(data, offset)
        elif wire_type == 1:
            if offset + 8 > len(data):
                raise ProviderUnavailable("Upstox returned malformed streaming data.", status_code=502)
            value = data[offset : offset + 8]
            offset += 8
        elif wire_type == 2:
            length, offset = _protobuf_varint(data, offset)
            if length > MAX_PROVIDER_RESPONSE_BYTES or offset + length > len(data):
                raise ProviderUnavailable("Upstox returned malformed streaming data.", status_code=502)
            value = data[offset : offset + length]
            offset += length
        elif wire_type == 5:
            if offset + 4 > len(data):
                raise ProviderUnavailable("Upstox returned malformed streaming data.", status_code=502)
            value = data[offset : offset + 4]
            offset += 4
        else:
            raise ProviderUnavailable("Upstox returned unsupported streaming data.", status_code=502)
        fields.append((number, wire_type, value))
    return fields


def _decode_ltpc(data: bytes) -> tuple[float, int, float] | None:
    last_price: float | None = None
    timestamp = 0
    previous_close = 0.0
    for number, wire_type, value in _protobuf_fields(data):
        if number in {1, 4} and wire_type == 1 and isinstance(value, bytes):
            number_value = struct.unpack("<d", value)[0]
            if number == 1:
                last_price = number_value
            else:
                previous_close = number_value
        elif number == 2 and wire_type == 0 and isinstance(value, int):
            timestamp = value
    if last_price is None:
        return None
    return last_price, timestamp, previous_close


def _decode_upstox_feed(data: bytes) -> list[tuple[str, float, int, float]]:
    updates: list[tuple[str, float, int, float]] = []
    for number, wire_type, value in _protobuf_fields(data):
        if number != 2 or wire_type != 2 or not isinstance(value, bytes):
            continue
        instrument_key: str | None = None
        feed_data: bytes | None = None
        for entry_number, entry_wire, entry_value in _protobuf_fields(value):
            if entry_wire != 2 or not isinstance(entry_value, bytes):
                continue
            if entry_number == 1:
                try:
                    instrument_key = entry_value.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise ProviderUnavailable(
                        "Upstox returned malformed streaming data.", status_code=502
                    ) from error
            elif entry_number == 2:
                feed_data = entry_value
        if not instrument_key or feed_data is None:
            continue

        ltpc_data: bytes | None = None
        for feed_number, feed_wire, feed_value in _protobuf_fields(feed_data):
            if feed_wire != 2 or not isinstance(feed_value, bytes):
                continue
            if feed_number == 1:
                ltpc_data = feed_value
                break
            if feed_number == 2:
                for full_number, full_wire, full_value in _protobuf_fields(feed_value):
                    if full_wire == 2 and isinstance(full_value, bytes) and full_number in {1, 2}:
                        for item_number, item_wire, item_value in _protobuf_fields(full_value):
                            if item_number == 1 and item_wire == 2 and isinstance(item_value, bytes):
                                ltpc_data = item_value
                                break
                    if ltpc_data is not None:
                        break
        if ltpc_data is None:
            continue
        quote = _decode_ltpc(ltpc_data)
        if quote is not None:
            last_price, timestamp, previous_close = quote
            updates.append((instrument_key, last_price, timestamp, previous_close))
    return updates


class InstrumentMetadata(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    name: str
    currency: Literal["INR"] = "INR"

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not SYMBOL_PATTERN.fullmatch(normalized):
            raise ValueError("Invalid instrument symbol")
        return normalized


class MarketQuote(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    exchange: Literal["NSE", "BSE"]
    currency: Literal["INR"] = "INR"
    last_price: float = Field(gt=0, allow_inf_nan=False)
    change: float = Field(allow_inf_nan=False)
    change_percent: float = Field(allow_inf_nan=False)
    volume: int | None = Field(default=None, ge=0)
    timestamp: datetime
    provider: str
    source: str
    data_status: Literal["LIVE", "DELAYED", "HISTORICAL", "DEMO"]

    @field_validator("timestamp")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Quote timestamp must include a timezone")
        return value.astimezone(timezone.utc)


class OHLCVCandle(BaseModel):
    model_config = ConfigDict(frozen=True)

    timestamp: datetime
    open: float = Field(gt=0, allow_inf_nan=False)
    high: float = Field(gt=0, allow_inf_nan=False)
    low: float = Field(gt=0, allow_inf_nan=False)
    close: float = Field(gt=0, allow_inf_nan=False)
    volume: int = Field(ge=0)

    @field_validator("timestamp")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Candle timestamp must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_ohlc(self) -> "OHLCVCandle":
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("Candle high must be at least open, close, and low")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("Candle low must be at most open, close, and high")
        return self


class HistoricalCandles(BaseModel):
    symbol: str
    exchange: Literal["NSE", "BSE"]
    timeframe: Literal["1d"]
    candles: list[OHLCVCandle]
    data_status: Literal["HISTORICAL"]
    freshness_status: Literal["RECENT_HISTORY", "STALE_HISTORY", "UNKNOWN"]
    source: str
    data_as_of: datetime | None
    provenance_note: str


class MarketDataProvider(Protocol):
    name: str
    source_label: str
    provenance_note: str

    def status(self) -> dict[str, object]: ...

    def search_instruments(self, query: str, limit: int) -> list[InstrumentMetadata]: ...

    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None,
        end: date | None,
    ) -> list[OHLCVCandle]: ...

    def market_quote(self, symbol: str, exchange: str) -> MarketQuote: ...


def historical_freshness(data_as_of: datetime | None) -> str:
    if data_as_of is None:
        return "UNKNOWN"
    timestamp = (
        data_as_of.replace(tzinfo=timezone.utc)
        if data_as_of.tzinfo is None
        else data_as_of.astimezone(timezone.utc)
    )
    age = (
        datetime.now(MARKET_TIMEZONE).date()
        - timestamp.astimezone(MARKET_TIMEZONE).date()
    )
    if age.days < 0:
        return "UNKNOWN"
    return (
        "RECENT_HISTORY"
        if age <= MAX_RECENT_HISTORY_AGE
        else "STALE_HISTORY"
    )


class UnconfiguredProvider:
    name = "unconfigured"
    source_label = "No market-data provider configured"
    provenance_note = "No historical market data is configured."

    def __init__(self, message: str | None = None) -> None:
        self._health = ProviderHealth()
        self.message = message or "No historical market-data provider is configured."

    def status(self) -> dict[str, object]:
        return {
            "provider": os.getenv("MARKET_DATA_PROVIDER", "unconfigured"),
            "status": "UNAVAILABLE",
            "configured": False,
            "message": self.message,
            "capabilities": {
                "search": False,
                "historical_ohlcv": False,
                "quotes": False,
                "streaming": False,
            },
            **self._health.status_fields(),
        }

    @_track_health
    def search_instruments(self, query: str, limit: int) -> list[InstrumentMetadata]:
        raise ProviderUnavailable(self.message)

    @_track_health
    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None,
        end: date | None,
    ) -> list[OHLCVCandle]:
        raise ProviderUnavailable(self.message)

    @_track_health
    def market_quote(self, symbol: str, exchange: str) -> MarketQuote:
        raise ProviderUnavailable(self.message)


class UserCSVProvider(HealthTrackedProvider):
    name = "user_csv"
    source_label = "User-supplied CSV"
    provenance_note = (
        "User-supplied CSV; source provenance is not independently verified."
    )

    def __init__(self, directory: str) -> None:
        super().__init__()
        self.directory = Path(directory).expanduser().resolve()
        self._cache: dict[tuple, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def status(self) -> dict[str, object]:
        configured = self.directory.is_dir()
        return {
            "provider": self.name,
            "status": "HISTORICAL" if configured else "UNAVAILABLE",
            "configured": configured,
            "capabilities": {
                "search": True,
                "historical_ohlcv": True,
                "quotes": False,
                "streaming": False,
            },
            "message": (
                "User-supplied daily CSV files; source provenance is not independently verified."
                if configured
                else "CSV directory is not configured or does not exist."
            ),
            **self._health_status(),
        }

    def _get_cache(self, key: tuple, source_revision: float):
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry and now - entry[0] < CACHE_TTL_SECONDS and entry[1][0] == source_revision:
                return entry[1][1]
        return None

    def _set_cache(self, key: tuple, source_revision: float, value: object) -> None:
        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (
                time.monotonic(),
                (source_revision, value),
            )

    def _files(self) -> list[Path]:
        if not self.directory.is_dir():
            raise ProviderUnavailable(
                "CSV provider is selected, but MARKET_DATA_CSV_DIR is not an available directory."
            )
        files = []
        for path in self.directory.glob("*.csv"):
            if path.is_file() and path.resolve().parent == self.directory:
                files.append(path)
                if len(files) > MAX_INSTRUMENT_FILES:
                    raise ProviderUnavailable(
                        f"CSV provider supports at most {MAX_INSTRUMENT_FILES} instrument files."
                    )
        return sorted(files)

    @_track_health
    def search_instruments(self, query: str, limit: int = 50) -> list[InstrumentMetadata]:
        normalized = query.strip().upper()
        files = self._files()
        revision = max(
            [self.directory.stat().st_mtime, *(path.stat().st_mtime for path in files)]
        )
        key = ("search", normalized, limit)
        cached = self._get_cache(key, revision)
        if cached is not None:
            return cached

        found = []
        for path in files:
            match = re.fullmatch(r"(NSE|BSE)_([A-Z0-9][A-Z0-9._-]{0,31})", path.stem.upper())
            if not match:
                continue
            exchange, symbol = match.groups()
            instrument = InstrumentMetadata(
                symbol=symbol,
                exchange=exchange,
                name=symbol,
            )
            if not normalized or normalized in symbol:
                found.append(instrument)
        found.sort(key=lambda item: (item.exchange, item.symbol))
        result = found[:limit]
        self._set_cache(key, revision, result)
        return result

    def _csv_path(self, symbol: str, exchange: str) -> Path:
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        if not SYMBOL_PATTERN.fullmatch(normalized_symbol) or normalized_exchange not in {"NSE", "BSE"}:
            raise ValueError("Invalid exchange or instrument symbol")
        if not self.directory.is_dir():
            raise ProviderUnavailable(
                "CSV provider is selected, but MARKET_DATA_CSV_DIR is not an available directory."
            )
        path = self.directory / f"{normalized_exchange}_{normalized_symbol}.csv"
        resolved = path.resolve()
        if resolved.parent != self.directory or not resolved.is_file():
            raise ProviderUnavailable(
                f"No user-supplied daily candle file is available for {normalized_exchange}:{normalized_symbol}."
            )
        return resolved

    @_track_health
    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None = None,
        end: date | None = None,
    ) -> list[OHLCVCandle]:
        path = self._csv_path(symbol, exchange)
        if start and end and start > end:
            raise ValueError("start date must be on or before end date")
        revision = path.stat().st_mtime
        key = ("candles", path.name, start, end)
        cached = self._get_cache(key, revision)
        if cached is not None:
            return cached

        candles: list[OHLCVCandle] = []
        seen_timestamps: set[datetime] = set()
        seen_market_dates: set[date] = set()
        previous_timestamp: datetime | None = None
        with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            normalized_columns = [
                column.strip().lower() for column in (reader.fieldnames or [])
            ]
            columns = set(normalized_columns)
            required = {"date", "open", "high", "low", "close", "volume"}
            if len(columns) != len(normalized_columns):
                raise ValueError("CSV contains duplicate column names.")
            if not required.issubset(columns):
                raise ValueError(
                    "CSV requires Date, Open, High, Low, Close, and Volume columns."
                )
            for row_number, row in enumerate(reader, start=2):
                if row_number > MAX_CSV_ROWS + 1:
                    raise ValueError(f"CSV exceeds the {MAX_CSV_ROWS} row limit.")
                if not isinstance(row, dict) or None in row:
                    raise ValueError(f"Invalid candle data on CSV row {row_number}.")
                normalized = {
                    str(key).strip().lower(): value for key, value in row.items() if key
                }
                try:
                    timestamp_text = normalized["date"].strip().replace("Z", "+00:00")
                    timestamp = datetime.fromisoformat(timestamp_text)
                    if timestamp.tzinfo is None:
                        timestamp = (
                            datetime.combine(
                                timestamp.date(), day_time(15, 30), tzinfo=MARKET_TIMEZONE
                            )
                            if len(timestamp_text) == 10
                            else timestamp.replace(tzinfo=MARKET_TIMEZONE)
                        )
                    candle = OHLCVCandle(
                        timestamp=timestamp,
                        open=float(normalized["open"]),
                        high=float(normalized["high"]),
                        low=float(normalized["low"]),
                        close=float(normalized["close"]),
                        volume=int(normalized["volume"]),
                    )
                except (AttributeError, ValueError, TypeError, KeyError) as error:
                    raise ValueError(f"Invalid candle data on CSV row {row_number}.") from error
                if candle.timestamp in seen_timestamps:
                    raise ValueError("CSV contains duplicate candle timestamps.")
                if previous_timestamp is not None and candle.timestamp < previous_timestamp:
                    raise ValueError("CSV candles must be in chronological order.")
                market_date = candle.timestamp.astimezone(MARKET_TIMEZONE).date()
                if market_date in seen_market_dates:
                    raise ValueError(
                        "Daily CSV may contain only one candle per Asia/Kolkata market date."
                    )
                seen_timestamps.add(candle.timestamp)
                seen_market_dates.add(market_date)
                previous_timestamp = candle.timestamp
                if start and market_date < start:
                    continue
                if end and market_date > end:
                    continue
                candles.append(candle)

        if len(candles) <= MAX_CACHED_CANDLES:
            self._set_cache(key, revision, candles)
        return candles

    @_track_health
    def market_quote(self, symbol: str, exchange: str) -> MarketQuote:
        raise ProviderUnavailable(
            "The selected CSV provider supplies historical candles, not quotes.",
            status_code=501,
        )


class FinnhubHistoricalProvider(HealthTrackedProvider):
    name = "finnhub"
    source_label = "Finnhub daily historical candles"
    provenance_note = (
        "Daily historical candles from Finnhub; not live quotes. "
        "Provider timestamps are retained in UTC."
    )

    def __init__(self, api_key: str, configured_symbols: str = "") -> None:
        super().__init__()
        self._api_key = api_key
        self._cache: dict[tuple, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._symbols = self._parse_symbols(configured_symbols)
        self._provider_symbols: dict[tuple[str, str], str] = {}
        self._ambiguous_provider_symbols: set[tuple[str, str]] = set()

    @staticmethod
    def _parse_symbols(value: str) -> list[InstrumentMetadata]:
        symbols: dict[tuple[str, str], InstrumentMetadata] = {}
        for entry in value.split(","):
            configured = entry.strip().upper()
            if not configured:
                continue
            match = re.fullmatch(r"(NSE|BSE):([A-Z0-9][A-Z0-9._-]{0,31})", configured)
            if not match:
                raise ValueError(
                    "FINNHUB_SYMBOLS entries must use EXCHANGE:SYMBOL format, such as NSE:RELIANCE."
                )
            exchange, symbol = match.groups()
            metadata = InstrumentMetadata(
                symbol=symbol, exchange=exchange, name=symbol
            )
            symbols[(exchange, metadata.symbol)] = metadata
            if len(symbols) > MAX_FINNHUB_UNIVERSE_SIZE:
                raise ValueError(
                    f"FINNHUB_SYMBOLS may contain at most {MAX_FINNHUB_UNIVERSE_SIZE} tickers "
                    "to limit historical API calls per screen."
                )
        return sorted(symbols.values(), key=lambda item: (item.exchange, item.symbol))

    def status(self) -> dict[str, object]:
        return {
            "provider": self.name,
            "status": "HISTORICAL" if self._api_key else "UNAVAILABLE",
            "configured": bool(self._api_key),
            "universe_configured": bool(self._symbols),
            "capabilities": {
                "search": True,
                "historical_ohlcv": True,
                "quotes": True,
                "streaming": False,
            },
            "message": (
                "Finnhub historical candles and quote snapshots; quote access depends on account entitlement. "
                "No streaming feed is configured."
                if self._api_key
                else "Configure FINNHUB_API_KEY to enable Finnhub market data."
            ),
            **self._health_status(),
        }

    def _require_api_key(self) -> None:
        if not self._api_key:
            raise ProviderUnavailable(
                "MARKET_DATA_PROVIDER=finnhub requires FINNHUB_API_KEY."
            )

    def _request_json(self, endpoint: str, params: dict[str, str]) -> dict:
        self._require_api_key()
        query = urlencode({**params, "token": self._api_key})
        request = Request(
            f"{FINNHUB_API_BASE}/{endpoint}?{query}",
            headers={"Accept": "application/json", "User-Agent": "FinSightAI/0.1"},
        )
        try:
            return _request_json(request, provider="Finnhub")
        except ProviderUnavailable as error:
            if error.upstream_status is not None:
                logger.warning(
                    "Finnhub request failed with upstream HTTP status %d.",
                    error.upstream_status,
                )
            raise

    @_track_health
    def search_instruments(self, query: str, limit: int = 50) -> list[InstrumentMetadata]:
        normalized = query.strip()
        if not normalized:
            self._require_api_key()
            return self._symbols[:limit]
        key = ("search", normalized.upper(), limit)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached and now - cached[0] < CACHE_TTL_SECONDS:
                return cached[1]

        payload = self._request_json("search", {"q": normalized})
        results = payload.get("result")
        if not isinstance(results, list):
            raise ProviderUnavailable("Finnhub returned an unexpected symbol-search response.")
        found: dict[tuple[str, str], InstrumentMetadata] = {}
        configured_by_symbol: dict[str, set[tuple[str, str]]] = {}
        for instrument in self._symbols:
            configured_by_symbol.setdefault(instrument.symbol, set()).add(
                (instrument.exchange, instrument.symbol)
            )

        for item in results:
            if not isinstance(item, dict):
                continue
            provider_symbol = item.get("symbol")
            if not isinstance(provider_symbol, str):
                continue
            normalized_provider_symbol = provider_symbol.strip().upper()
            match = re.fullmatch(
                r"(NSE|BSE):([A-Z0-9][A-Z0-9._-]{0,31})",
                normalized_provider_symbol,
            )
            if match:
                exchange, symbol = match.groups()
            else:
                configured_matches = configured_by_symbol.get(
                    normalized_provider_symbol, set()
                )
                if len(configured_matches) != 1:
                    continue
                exchange, symbol = next(iter(configured_matches))
            name = item.get("description")
            instrument = InstrumentMetadata(
                symbol=symbol,
                exchange=exchange,
                name=name.strip()[:255] if isinstance(name, str) and name.strip() else symbol,
            )
            identity = (exchange, symbol)
            provider_symbol = provider_symbol.strip()
            with self._lock:
                if identity not in self._ambiguous_provider_symbols:
                    existing_provider_symbol = self._provider_symbols.get(identity)
                    if existing_provider_symbol is None or existing_provider_symbol == provider_symbol:
                        self._provider_symbols[identity] = provider_symbol
                    else:
                        self._provider_symbols.pop(identity, None)
                        self._ambiguous_provider_symbols.add(identity)
            found[identity] = instrument
        query_symbol = normalized.upper()
        for instrument in self._symbols:
            if query_symbol in instrument.symbol:
                found.setdefault((instrument.exchange, instrument.symbol), instrument)
        instruments = sorted(
            found.values(), key=lambda item: (item.exchange, item.symbol)
        )[:limit]
        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), instruments)
        return instruments

    @_track_health
    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None = None,
        end: date | None = None,
    ) -> list[OHLCVCandle]:
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        if (
            not SYMBOL_PATTERN.fullmatch(normalized_symbol)
            or normalized_exchange not in {"NSE", "BSE"}
        ):
            raise ValueError("Invalid exchange or instrument symbol")
        if start and end and start > end:
            raise ValueError("start date must be on or before end date")
        latest_completed_date = (
            datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
        )
        end_date = min(end or latest_completed_date, latest_completed_date)
        start_date = start or (end_date - timedelta(days=365 * 5))
        if end_date < start_date:
            return []
        if (end_date - start_date).days > MAX_HISTORY_RANGE_DAYS:
            raise ValueError("Finnhub history is limited to a 20-year date range.")
        instrument_key = (normalized_exchange, normalized_symbol)
        with self._lock:
            if instrument_key in self._ambiguous_provider_symbols:
                raise ProviderUnavailable(
                    "Finnhub search returned conflicting symbols for this instrument."
                )
            provider_symbol = self._provider_symbols.get(instrument_key)
        provider_symbol = provider_symbol or f"{normalized_exchange}:{normalized_symbol}"
        key = (
            "candles",
            provider_symbol,
            normalized_exchange,
            normalized_symbol,
            start_date,
            end_date,
        )
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached and now - cached[0] < CACHE_TTL_SECONDS:
                return cached[1]

        start_timestamp = int(
            datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc).timestamp()
        )
        end_timestamp = int(
            datetime.combine(end_date, datetime.max.time(), tzinfo=timezone.utc).timestamp()
        )
        payload = self._request_json(
            "stock/candle",
            {
                "symbol": provider_symbol,
                "resolution": "D",
                "from": str(start_timestamp),
                "to": str(end_timestamp),
            },
        )
        state = payload.get("s")
        if state == "no_data":
            candles: list[OHLCVCandle] = []
        elif state != "ok":
            raise ProviderUnavailable(
                "Finnhub could not provide daily candles for this symbol and date range."
            )
        else:
            columns = [payload.get(field) for field in ("t", "o", "h", "l", "c", "v")]
            if any(not isinstance(column, list) for column in columns):
                raise ProviderUnavailable("Finnhub returned malformed candle columns.")
            if len({len(column) for column in columns}) != 1:
                raise ProviderUnavailable("Finnhub returned mismatched candle columns.")
            if len(columns[0]) > MAX_CACHED_CANDLES:
                raise ProviderUnavailable(
                    f"Finnhub response exceeds the {MAX_CACHED_CANDLES} candle limit."
                )
            candles = []
            try:
                for timestamp, open_price, high, low, close, volume in zip(*columns):
                    parsed_volume = float(volume)
                    if not parsed_volume.is_integer() or parsed_volume < 0:
                        raise ValueError("Daily candle volume must be an integer.")
                    candles.append(
                        OHLCVCandle(
                            timestamp=datetime.fromtimestamp(timestamp, timezone.utc),
                            open=open_price,
                            high=high,
                            low=low,
                            close=close,
                            volume=int(parsed_volume),
                        )
                    )
            except (OverflowError, OSError, TypeError, ValueError) as error:
                raise ProviderUnavailable(
                    "Finnhub returned invalid daily OHLCV values."
                ) from error
            market_dates = [
                candle.timestamp.astimezone(MARKET_TIMEZONE).date()
                for candle in candles
            ]
            if (
                len({candle.timestamp for candle in candles}) != len(candles)
                or len(set(market_dates)) != len(market_dates)
            ):
                raise ProviderUnavailable(
                    "Finnhub returned duplicate daily candle timestamps."
                )
            if any(
                current.timestamp <= previous.timestamp
                for previous, current in zip(candles, candles[1:])
            ):
                raise ProviderUnavailable(
                    "Finnhub returned candles outside chronological order."
                )
            candles = [
                candle
                for candle in candles
                if start_date
                <= candle.timestamp.astimezone(MARKET_TIMEZONE).date()
                <= end_date
            ]

        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), candles)
        return candles


    @_track_health
    def market_quote(self, symbol: str, exchange: str) -> MarketQuote:
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        if (
            not SYMBOL_PATTERN.fullmatch(normalized_symbol)
            or normalized_exchange not in {"NSE", "BSE"}
        ):
            raise ValueError("Invalid exchange or instrument symbol")
        key = (normalized_exchange, normalized_symbol)
        with self._lock:
            if key in self._ambiguous_provider_symbols:
                raise ProviderUnavailable(
                    "Finnhub search returned conflicting symbols for this instrument.",
                    status_code=404,
                )
            provider_symbol = self._provider_symbols.get(key)
        payload = self._request_json(
            "quote",
            {"symbol": provider_symbol or f"{normalized_exchange}:{normalized_symbol}"},
        )
        try:
            last_price = float(payload["c"])
            change = float(payload["d"])
            change_percent = float(payload["dp"])
            timestamp = datetime.fromtimestamp(int(payload["t"]), timezone.utc)
        except (KeyError, OverflowError, OSError, TypeError, ValueError) as error:
            raise ProviderUnavailable(
                "Finnhub returned an invalid quote.", status_code=502
            ) from error
        if (
            not all(
                math.isfinite(value)
                for value in (last_price, change, change_percent)
            )
            or last_price <= 0
            or timestamp.timestamp() <= 0
        ):
            raise ProviderUnavailable(
                "Finnhub returned an invalid quote.", status_code=502
            )
        return MarketQuote(
            symbol=normalized_symbol,
            exchange=normalized_exchange,
            last_price=last_price,
            change=change,
            change_percent=change_percent,
            timestamp=timestamp,
            provider=self.name,
            source="Finnhub quote endpoint",
            data_status=quote_data_status(timestamp),
        )


class UpstoxProvider(HealthTrackedProvider):
    name = "upstox"
    source_label = "Upstox V3 daily historical candles"
    provenance_note = (
        "Daily historical candles from Upstox V3. Quotes and streaming data are "
        "available only with an authorized Upstox access token."
    )

    def __init__(self, access_token: str) -> None:
        super().__init__()
        self._access_token = access_token.strip()
        self._cache: dict[
            tuple, tuple[float, list[OHLCVCandle] | MarketQuote]
        ] = {}
        self._instrument_cache: tuple[float, dict[tuple[str, str], tuple[str, str]]] | None = None
        self._lock = threading.Lock()
        self._stream_slots = asyncio.Semaphore(2)

    def status(self) -> dict[str, object]:
        configured = bool(self._access_token)
        return {
            "provider": self.name,
            "status": "HISTORICAL" if configured else "UNAVAILABLE",
            "configured": configured,
            "capabilities": {
                "search": True,
                "historical_ohlcv": True,
                "quotes": configured,
                "streaming": configured,
            },
            "message": (
                "Upstox V3 historical candles, quote snapshots, and authorized market streaming."
                if configured
                else "Instrument search uses Upstox's public instrument master; set UPSTOX_ACCESS_TOKEN for historical candles, quotes, and streaming."
            ),
            **self._health_status(),
        }

    def _require_access_token(self) -> None:
        if not self._access_token:
            raise ProviderUnavailable(
                "MARKET_DATA_PROVIDER=upstox requires UPSTOX_ACCESS_TOKEN."
            )

    def _authorized_json(self, endpoint: str, params: dict[str, str] | None = None) -> dict:
        self._require_access_token()
        suffix = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{UPSTOX_API_BASE}/{endpoint}{suffix}",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self._access_token}",
                "User-Agent": "FinSightAI/0.1",
            },
        )
        return _request_json(request, provider="Upstox")

    def _instrument_master(self) -> dict[tuple[str, str], tuple[str, str]]:
        now = time.monotonic()
        with self._lock:
            cached = self._instrument_cache
            if cached and now - cached[0] < INSTRUMENT_CACHE_TTL_SECONDS:
                return cached[1]

        instruments: dict[tuple[str, str], tuple[str, str]] = {}
        for exchange in ("NSE", "BSE"):
            request = Request(
                f"{UPSTOX_INSTRUMENTS_BASE}/{exchange}.json.gz",
                headers={"Accept": "application/gzip", "User-Agent": "FinSightAI/0.1"},
            )
            compressed = _request_bytes(
                request,
                provider="Upstox instrument master",
                max_bytes=MAX_INSTRUMENT_MASTER_BYTES,
            )
            try:
                with gzip.GzipFile(fileobj=BytesIO(compressed)) as source:
                    payload = source.read(MAX_INSTRUMENT_MASTER_UNCOMPRESSED_BYTES + 1)
                if len(payload) > MAX_INSTRUMENT_MASTER_UNCOMPRESSED_BYTES:
                    raise ProviderUnavailable(
                        "Upstox instrument master exceeded the size limit.",
                        status_code=502,
                    )
                rows = json.loads(payload)
            except (OSError, EOFError, json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ProviderUnavailable(
                    "Upstox returned an invalid instrument master.", status_code=502
                ) from error
            if not isinstance(rows, list):
                raise ProviderUnavailable(
                    "Upstox returned an unexpected instrument master.", status_code=502
                )
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get("segment") != f"{exchange}_EQ" or row.get("instrument_type") != "EQ":
                    continue
                symbol = row.get("trading_symbol")
                name = row.get("name")
                instrument_key = row.get("instrument_key")
                if (
                    not isinstance(symbol, str)
                    or not SYMBOL_PATTERN.fullmatch(symbol.upper())
                    or not isinstance(instrument_key, str)
                    or not instrument_key.startswith(f"{exchange}_EQ|")
                ):
                    continue
                instruments[(exchange, symbol.upper())] = (
                    instrument_key,
                    name.strip()[:255] if isinstance(name, str) and name.strip() else symbol.upper(),
                )

        with self._lock:
            self._instrument_cache = (time.monotonic(), instruments)
        return instruments

    @_track_health
    def search_instruments(self, query: str, limit: int = 50) -> list[InstrumentMetadata]:
        normalized = query.strip().upper()
        instruments = self._instrument_master()
        matches = [
            InstrumentMetadata(exchange=exchange, symbol=symbol, name=name)
            for (exchange, symbol), (_, name) in instruments.items()
            if not normalized or normalized in symbol or normalized in name.upper()
        ]
        return sorted(matches, key=lambda item: (item.exchange, item.symbol))[:limit]

    def _instrument_key(self, symbol: str, exchange: str) -> tuple[str, str]:
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        if (
            not SYMBOL_PATTERN.fullmatch(normalized_symbol)
            or normalized_exchange not in {"NSE", "BSE"}
        ):
            raise ValueError("Invalid exchange or instrument symbol")
        instrument = self._instrument_master().get((normalized_exchange, normalized_symbol))
        if instrument is None:
            raise ProviderUnavailable(
                f"Upstox instrument master has no {normalized_exchange}:{normalized_symbol} equity.",
                status_code=404,
            )
        return instrument

    @_track_health
    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None = None,
        end: date | None = None,
    ) -> list[OHLCVCandle]:
        self._require_access_token()
        instrument_key, _ = self._instrument_key(symbol, exchange)
        if start and end and start > end:
            raise ValueError("start date must be on or before end date")
        latest_completed_date = datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
        end_date = min(end or latest_completed_date, latest_completed_date)
        start_date = start or (end_date - timedelta(days=365 * 5))
        if end_date < start_date:
            return []
        if (end_date - start_date).days > MAX_HISTORY_RANGE_DAYS:
            raise ValueError("Upstox history is limited to a 20-year date range.")

        cache_key = ("candles", instrument_key, start_date, end_date)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if (
                cached
                and now - cached[0] < CACHE_TTL_SECONDS
                and isinstance(cached[1], list)
            ):
                return cached[1]

        candles: list[OHLCVCandle] = []
        chunk_start = start_date
        while chunk_start <= end_date:
            decade_end_year = chunk_start.year + 10
            try:
                decade_end = chunk_start.replace(year=decade_end_year)
            except ValueError:
                decade_end = chunk_start.replace(
                    year=decade_end_year, month=2, day=28
                )
            chunk_end = min(decade_end - timedelta(days=1), end_date)
            encoded_key = quote(instrument_key, safe="")
            payload = self._authorized_json(
                f"historical-candle/{encoded_key}/days/1/{chunk_end.isoformat()}/{chunk_start.isoformat()}"
            )
            if payload.get("status") != "success":
                raise ProviderUnavailable(
                    "Upstox could not provide daily candles for this symbol and date range.",
                    status_code=502,
                )
            data = payload.get("data")
            rows = data.get("candles") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ProviderUnavailable(
                    "Upstox returned malformed daily candle data.", status_code=502
                )
            try:
                for row in rows:
                    if not isinstance(row, list) or len(row) < 6:
                        raise ValueError("Invalid candle record")
                    volume_value = float(row[5])
                    if not volume_value.is_integer() or volume_value < 0:
                        raise ValueError("Invalid volume")
                    timestamp = datetime.fromisoformat(
                        str(row[0]).replace("Z", "+00:00")
                    )
                    candle = OHLCVCandle(
                        timestamp=timestamp,
                        open=float(row[1]),
                        high=float(row[2]),
                        low=float(row[3]),
                        close=float(row[4]),
                        volume=int(volume_value),
                    )
                    market_date = candle.timestamp.astimezone(MARKET_TIMEZONE).date()
                    if chunk_start <= market_date <= chunk_end:
                        candles.append(candle)
            except (IndexError, OverflowError, TypeError, ValueError) as error:
                raise ProviderUnavailable(
                    "Upstox returned invalid daily OHLCV values.", status_code=502
                ) from error
            chunk_start = chunk_end + timedelta(days=1)

        candles.sort(key=lambda candle: candle.timestamp)
        market_dates = [
            candle.timestamp.astimezone(MARKET_TIMEZONE).date()
            for candle in candles
        ]
        if (
            len(candles) > MAX_CACHED_CANDLES
            or len({candle.timestamp for candle in candles}) != len(candles)
            or len(set(market_dates)) != len(market_dates)
        ):
            raise ProviderUnavailable(
                "Upstox returned duplicate candles or exceeded the candle limit.",
                status_code=502,
            )
        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = (time.monotonic(), candles)
        return candles

    @_track_health
    def market_quote(self, symbol: str, exchange: str) -> MarketQuote:
        self._require_access_token()
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        instrument_key, _ = self._instrument_key(normalized_symbol, normalized_exchange)
        cache_key = ("quote", instrument_key)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if (
                cached
                and now - cached[0] < 5
                and isinstance(cached[1], MarketQuote)
            ):
                return cached[1]

        payload = self._authorized_json(
            "market-quote/quotes",
            {"instrument_key": instrument_key},
        )
        data = payload.get("data")
        if payload.get("status") != "success" or not isinstance(data, dict):
            raise ProviderUnavailable("Upstox returned an invalid quote.", status_code=502)
        quote_data = next(
            (
                item
                for item in data.values()
                if isinstance(item, dict)
                and item.get("instrument_token") == instrument_key
            ),
            None,
        )
        if quote_data is None and len(data) == 1:
            quote_data = next(iter(data.values()))
        if not isinstance(quote_data, dict):
            raise ProviderUnavailable("Upstox returned no quote for the instrument.", status_code=404)
        try:
            last_price = float(quote_data["last_price"])
            previous_close = float(quote_data["prev_close_price"])
            timestamp_value = quote_data.get("last_trade_time") or quote_data.get("timestamp")
            if isinstance(timestamp_value, (int, float)) or (
                isinstance(timestamp_value, str) and timestamp_value.isdigit()
            ):
                timestamp = datetime.fromtimestamp(int(timestamp_value) / 1000, timezone.utc)
            elif isinstance(timestamp_value, str):
                timestamp = datetime.fromisoformat(timestamp_value.replace("Z", "+00:00"))
            else:
                raise ValueError("Missing quote timestamp")
            volume_value = quote_data.get("volume")
            volume = int(volume_value) if volume_value is not None else None
            if volume is not None and (volume < 0 or volume != float(volume_value)):
                raise ValueError("Invalid quote volume")
            if (
                not math.isfinite(last_price)
                or not math.isfinite(previous_close)
                or last_price <= 0
                or previous_close <= 0
                or timestamp.tzinfo is None
                or timestamp.utcoffset() is None
            ):
                raise ValueError("Invalid quote fields")
        except (KeyError, OverflowError, OSError, TypeError, ValueError) as error:
            raise ProviderUnavailable("Upstox returned an invalid quote.", status_code=502) from error
        change = last_price - previous_close
        quote = MarketQuote(
            symbol=normalized_symbol,
            exchange=normalized_exchange,
            last_price=last_price,
            change=change,
            change_percent=change / previous_close * 100,
            volume=volume,
            timestamp=timestamp,
            provider=self.name,
            source="Upstox V3 full market quote",
            data_status=quote_data_status(timestamp),
        )
        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = (time.monotonic(), quote)
        return quote

    async def stream_quotes(
        self, symbol: str, exchange: str
    ) -> AsyncIterator[MarketQuote]:
        async with self._stream_slots:
            async for quote in self._open_stream(symbol, exchange):
                yield quote

    async def _open_stream(
        self, symbol: str, exchange: str
    ) -> AsyncIterator[MarketQuote]:
        try:
            self._require_access_token()
            instrument_key, _ = await asyncio.to_thread(
                self._instrument_key, symbol, exchange
            )
            authorization = await asyncio.to_thread(
                self._authorized_json, "feed/market-data-feed/authorize"
            )
            authorized_uri = authorization.get("data", {}).get("authorized_redirect_uri")
            if not isinstance(authorized_uri, str):
                raise ProviderUnavailable(
                    "Upstox did not return a market-feed WebSocket URL.", status_code=502
                )
            from urllib.parse import urlparse

            parsed_uri = urlparse(authorized_uri)
            if parsed_uri.scheme != "wss" or not parsed_uri.hostname or not parsed_uri.hostname.endswith(".upstox.com"):
                raise ProviderUnavailable(
                    "Upstox returned an invalid market-feed WebSocket URL.", status_code=502
                )

            import websockets

            async with websockets.connect(
                authorized_uri,
                open_timeout=10,
                close_timeout=3,
                ping_interval=20,
                max_size=MAX_PROVIDER_RESPONSE_BYTES,
            ) as socket:
                subscription = {
                    "guid": f"finsight-{time.time_ns()}",
                    "method": "sub",
                    "data": {"mode": "ltpc", "instrumentKeys": [instrument_key]},
                }
                await socket.send(json.dumps(subscription).encode("utf-8"))
                async for message in socket:
                    if not isinstance(message, bytes):
                        raise ProviderUnavailable(
                            "Upstox returned non-binary market-feed data.", status_code=502
                        )
                    for key, last_price, timestamp_ms, previous_close in _decode_upstox_feed(message):
                        if key != instrument_key:
                            continue
                        if (
                            timestamp_ms <= 0
                            or not math.isfinite(last_price)
                            or last_price <= 0
                            or not math.isfinite(previous_close)
                            or previous_close <= 0
                        ):
                            raise ProviderUnavailable(
                                "Upstox returned an invalid streaming quote.",
                                status_code=502,
                            )
                        try:
                            timestamp = datetime.fromtimestamp(
                                timestamp_ms / 1000, timezone.utc
                            )
                        except (OverflowError, OSError, ValueError) as error:
                            raise ProviderUnavailable(
                                "Upstox returned an invalid streaming timestamp.",
                                status_code=502,
                            ) from error
                        quote = MarketQuote(
                            symbol=symbol.strip().upper(),
                            exchange=exchange.strip().upper(),
                            last_price=last_price,
                            change=last_price - previous_close,
                            change_percent=(last_price - previous_close) / previous_close * 100,
                            timestamp=timestamp,
                            provider=self.name,
                            source="Upstox V3 market stream",
                            data_status=quote_data_status(timestamp),
                        )
                        self._health.record_success()
                        yield quote
            raise ProviderUnavailable("Upstox market stream ended unexpectedly.")
        except ProviderUnavailable as error:
            self._health.record_failure(error)
            raise
        except (OSError, TimeoutError, websockets.exceptions.WebSocketException) as error:
            unavailable = ProviderUnavailable(
                "Upstox market stream could not be reached.", status_code=503
            )
            self._health.record_failure(unavailable)
            raise unavailable from error


class YahooFinanceHistoricalProvider(HealthTrackedProvider):
    name = "yahoo"
    source_label = "Yahoo Finance daily historical candles"
    provenance_note = (
        "Daily historical candles retrieved from Yahoo Finance via yfinance; "
        "not live quotes. Yahoo timestamps are interpreted in Asia/Kolkata "
        "and normalized to UTC."
    )

    def __init__(self) -> None:
        super().__init__()
        self._cache: dict[tuple, tuple[float, list[OHLCVCandle]]] = {}
        self._lock = threading.Lock()

    def status(self) -> dict[str, object]:
        return {
            "provider": self.name,
            "status": "HISTORICAL",
            "configured": True,
            "capabilities": {
                "search": True,
                "historical_ohlcv": True,
                "quotes": False,
                "streaming": False,
            },
            "message": (
                "Yahoo Finance daily historical candles only; not live quotes. "
                "Only explicitly supported NSE symbols are available."
            ),
            **self._health_status(),
        }

    @_track_health
    def search_instruments(
        self, query: str, limit: int = 50
    ) -> list[InstrumentMetadata]:
        normalized = query.strip().upper()
        instruments = [
            InstrumentMetadata(symbol=symbol, exchange="NSE", name=symbol)
            for symbol in YAHOO_NSE_TICKERS
            if not normalized
            or normalized in symbol
            or normalized == YAHOO_NSE_TICKERS[symbol]
        ]
        return instruments[:limit]

    @_track_health
    def historical_daily_candles(
        self,
        symbol: str,
        exchange: str,
        start: date | None = None,
        end: date | None = None,
    ) -> list[OHLCVCandle]:
        normalized_symbol = symbol.strip().upper()
        normalized_exchange = exchange.strip().upper()
        if (
            not SYMBOL_PATTERN.fullmatch(normalized_symbol)
            or normalized_exchange != "NSE"
        ):
            raise ValueError("Yahoo Finance supports only validated NSE symbols.")
        yahoo_symbol = YAHOO_NSE_TICKERS.get(normalized_symbol)
        if yahoo_symbol is None:
            raise ProviderUnavailable(
                f"No verified Yahoo Finance symbol mapping is available for NSE:{normalized_symbol}."
            )
        if start and end and start > end:
            raise ValueError("start date must be on or before end date")

        latest_completed_date = (
            datetime.now(MARKET_TIMEZONE).date() - timedelta(days=1)
        )
        end_date = min(end or latest_completed_date, latest_completed_date)
        start_date = start or (end_date - timedelta(days=365 * 5))
        if end_date < start_date:
            return []
        if (end_date - start_date).days > MAX_HISTORY_RANGE_DAYS:
            raise ValueError("Yahoo Finance history is limited to a 20-year date range.")

        key = ("candles", yahoo_symbol, start_date, end_date)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached and now - cached[0] < CACHE_TTL_SECONDS:
                return cached[1]

        history = None
        for attempt in range(PROVIDER_RETRY_ATTEMPTS):
            try:
                history = yfinance.Ticker(yahoo_symbol).history(
                    start=start_date.isoformat(),
                    end=(end_date + timedelta(days=1)).isoformat(),
                    interval="1d",
                    auto_adjust=False,
                    actions=False,
                    timeout=10,
                )
                break
            except (CurlRequestException, OSError, TimeoutError, YFException) as error:
                if attempt + 1 == PROVIDER_RETRY_ATTEMPTS:
                    raise ProviderUnavailable(
                        "Yahoo Finance historical data service could not be reached."
                    ) from error
                time.sleep(PROVIDER_RETRY_DELAY_SECONDS * (2**attempt))

        if history is None:
            candles: list[OHLCVCandle] = []
        elif not all(
            hasattr(history, attribute)
            for attribute in ("empty", "columns", "index", "iterrows")
        ):
            raise ProviderUnavailable(
                "Yahoo Finance returned an invalid daily history response."
            )
        elif history.empty:
            candles = []
        else:
            required_columns = {"Open", "High", "Low", "Close", "Volume"}
            if not required_columns.issubset(history.columns):
                raise ProviderUnavailable(
                    "Yahoo Finance returned incomplete daily OHLCV columns."
                )
            if len(history) > MAX_CACHED_CANDLES:
                raise ProviderUnavailable(
                    f"Yahoo Finance response exceeds the {MAX_CACHED_CANDLES} candle limit."
                )
            if getattr(history.index, "tz", None) is None:
                raise ProviderUnavailable(
                    "Yahoo Finance returned daily timestamps without a timezone."
                )
            if (
                getattr(history.index, "has_duplicates", True)
                or not getattr(history.index, "is_monotonic_increasing", False)
            ):
                raise ProviderUnavailable(
                    "Yahoo Finance returned duplicate or out-of-order daily timestamps."
                )

            candles = []
            try:
                for timestamp, row in history.iterrows():
                    open_price, high, low, close = (
                        float(row[column])
                        for column in ("Open", "High", "Low", "Close")
                    )
                    volume = float(row["Volume"])
                    if not volume.is_integer() or volume < 0:
                        raise ValueError("Daily candle volume must be a non-negative integer.")
                    if not all(
                        math.isfinite(value)
                        for value in (open_price, high, low, close)
                    ):
                        raise ValueError("Daily candle contains non-finite OHLC data.")
                    candle = OHLCVCandle(
                        timestamp=timestamp.to_pydatetime(),
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=int(volume),
                    )
                    market_date = candle.timestamp.astimezone(MARKET_TIMEZONE).date()
                    if start_date <= market_date <= end_date:
                        candles.append(candle)
            except (AttributeError, OverflowError, TypeError, ValueError) as error:
                raise ProviderUnavailable(
                    "Yahoo Finance returned invalid daily OHLCV values."
                ) from error

        with self._lock:
            if len(self._cache) >= 128:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), candles)
        return candles


    @_track_health
    def market_quote(self, symbol: str, exchange: str) -> MarketQuote:
        raise ProviderUnavailable(
            "The selected Yahoo Finance adapter supplies historical candles, not quotes.",
            status_code=501,
        )


@lru_cache(maxsize=1)
def get_market_data_provider() -> MarketDataProvider:
    provider = os.getenv("MARKET_DATA_PROVIDER", "unconfigured").strip().lower()
    if provider == "csv":
        directory = os.getenv("MARKET_DATA_CSV_DIR", "").strip()
        if directory:
            return UserCSVProvider(directory)
        return UnconfiguredProvider(
            "MARKET_DATA_PROVIDER=csv requires MARKET_DATA_CSV_DIR."
        )
    if provider == "finnhub":
        api_key = os.getenv("FINNHUB_API_KEY", "").strip()
        try:
            return FinnhubHistoricalProvider(
                api_key, os.getenv("FINNHUB_SYMBOLS", "")
            )
        except ValueError as error:
            return UnconfiguredProvider(str(error))
    if provider == "yahoo":
        return YahooFinanceHistoricalProvider()
    if provider == "upstox":
        return UpstoxProvider(os.getenv("UPSTOX_ACCESS_TOKEN", ""))
    if provider == "demo":
        return UnconfiguredProvider(
            "Demo records are not a market-data provider. Select csv, finnhub, yahoo, or upstox explicitly."
        )
    if provider == "unconfigured":
        return UnconfiguredProvider()
    return UnconfiguredProvider(
        "MARKET_DATA_PROVIDER must be csv, finnhub, yahoo, upstox, or unconfigured."
    )
