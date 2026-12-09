# mcp-finance-server

An open-source MCP server for financial data and real-time stock information.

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
