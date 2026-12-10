# mcp-finance-server

An open-source MCP server for financial data and real-time stock information.

## Command Line Testing

Test the server response to a request for the latest stock price and recent 5-day daily OHLCV bars for a ticker symbol.

```bash
curl -s https://mcp-finance-server.vercel.app/api/mcp \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -H 'MCP-Protocol-Version: 2026-07-28' \
  -H 'MCP-Method: tools/call' \
  -H 'MCP-Name: get_quote' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_quote","arguments":{"symbol":"AAPL"},"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}'
```

Request the exposed skills from the server.

```bash
curl -s https://mcp-finance-server.vercel.app/api/mcp \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -H 'MCP-Protocol-Version: 2026-07-28' \
  -H 'MCP-Method: skills/list' \
  -d '{"jsonrpc":"2.0","id":1,"method":"skills/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}'
```

## Install the MCP Server

The hosted server is a public Streamable HTTP endpoint. No API key or sign-in is required.

```text
https://mcp-finance-server.vercel.app/api/mcp
```

### ChatGPT

1. Open [ChatGPT](https://chatgpt.com) on the web.
2. Go to **Plugins**, select the plus button, then **Add custom MCP server**.
3. Name it `mcp-finance-server`.
4. Under **Connection**, set the server URL to `https://mcp-finance-server.vercel.app/api/mcp`.
5. Set authentication to **No authentication**.
6. Review the risk warning, select **I understand and want to continue**, then **Create as a plugin**.
7. Install the plugin from your personal plugins (or the workspace where you created it).
8. In a conversation, type `@` and select **mcp-finance-server**. Ask for a quote, for example: `Use get_quote for AAPL`.

Workspace permissions can block custom MCP servers. The server must be reachable from the public internet, which this URL is.

### Cursor

In [Cursor](https://cursor.com/referral?code=XQP4VBLI3NNX), open **Settings → MCP → Add new MCP server** and use the URL above. Or add this to `~/.cursor/mcp.json` (global) or `.cursor/mcp.json` (this project):

```json
{
  "mcpServers": {
    "mcp-finance-server": {
      "url": "https://mcp-finance-server.vercel.app/api/mcp"
    }
  }
}
```

Reload MCP servers, then ask for a ticker such as `AAPL`. The tools are `get_quote` and `get_historical_prices`.


## Stack

- Python 3.12+ managed with `uv`
- Official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- `yfinance` for stock quotes and historical OHLCV data
- Stateless Streamable HTTP ASGI app exported from `api/mcp.py` for Vercel Python Functions

## Tools

- **`get_quote(symbol)`**: latest price and recent 5-day daily OHLCV bars via `yfinance` with an in-memory TTL cache.
- **`get_historical_prices(symbol, period="1mo", interval="1d", start=None, end=None)`**: historical OHLCV bars via `yfinance`, supporting either `period` (`1d`, `5d`, `1mo`, `3mo`, `6mo`, `1y`, `2y`, `5y`, `10y`, `ytd`, `max`) or explicit `start`/`end` ISO dates (`YYYY-MM-DD`) and intraday/daily/weekly/monthly intervals.

## Authentication

This server is open and requires **no authentication**, so it can be connected directly to clients like ChatGPT that do not support static bearer tokens.

## Local Development

```bash
uv sync
uv run uvicorn api.mcp:app --host 127.0.0.1 --port 8000
```

Run lint and tests:

```bash
uv run ruff check .
uv run pytest
```

## Vercel Deployment

- **Entrypoint**: `[tool.vercel] entrypoint = "api.mcp:app"` in `pyproject.toml` (serves `/api/mcp`)
- **Environment variables**: none required

### Stopping and Restarting the Vercel Server

Using the [Vercel CLI](https://vercel.com/docs/cli) (authenticated via `npx vercel login`):

```bash
# Stop (pause) the project — disables production traffic
npx vercel api /v1/projects/mcp-finance-server/pause -X POST

# Restart (unpause) the project — re-enables production traffic
npx vercel api /v1/projects/mcp-finance-server/unpause -X POST

# Redeploy production from scratch
npx vercel --prod --force
```
