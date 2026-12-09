"""Tests for quote and historical price fetching, caching, and fallback."""

from __future__ import annotations

import httpx
import pytest

from mcp_finance.quotes import (
    DailyBar,
    HistoricalResult,
    QuoteError,
    QuoteResult,
    TTLCache,
    get_historical_data,
    get_quote_data,
)

ALPHA_VANTAGE_SAMPLE = {
    "Time Series (Daily)": {
        "2026-12-07": {
            "1. open": "210.0",
            "2. high": "212.0",
            "3. low": "209.5",
            "4. close": "211.2",
            "5. volume": "41000000",
        },
        "2026-12-08": {
            "1. open": "211.0",
            "2. high": "213.0",
            "3. low": "210.5",
            "4. close": "212.5",
            "5. volume": "39000000",
        },
    }
}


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
    first = await get_quote_data("aapl", cache=cache, alpha_vantage_api_key="")
    second = await get_quote_data("AAPL", cache=cache, alpha_vantage_api_key="")

    assert calls == 1
    assert first.source == "yfinance"
    assert first.cached is False
    assert first.price == 212.5
    assert len(first.bars) == 1
    assert second.cached is True
    assert second.price == 212.5


@pytest.mark.anyio
async def test_yfinance_error_falls_back_to_alpha_vantage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_yfinance(symbol: str) -> QuoteResult:
        raise QuoteError("Yahoo (yfinance) failed for AAPL: YFRateLimitError: Too Many Requests")

    def handler(request: httpx.Request) -> httpx.Response:
        assert "alphavantage.co" in request.url.host
        return httpx.Response(200, json=ALPHA_VANTAGE_SAMPLE)

    monkeypatch.setattr("mcp_finance.quotes.fetch_yahoo_yfinance", failing_yfinance)

    cache: TTLCache[QuoteResult] = TTLCache(ttl_seconds=60.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = await get_quote_data(
            "AAPL",
            cache=cache,
            client=client,
            alpha_vantage_api_key="demo-key",
        )

    assert quote.source == "alpha_vantage"
    assert quote.price == 212.5
    assert len(quote.bars) == 2


@pytest.mark.anyio
async def test_yfinance_error_without_fallback_key_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_yfinance(symbol: str) -> QuoteResult:
        raise QuoteError("Yahoo (yfinance) failed for AAPL: YFRateLimitError: Too Many Requests")

    monkeypatch.setattr("mcp_finance.quotes.fetch_yahoo_yfinance", failing_yfinance)

    cache: TTLCache[QuoteResult] = TTLCache(ttl_seconds=60.0)
    with pytest.raises(QuoteError, match="YFRateLimitError.*ALPHAVANTAGE_API_KEY not set"):
        await get_quote_data("AAPL", cache=cache, alpha_vantage_api_key="")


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
