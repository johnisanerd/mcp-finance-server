"""Market quote and historical price fetching with yfinance primary and Alpha Vantage fallback."""

from __future__ import annotations

import os
import re
import time
from dataclasses import asdict, dataclass, replace
from datetime import date
from typing import Any, Literal

import anyio
import httpx
import yfinance as yf

ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
DEFAULT_CACHE_TTL_SECONDS = 60.0
DEFAULT_TIMEOUT_SECONDS = 8.0
_SYMBOL_RE = re.compile(r"^[A-Z0-9.\-^]{1,12}$")

Period = Literal["1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"]
Interval = Literal["1m", "5m", "15m", "30m", "1h", "1d", "5d", "1wk", "1mo", "3mo"]

_INTRADAY_INTERVALS = {"1m", "5m", "15m", "30m", "1h"}


class QuoteError(RuntimeError):
    """Raised when market data cannot be fetched from any configured provider."""


@dataclass(frozen=True, slots=True)
class DailyBar:
    """Single OHLCV bar."""

    date: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: int | None
    dividends: float | None = None
    stock_splits: float | None = None


@dataclass(frozen=True, slots=True)
class QuoteResult:
    """Normalized quote response returned by `get_quote`."""

    symbol: str
    price: float
    currency: str
    source: str
    bars: list[DailyBar]
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize the quote result into a JSON-compatible dictionary."""
        return {
            "symbol": self.symbol,
            "price": self.price,
            "currency": self.currency,
            "source": self.source,
            "cached": self.cached,
            "bars": [_bar_to_dict(bar) for bar in self.bars],
        }


@dataclass(frozen=True, slots=True)
class HistoricalResult:
    """Normalized historical price series returned by `get_historical_prices`."""

    symbol: str
    currency: str
    interval: str
    period: str | None
    start: str | None
    end: str | None
    source: str
    bars: list[DailyBar]
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize the historical result into a JSON-compatible dictionary."""
        return {
            "symbol": self.symbol,
            "currency": self.currency,
            "interval": self.interval,
            "period": self.period,
            "start": self.start,
            "end": self.end,
            "source": self.source,
            "cached": self.cached,
            "bar_count": len(self.bars),
            "bars": [_bar_to_dict(bar) for bar in self.bars],
        }


class TTLCache[T]:
    """Simple per-process in-memory TTL cache."""

    def __init__(self, ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._store: dict[str, tuple[float, T]] = {}

    def get(self, key: str) -> T | None:
        """Return a cached item if present and unexpired."""
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: T) -> None:
        """Store `value` under `key` for the configured TTL."""
        self._store[key] = (time.monotonic() + self._ttl_seconds, value)

    def clear(self) -> None:
        """Remove all cached entries."""
        self._store.clear()


_DEFAULT_QUOTE_CACHE: TTLCache[QuoteResult] = TTLCache()
_DEFAULT_HISTORY_CACHE: TTLCache[HistoricalResult] = TTLCache()


def normalize_symbol(symbol: str) -> str:
    """Validate and uppercase a ticker symbol.

    Args:
        symbol: Raw ticker string from tool input.

    Returns:
        Normalized uppercase ticker symbol.

    Raises:
        QuoteError: If the ticker is empty or contains invalid characters.
    """
    cleaned = symbol.strip().upper()
    if not _SYMBOL_RE.match(cleaned):
        raise QuoteError(f"Invalid ticker symbol: {symbol!r}")
    return cleaned


def _validate_iso_date(value: str, field_name: str) -> date:
    """Parse and validate a `YYYY-MM-DD` date string."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise QuoteError(f"Invalid {field_name} date {value!r}; expected YYYY-MM-DD") from exc


def _extract_bars(history: Any, *, intraday: bool) -> list[DailyBar]:
    """Convert a yfinance pandas DataFrame into a list of `DailyBar` entries."""
    bars: list[DailyBar] = []
    for idx, row in history.iterrows():
        date_str = idx.isoformat() if intraday else idx.strftime("%Y-%m-%d")
        dividends = _round_opt(_float_opt(row.get("Dividends")))
        splits = _round_opt(_float_opt(row.get("Stock Splits")))
        bars.append(
            DailyBar(
                date=date_str,
                open=_round_opt(_float_opt(row.get("Open"))),
                high=_round_opt(_float_opt(row.get("High"))),
                low=_round_opt(_float_opt(row.get("Low"))),
                close=_round_opt(_float_opt(row.get("Close"))),
                volume=int(row["Volume"]) if row.get("Volume") is not None else None,
                dividends=dividends if dividends else None,
                stock_splits=splits if splits else None,
            )
        )
    return bars


def _ticker_currency(ticker: yf.Ticker) -> str:
    """Read currency from `ticker.fast_info`, defaulting to USD."""
    try:
        fast_currency = ticker.fast_info.get("currency")
        if fast_currency:
            return str(fast_currency)
    except Exception:
        pass
    return "USD"


def _fetch_yahoo_sync(symbol: str) -> QuoteResult:
    """Synchronously fetch 5-day daily bars and latest price via `yfinance`."""
    try:
        ticker = yf.Ticker(symbol)
        history = ticker.history(period="5d", interval="1d")
    except Exception as exc:
        raise QuoteError(
            f"Yahoo (yfinance) failed for {symbol}: {type(exc).__name__}: {exc}"
        ) from exc

    if history is None or history.empty:
        raise QuoteError(f"Yahoo (yfinance) returned no data for {symbol}")

    bars = _extract_bars(history, intraday=False)
    latest_close = next((bar.close for bar in reversed(bars) if bar.close is not None), None)
    if latest_close is None:
        raise QuoteError(f"Yahoo (yfinance) returned no closing price for {symbol}")

    return QuoteResult(
        symbol=symbol,
        price=latest_close,
        currency=_ticker_currency(ticker),
        source="yfinance",
        bars=bars,
    )


def _fetch_historical_sync(
    symbol: str,
    *,
    period: Period,
    interval: Interval,
    start: str | None,
    end: str | None,
) -> HistoricalResult:
    """Synchronously fetch historical OHLCV bars via `yfinance`."""
    kwargs: dict[str, Any] = {"interval": interval, "actions": True}
    if start is not None:
        kwargs["start"] = start
        if end is not None:
            kwargs["end"] = end
    else:
        kwargs["period"] = period

    try:
        ticker = yf.Ticker(symbol)
        history = ticker.history(**kwargs)
    except Exception as exc:
        raise QuoteError(
            f"Yahoo (yfinance) historical fetch failed for {symbol}: {type(exc).__name__}: {exc}"
        ) from exc

    if history is None or history.empty:
        raise QuoteError(f"Yahoo (yfinance) returned no historical data for {symbol}")

    bars = _extract_bars(history, intraday=interval in _INTRADAY_INTERVALS)
    return HistoricalResult(
        symbol=symbol,
        currency=_ticker_currency(ticker),
        interval=interval,
        period=None if start is not None else period,
        start=start,
        end=end,
        source="yfinance",
        bars=bars,
    )


async def fetch_yahoo_yfinance(symbol: str) -> QuoteResult:
    """Fetch current price and 5-day daily bars via `yfinance` in a worker thread."""
    return await anyio.to_thread.run_sync(_fetch_yahoo_sync, symbol)


async def fetch_historical_yfinance(
    symbol: str,
    *,
    period: Period = "1mo",
    interval: Interval = "1d",
    start: str | None = None,
    end: str | None = None,
) -> HistoricalResult:
    """Fetch historical OHLCV bars via `yfinance` in a worker thread."""
    return await anyio.to_thread.run_sync(
        lambda: _fetch_historical_sync(
            symbol,
            period=period,
            interval=interval,
            start=start,
            end=end,
        )
    )


async def fetch_alpha_vantage(
    symbol: str,
    api_key: str,
    client: httpx.AsyncClient,
) -> QuoteResult:
    """Fetch recent daily bars from Alpha Vantage's `TIME_SERIES_DAILY` endpoint."""
    try:
        response = await client.get(
            ALPHA_VANTAGE_URL,
            params={
                "function": "TIME_SERIES_DAILY",
                "symbol": symbol,
                "outputsize": "compact",
                "apikey": api_key,
            },
        )
    except httpx.HTTPError as exc:
        raise QuoteError(f"Alpha Vantage request failed for {symbol}: {exc}") from exc

    if response.status_code != 200:
        raise QuoteError(f"Alpha Vantage returned HTTP {response.status_code} for {symbol}")

    try:
        payload = response.json()
    except ValueError as exc:
        raise QuoteError(f"Alpha Vantage returned non-JSON response for {symbol}") from exc

    if "Error Message" in payload:
        raise QuoteError(f"Alpha Vantage error for {symbol}: {payload['Error Message']}")
    if "Note" in payload or "Information" in payload:
        msg = payload.get("Note") or payload.get("Information")
        raise QuoteError(f"Alpha Vantage rate/info notice: {msg}")

    series = payload.get("Time Series (Daily)")
    if not isinstance(series, dict) or not series:
        raise QuoteError(f"Alpha Vantage returned no daily series for {symbol}")

    recent_dates = sorted(series.keys())[-5:]
    bars: list[DailyBar] = []
    for date_str in recent_dates:
        row = series[date_str]
        bars.append(
            DailyBar(
                date=date_str,
                open=_round_opt(_float_opt(row.get("1. open"))),
                high=_round_opt(_float_opt(row.get("2. high"))),
                low=_round_opt(_float_opt(row.get("3. low"))),
                close=_round_opt(_float_opt(row.get("4. close"))),
                volume=int(row["5. volume"]) if row.get("5. volume") is not None else None,
            )
        )

    latest_close = next((bar.close for bar in reversed(bars) if bar.close is not None), None)
    if latest_close is None:
        raise QuoteError(f"Alpha Vantage returned no closing price for {symbol}")

    return QuoteResult(
        symbol=symbol,
        price=latest_close,
        currency="USD",
        source="alpha_vantage",
        bars=bars,
    )


async def get_quote_data(
    symbol: str,
    *,
    cache: TTLCache[QuoteResult] | None = None,
    client: httpx.AsyncClient | None = None,
    alpha_vantage_api_key: str | None = None,
) -> QuoteResult:
    """Fetch a stock quote using `yfinance` first, falling back to Alpha Vantage."""
    ticker = normalize_symbol(symbol)
    active_cache = cache if cache is not None else _DEFAULT_QUOTE_CACHE
    cached = active_cache.get(ticker)
    if cached is not None:
        return replace(cached, cached=True)

    api_key = (
        alpha_vantage_api_key
        if alpha_vantage_api_key is not None
        else os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    )

    try:
        result = await fetch_yahoo_yfinance(ticker)
    except QuoteError as yahoo_err:
        if not api_key:
            raise QuoteError(
                f"{yahoo_err}; Alpha Vantage fallback unavailable (ALPHAVANTAGE_API_KEY not set)"
            ) from yahoo_err

        owns_client = client is None
        active_client = (
            client if client is not None else httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS)
        )
        try:
            result = await fetch_alpha_vantage(ticker, api_key, active_client)
        except QuoteError as av_err:
            raise QuoteError(f"{yahoo_err}; fallback failed: {av_err}") from av_err
        finally:
            if owns_client:
                await active_client.aclose()

    active_cache.set(ticker, result)
    return result


async def get_historical_data(
    symbol: str,
    *,
    period: Period = "1mo",
    interval: Interval = "1d",
    start: str | None = None,
    end: str | None = None,
    cache: TTLCache[HistoricalResult] | None = None,
) -> HistoricalResult:
    """Fetch historical OHLCV bars for `symbol` via `yfinance` with TTL caching.

    Args:
        symbol: Raw ticker symbol.
        period: Lookback window when `start` is not provided.
        interval: Bar granularity (intraday or daily/weekly/monthly).
        start: Optional inclusive start date (`YYYY-MM-DD`). Overrides `period`.
        end: Optional exclusive end date (`YYYY-MM-DD`). Requires `start`.
        cache: Optional `TTLCache` override.

    Returns:
        Normalized `HistoricalResult`.

    Raises:
        QuoteError: If inputs are invalid or `yfinance` returns no data.
    """
    ticker = normalize_symbol(symbol)
    if end is not None and start is None:
        raise QuoteError("'end' cannot be specified without 'start'")

    start_clean: str | None = None
    end_clean: str | None = None
    if start is not None:
        start_date = _validate_iso_date(start, "start")
        start_clean = start_date.isoformat()
        if end is not None:
            end_date = _validate_iso_date(end, "end")
            if end_date <= start_date:
                raise QuoteError("'end' date must be after 'start' date")
            end_clean = end_date.isoformat()

    cache_key = f"{ticker}:{period}:{start_clean}:{end_clean}:{interval}"
    active_cache = cache if cache is not None else _DEFAULT_HISTORY_CACHE
    cached = active_cache.get(cache_key)
    if cached is not None:
        return replace(cached, cached=True)

    result = await fetch_historical_yfinance(
        ticker,
        period=period,
        interval=interval,
        start=start_clean,
        end=end_clean,
    )
    active_cache.set(cache_key, result)
    return result


def _bar_to_dict(bar: DailyBar) -> dict[str, Any]:
    data = asdict(bar)
    if data["dividends"] is None:
        data.pop("dividends")
    if data["stock_splits"] is None:
        data.pop("stock_splits")
    return data


def _float_opt(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _round_opt(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 4)
