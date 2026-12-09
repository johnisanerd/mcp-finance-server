"""Vercel Python ASGI entrypoint serving the MCP endpoint at `/api/mcp`."""

from mcp_finance.server import create_asgi_app

app = create_asgi_app(streamable_http_path="/api/mcp")
