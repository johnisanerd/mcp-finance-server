"""End-to-end ASGI tests for MCP get_quote, get_historical_prices, and audit logging."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from mcp_finance.quotes import DailyBar, HistoricalResult, QuoteResult
from mcp_finance.server import create_asgi_app

COMMON_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture
def audit_caplog(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Capture audit records, which do not propagate to the root logger."""
    audit_logger = logging.getLogger("mcp_finance.audit")
    audit_logger.addHandler(caplog.handler)
    yield caplog
    audit_logger.removeHandler(caplog.handler)


def test_audit_records_do_not_propagate_to_root_logger() -> None:
    """Each audit line must be printed once; a root handler would print it twice on Vercel."""
    seen: list[logging.LogRecord] = []

    class _CollectHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record)

    collector = _CollectHandler()
    root = logging.getLogger()
    root.addHandler(collector)
    try:
        logging.getLogger("mcp_finance.audit").info("probe")
    finally:
        root.removeHandler(collector)

    assert seen == []


def _meta_2026() -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }


@pytest.mark.anyio
async def test_get_quote_tool_via_mcp_and_audit_log(
    monkeypatch: pytest.MonkeyPatch,
    audit_caplog: pytest.LogCaptureFixture,
) -> None:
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

    app = create_asgi_app()
    with audit_caplog.at_level(logging.INFO, logger="mcp_finance.audit"):
        async with (
            app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
            ) as client,
        ):
            r_list = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "tools/list",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/list",
                    "params": {"_meta": _meta_2026()},
                },
            )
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
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "get_quote",
                        "arguments": {"symbol": "AAPL"},
                        "_meta": _meta_2026(),
                    },
                },
            )

    assert r_list.status_code == 200
    assert r_call.status_code == 200
    body = r_call.json()["result"]
    assert body["structuredContent"]["symbol"] == "AAPL"
    assert body["structuredContent"]["price"] == 215.0

    entries = [
        json.loads(rec.message) for rec in audit_caplog.records if rec.name == "mcp_finance.audit"
    ]
    assert len(entries) == 2
    assert entries[0]["mcp_method"] == "tools/list"
    assert "timestamp" in entries[0]
    assert entries[1]["mcp_method"] == "tools/call"
    assert entries[1]["tool"] == "get_quote"
    assert entries[1]["arguments"] == {"symbol": "AAPL"}
    assert entries[1]["status_code"] == 200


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

    app = create_asgi_app()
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
