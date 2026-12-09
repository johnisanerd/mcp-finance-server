"""Tests for quote and historical price fetching and caching."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from yfinance import cache as yf_cache

from mcp_finance.quotes import (
    DailyBar,
    HistoricalResult,
    QuoteError,
    QuoteResult,
    TTLCache,
    get_historical_data,
    get_quote_data,
)


@pytest.mark.anyio
async def test_yfinance_primary_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def fake_yfinance(symbol: str) -> QuoteResult:
        nonlocal calls
        calls += 1
        return QuoteResult(
            symbol=symbol,
            price=212.5,
            currency="USD",
            source="yfinance",
            bars=[
                DailyBar(
                    date="2026-12-08",
                    open=211.0,
                    high=213.0,
                    low=210.5,
                    close=212.5,
                    volume=39000000,
                )
            ],
        )

    monkeypatch.setattr("mcp_finance.quotes.fetch_yahoo_yfinance", fake_yfinance)

    cache: TTLCache[QuoteResult] = TTLCache(ttl_seconds=60.0)
    first = await get_quote_data("aapl", cache=cache)
    second = await get_quote_data("AAPL", cache=cache)

    assert calls == 1
    assert first.source == "yfinance"
    assert first.cached is False
    assert first.price == 212.5
    assert len(first.bars) == 1
    assert second.cached is True
    assert second.price == 212.5


@pytest.mark.anyio
async def test_historical_prices_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def fake_historical(
        symbol: str,
        *,
        period: str = "1mo",
        interval: str = "1d",
        start: str | None = None,
        end: str | None = None,
    ) -> HistoricalResult:
        nonlocal calls
        calls += 1
        return HistoricalResult(
            symbol=symbol,
            currency="USD",
            interval=interval,
            period=None if start else period,
            start=start,
            end=end,
            source="yfinance",
            bars=[
                DailyBar(
                    date="2026-11-10",
                    open=340.0,
                    high=345.0,
                    low=339.0,
                    close=344.5,
                    volume=25000000,
                )
            ],
        )

    monkeypatch.setattr("mcp_finance.quotes.fetch_historical_yfinance", fake_historical)

    cache: TTLCache[HistoricalResult] = TTLCache(ttl_seconds=60.0)
    first = await get_historical_data(
        "aapl",
        start="2026-11-01",
        end="2026-12-01",
        interval="1d",
        cache=cache,
    )
    second = await get_historical_data(
        "AAPL",
        start="2026-11-01",
        end="2026-12-01",
        interval="1d",
        cache=cache,
    )

    assert calls == 1
    assert first.cached is False
    assert first.period is None
    assert first.start == "2026-11-01"
    assert first.end == "2026-12-01"
    assert second.cached is True
    assert second.to_dict()["bar_count"] == 1


@pytest.mark.anyio
async def test_historical_date_validation() -> None:
    with pytest.raises(QuoteError, match="without 'start'"):
        await get_historical_data("AAPL", end="2026-12-01")
    with pytest.raises(QuoteError, match="expected YYYY-MM-DD"):
        await get_historical_data("AAPL", start="12/01/2026")
    with pytest.raises(QuoteError, match="after 'start'"):
        await get_historical_data("AAPL", start="2026-12-05", end="2026-12-01")


@pytest.mark.anyio
async def test_invalid_symbol_rejected() -> None:
    with pytest.raises(QuoteError, match="Invalid ticker symbol"):
        await get_quote_data("AAPL; DROP TABLE")


def test_yfinance_caches_use_temp_dir() -> None:
    """TzCache and CookieCache must open databases under the temp dir (writable on Vercel)."""
    temp_dir = Path(tempfile.gettempdir())
    for db in (yf_cache.get_tz_cache().get_db(), yf_cache.get_cookie_cache().get_db()):
        assert db is not None
        assert Path(db.database).is_relative_to(temp_dir)
