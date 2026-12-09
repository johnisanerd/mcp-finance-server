"""End-to-end ASGI tests for MCP auth, get_quote, and get_historical_prices."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mcp_finance.quotes import DailyBar, HistoricalResult, QuoteResult
from mcp_finance.server import create_asgi_app

TEST_TOKEN = "test-secret-token"
COMMON_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Authorization": f"Bearer {TEST_TOKEN}",
}


def _meta_2026() -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }


@pytest.mark.anyio
async def test_auth_rejects_missing_wrong_and_unset_token() -> None:
    app = create_asgi_app(token_getter=lambda: TEST_TOKEN)
    async with (
        app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        r_missing = await client.post("/api/mcp", json={})
        r_wrong = await client.post(
            "/api/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json={},
        )
    assert r_missing.status_code == 401
    assert r_wrong.status_code == 401

    app_unset = create_asgi_app(token_getter=lambda: "")
    async with (
        app_unset._app.router.lifespan_context(app_unset._app),  # type: ignore[attr-defined]
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_unset),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        r_unset = await client.post(
            "/api/mcp",
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            json={},
        )
    assert r_unset.status_code == 503


@pytest.mark.anyio
async def test_get_quote_tool_via_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_quote = QuoteResult(
        symbol="AAPL",
        price=215.0,
        currency="USD",
        source="yfinance",
        bars=[
            DailyBar(
                date="2026-12-08",
                open=213.0,
                high=216.0,
                low=212.5,
                close=215.0,
                volume=100,
            )
        ],
    )

    async def fake_get_quote_data(symbol: str, **kwargs: Any) -> QuoteResult:
        return fake_quote

    monkeypatch.setattr("mcp_finance.server.get_quote_data", fake_get_quote_data)

    app = create_asgi_app(token_getter=lambda: TEST_TOKEN)
    async with (
        app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        r_call = await client.post(
            "/api/mcp",
            headers={
                **COMMON_HEADERS,
                "MCP-Protocol-Version": "2026-07-28",
                "MCP-Method": "tools/call",
                "MCP-Name": "get_quote",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "get_quote",
                    "arguments": {"symbol": "AAPL"},
                    "_meta": _meta_2026(),
                },
            },
        )
    assert r_call.status_code == 200
    body = r_call.json()["result"]
    assert body["structuredContent"]["symbol"] == "AAPL"
    assert body["structuredContent"]["price"] == 215.0


@pytest.mark.anyio
async def test_get_historical_prices_tool_via_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_history = HistoricalResult(
        symbol="MSFT",
        currency="USD",
        interval="1d",
        period="1mo",
        start=None,
        end=None,
        source="yfinance",
        bars=[
            DailyBar(
                date="2026-12-08",
                open=455.0,
                high=460.0,
                low=454.0,
                close=458.5,
                volume=20000000,
            )
        ],
    )

    async def fake_get_historical_data(symbol: str, **kwargs: Any) -> HistoricalResult:
        return fake_history

    monkeypatch.setattr("mcp_finance.server.get_historical_data", fake_get_historical_data)

    app = create_asgi_app(token_getter=lambda: TEST_TOKEN)
    async with (
        app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        r_call = await client.post(
            "/api/mcp",
            headers={
                **COMMON_HEADERS,
                "MCP-Protocol-Version": "2026-07-28",
                "MCP-Method": "tools/call",
                "MCP-Name": "get_historical_prices",
            },
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "get_historical_prices",
                    "arguments": {"symbol": "MSFT", "period": "1mo", "interval": "1d"},
                    "_meta": _meta_2026(),
                },
            },
        )
    assert r_call.status_code == 200
    body = r_call.json()["result"]
    assert body["structuredContent"]["symbol"] == "MSFT"
    assert body["structuredContent"]["bar_count"] == 1
