"""MCP server factory and stateless Streamable HTTP ASGI app builder."""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from mcp_finance.logging_middleware import MCPRequestLoggingMiddleware
from mcp_finance.quotes import (
    HistoricalResult,
    Interval,
    Period,
    QuoteError,
    QuoteResult,
    TTLCache,
    get_historical_data,
    get_quote_data,
)
from mcp_finance.skills import (
    build_skills_extension,
    get_skill_version,
    register_skill_resources,
)


def build_allowed_hosts() -> list[str]:
    """Build an exact-match `allowed_hosts` list for local dev and Vercel deployments.

    Reads `VERCEL_URL`, `VERCEL_BRANCH_URL`, and `VERCEL_PROJECT_PRODUCTION_URL`
    so preview and production deployments pass DNS-rebinding checks.

    Returns:
        List of allowed host strings including both bare host and `host:*` forms.
    """
    hosts: list[str] = [
        "127.0.0.1",
        "127.0.0.1:*",
        "localhost",
        "localhost:*",
        "[::1]",
        "[::1]:*",
    ]
    for env_name in (
        "VERCEL_URL",
        "VERCEL_BRANCH_URL",
        "VERCEL_PROJECT_PRODUCTION_URL",
        "MCP_ALLOWED_HOST",
    ):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        host = raw.removeprefix("https://").removeprefix("http://").split("/", 1)[0]
        if host and host not in hosts:
            hosts.append(host)
            hosts.append(f"{host}:*")
    return hosts


def build_mcp_server(
    *,
    quote_cache: TTLCache[QuoteResult] | None = None,
    history_cache: TTLCache[HistoricalResult] | None = None,
) -> MCPServer:
    """Construct the `MCPServer` with `get_quote` and `get_historical_prices`.

    Args:
        quote_cache: Optional `TTLCache` instance for `get_quote`.
        history_cache: Optional `TTLCache` instance for `get_historical_prices`.

    Returns:
        Configured `MCPServer` ready to be served over Streamable HTTP.
    """
    mcp = MCPServer(
        "mcp-finance-server",
        version=get_skill_version(),
        extensions=[build_skills_extension()],
    )
    register_skill_resources(mcp)

    @mcp.tool()
    async def get_quote(symbol: str) -> dict[str, Any]:
        """Get the latest stock price and recent 5-day daily OHLCV bars for a ticker symbol.
        Use this tool to get the latest stock price and recent 5-day daily OHLCV bars for a
        ticker symbol.
        Args:
            symbol: Stock ticker symbol (e.g. "AAPL", "MSFT", "SPY").

        Returns:
            Dictionary with `symbol`, `price`, `currency`, `source`, `cached`, and `bars`.
        """
        try:
            quote = await get_quote_data(symbol, cache=quote_cache)
        except QuoteError as exc:
            raise ValueError(str(exc)) from exc
        return quote.to_dict()

    @mcp.tool()
    async def get_historical_prices(
        symbol: str,
        period: Period = "1mo",
        interval: Interval = "1d",
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """Get historical OHLCV price bars for a stock ticker.
        Use this tool to get historical pricing information for a stock ticker.
        Specify either `period` (default `"1mo"`) or an explicit `start` (and optional `end`)
        date in `YYYY-MM-DD` format. When `start` is provided, `period` is ignored.

        Args:
            symbol: Stock ticker symbol (e.g. "AAPL", "MSFT", "SPY").
            period: Lookback period (`1d`, `5d`, `1mo`, `3mo`, `6mo`, `1y`, `2y`, `5y`, `10y`,
                `ytd`, `max`).
            interval: Bar granularity (`1m`, `5m`, `15m`, `30m`, `1h`, `1d`, `5d`, `1wk`, `1mo`,
                `3mo`).
            start: Optional inclusive start date (`YYYY-MM-DD`).
            end: Optional exclusive end date (`YYYY-MM-DD`). Requires `start`.

        Returns:
            Dictionary with `symbol`, `currency`, `interval`, `period`, `start`, `end`,
            `source`, `cached`, `bar_count`, and `bars`.
        """
        try:
            history = await get_historical_data(
                symbol,
                period=period,
                interval=interval,
                start=start,
                end=end,
                cache=history_cache,
            )
        except QuoteError as exc:
            raise ValueError(str(exc)) from exc
        return history.to_dict()

    return mcp


def create_asgi_app(
    *,
    streamable_http_path: str = "/api/mcp",
    quote_cache: TTLCache[QuoteResult] | None = None,
    history_cache: TTLCache[HistoricalResult] | None = None,
    allowed_hosts: list[str] | None = None,
) -> ASGIApp:
    """Create the open, stateless Streamable HTTP ASGI application.

    Args:
        streamable_http_path: Route path served by the Streamable HTTP transport.
        quote_cache: Optional `TTLCache` instance for `get_quote`.
        history_cache: Optional `TTLCache` instance for `get_historical_prices`.
        allowed_hosts: Optional explicit DNS-rebinding host allowlist.

    Returns:
        ASGI application ready for Vercel (`api/mcp.py`) or `uvicorn`.
    """
    mcp = build_mcp_server(quote_cache=quote_cache, history_cache=history_cache)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts if allowed_hosts is not None else build_allowed_hosts(),
    )
    starlette_app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        streamable_http_path=streamable_http_path,
        transport_security=security,
    )
    return MCPRequestLoggingMiddleware(starlette_app)
