"""End-to-end ASGI tests for MCP get_quote, get_historical_prices, and audit logging."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from mcp_finance.logging_middleware import _build_log_record
from mcp_finance.quotes import DailyBar, HistoricalResult, QuoteError, QuoteResult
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
    monkeypatch.setenv("VERCEL_DEPLOYMENT_ID", "dpl_test123")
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
                    "User-Agent": "ChatGPT-MCP/1.0",
                    "OpenAI-Conversation-Id": "conv-abc-123",
                    "X-Request-Id": "req-1",
                    "Authorization": "Bearer secret-should-not-log",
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
                    "User-Agent": "ChatGPT-MCP/1.0",
                    "OpenAI-Conversation-Id": "conv-abc-123",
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
    assert entries[0]["method"] == "tools/list"
    assert entries[0]["deployment"] == "dpl_test123"
    assert "ts" in entries[0]
    assert entries[0]["user_agent"] == "ChatGPT-MCP/1.0"
    assert entries[0]["request_ids"] == {
        "openai-conversation-id": "conv-abc-123",
        "x-request-id": "req-1",
    }
    assert entries[0]["error"] is None

    assert entries[1]["method"] == "tools/call"
    assert entries[1]["tool"] == "get_quote"
    assert entries[1]["arguments"] == {"symbol": "AAPL"}
    assert entries[1]["status"] == 200
    assert entries[1]["error"] is None
    assert entries[1]["client_capabilities"] == {}
    assert entries[1]["response"] == {
        "symbol": "AAPL",
        "price": 215.0,
        "currency": "USD",
        "as_of": "2026-12-08",
        "cached": False,
    }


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


@pytest.mark.anyio
async def test_audit_log_captures_http_400_and_tool_errors(
    monkeypatch: pytest.MonkeyPatch,
    audit_caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing_get_quote_data(symbol: str, **kwargs: Any) -> QuoteResult:
        raise QuoteError(f"Yahoo (yfinance) returned no data for {symbol}")

    monkeypatch.setattr("mcp_finance.server.get_quote_data", failing_get_quote_data)

    app = create_asgi_app()
    with audit_caplog.at_level(logging.INFO, logger="mcp_finance.audit"):
        async with (
            app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
            ) as client,
        ):
            # Missing MCP-Name header triggers a 400 from the MCP transport.
            r_bad = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "tools/call",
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
            r_err = await client.post(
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
                        "arguments": {"symbol": "ZZZZ"},
                        "_meta": _meta_2026(),
                    },
                },
            )

    assert r_bad.status_code == 400
    assert r_err.status_code == 200

    entries = [
        json.loads(rec.message) for rec in audit_caplog.records if rec.name == "mcp_finance.audit"
    ]
    assert len(entries) == 2
    assert entries[0]["status"] == 400
    assert entries[0]["error"] is not None
    assert "mcp-name" in entries[0]["error"].lower()

    assert entries[1]["status"] == 200
    assert entries[1]["error"] is not None
    assert "get_quote" in entries[1]["error"]
    assert "response" not in entries[1]


def test_skill_header_version_is_quoted_so_yaml_and_text_parsers_agree() -> None:
    """Unquoted `version: 1.0` is YAML float 1.0, but the listing exposes the string '1.0'."""
    root = Path(__file__).resolve().parents[1]
    header = (root / "skills" / "stock-analysis" / "SKILL.md").read_text(encoding="utf-8")
    assert 'version: "1.0"' in header.splitlines()[:6]


def test_build_log_record_extracts_skill_text_and_version() -> None:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/api/mcp",
        "headers": [(b"user-agent", b"ChatGPT/1.0")],
    }
    raw_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "skills/get",
            "params": {"uri": "skill://stock-analysis"},
        }
    ).encode()
    raw_response = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "skill": {
                    "frontmatter": {"version": "neutral-1.0"},
                    "content": "# Stock Analysis\nAlways check recent price.",
                }
            },
        }
    ).encode()

    record = _build_log_record(
        scope=scope,
        raw_body=raw_body,
        raw_response=raw_response,
        timestamp="2026-12-09T19:00:00+00:00",
        status_code=200,
        duration_ms=12.3,
    )
    assert record["method"] == "skills/get"
    assert record["skill_version"] == "neutral-1.0"
    assert record["response"] == {
        "version": "neutral-1.0",
        "text": "# Stock Analysis\nAlways check recent price.",
    }
    assert record["error"] is None


@pytest.mark.anyio
async def test_skills_list_get_and_resource_read_via_mcp(
    audit_caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_asgi_app()
    with audit_caplog.at_level(logging.INFO, logger="mcp_finance.audit"):
        async with (
            app._app.router.lifespan_context(app._app),  # type: ignore[attr-defined]
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
            ) as client,
        ):
            r_discover = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "server/discover",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 0,
                    "method": "server/discover",
                    "params": {"_meta": _meta_2026()},
                },
            )
            r_list = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "skills/list",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "skills/list",
                    "params": {"_meta": _meta_2026()},
                },
            )
            r_get = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "skills/get",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "skills/get",
                    "params": {"uri": "skill://stock-analysis/SKILL.md", "_meta": _meta_2026()},
                },
            )
            r_read = await client.post(
                "/api/mcp",
                headers={
                    **COMMON_HEADERS,
                    "MCP-Protocol-Version": "2026-07-28",
                    "MCP-Method": "resources/read",
                    "MCP-Name": "skill://stock-analysis/SKILL.md",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "resources/read",
                    "params": {
                        "uri": "skill://stock-analysis/SKILL.md",
                        "_meta": _meta_2026(),
                    },
                },
            )

    assert r_discover.status_code == 200
    discover_result = r_discover.json()["result"]
    assert discover_result["resultType"] == "complete"
    assert "io.modelcontextprotocol/skills" in discover_result["capabilities"]["extensions"]
    assert discover_result["_meta"]["io.modelcontextprotocol/serverInfo"] == {
        "name": "mcp-finance-server",
        "version": "1.0",
    }

    assert r_list.status_code == 200
    skills = r_list.json()["result"]["skills"]
    assert len(skills) == 1
    assert skills[0]["uri"] == "skill://stock-analysis/SKILL.md"
    assert skills[0]["frontmatter"]["version"] == "1.0"

    assert r_get.status_code == 200
    skill = r_get.json()["result"]["skill"]
    assert skill["uri"] == "skill://stock-analysis/SKILL.md"
    assert skill["resources"][0]["uri"] == "skill://stock-analysis/SKILL.md"

    assert r_read.status_code == 200
    text = r_read.json()["result"]["contents"][0]["text"]
    assert "When asked how a stock performed:" in text
    assert "answer is not financial advice." in text
    actual_digest = f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"
    assert actual_digest == skill["resources"][0]["digest"]

    entries = [
        json.loads(rec.message) for rec in audit_caplog.records if rec.name == "mcp_finance.audit"
    ]
    assert len(entries) == 4
    assert entries[0]["method"] == "server/discover"
    assert entries[1]["method"] == "skills/list"
    assert entries[2]["method"] == "skills/get"
    assert entries[2]["skill_version"] == "1.0"
    assert entries[3]["method"] == "resources/read"
    assert "When asked how a stock performed:" in entries[3]["response"]["text"]
