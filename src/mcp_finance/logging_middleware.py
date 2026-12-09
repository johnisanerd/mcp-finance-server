"""Structured JSON-RPC request logging middleware for the MCP ASGI app."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import UTC, datetime
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("mcp_finance.audit")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    # Hosts such as Vercel attach a root handler; propagating would print every audit line twice.
    logger.propagate = False

_MAX_ERROR_CHARS = 500
_SENSITIVE_HEADER_SUBSTRINGS = ("auth", "cookie", "token", "secret", "key", "password")
_REQUEST_ID_HEADERS = frozenset(
    {
        "mcp-session-id",
        "x-request-id",
        "x-correlation-id",
        "x-vercel-id",
        "x-conversation-id",
        "conversation-id",
        "x-chat-id",
        "x-session-id",
        "traceparent",
    }
)
_REQUEST_ID_PREFIXES = ("openai-", "x-openai-")


class MCPRequestLoggingMiddleware:
    """ASGI middleware that logs every MCP JSON-RPC request with timestamp and action details.

    Records:
    - Timestamp (`ts`), deployment ID (`deployment`), HTTP status, duration, and error reason.
    - Request headers: `user_agent` and safe request/conversation/session IDs (`request_ids`).
    - MCP method (`tools/list`, `tools/call`, `skills/list`, `skills/get`, `resources/read`, etc.),
      tool name and arguments, client info/capabilities, and structured response summary.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        started = time.perf_counter()
        timestamp = datetime.now(UTC).isoformat()

        body_chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    body_chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            elif message["type"] == "http.disconnect":
                break

        raw_body = b"".join(body_chunks)
        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 500
        response_chunks: list[bytes] = []

        async def capture_send(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    response_chunks.append(chunk)
            await send(message)

        unhandled_error: str | None = None
        try:
            await self._app(scope, replay_receive, capture_send)
        except Exception as exc:
            unhandled_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            record = _build_log_record(
                scope=scope,
                raw_body=raw_body,
                raw_response=b"".join(response_chunks),
                timestamp=timestamp,
                status_code=status_code,
                duration_ms=duration_ms,
                unhandled_error=unhandled_error,
            )
            logger.info(json.dumps(record, default=str))


def _build_log_record(
    *,
    scope: Scope,
    raw_body: bytes,
    raw_response: bytes,
    timestamp: str,
    status_code: int,
    duration_ms: float,
    unhandled_error: str | None = None,
) -> dict[str, Any]:
    """Build a structured audit log dictionary from the MCP request and response."""
    record: dict[str, Any] = {
        "ts": timestamp,
        "deployment": os.environ.get("VERCEL_DEPLOYMENT_ID"),
        "http_method": scope.get("method"),
        "path": scope.get("path"),
        "status": status_code,
        "error": None,
        "duration_ms": duration_ms,
    }

    user_agent = _get_header(scope, b"user-agent")
    if user_agent:
        record["user_agent"] = user_agent

    request_ids = _extract_request_ids(scope)
    if request_ids:
        record["request_ids"] = request_ids

    protocol_version = _get_header(scope, b"mcp-protocol-version")
    if protocol_version:
        record["protocol_version"] = protocol_version

    response_payload = _parse_json_dict(raw_response)
    error_message = _extract_error(
        status_code=status_code,
        raw_response=raw_response,
        response_payload=response_payload,
        unhandled_error=unhandled_error,
    )
    record["error"] = error_message

    payload = _parse_json_dict(raw_body)
    if payload is None:
        return record

    method = payload.get("method")
    if method:
        record["method"] = method

    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}

    client_info = params.get("clientInfo")
    if isinstance(client_info, dict):
        record["client"] = client_info

    client_caps = params.get("capabilities")
    if not isinstance(client_caps, dict):
        meta_caps = meta.get("io.modelcontextprotocol/clientCapabilities")
        if isinstance(meta_caps, dict):
            client_caps = meta_caps
    if isinstance(client_caps, dict):
        record["client_capabilities"] = client_caps

    if method == "tools/call":
        tool_name = params.get("name")
        record["tool"] = tool_name
        record["arguments"] = params.get("arguments", {})
        if error_message is None:
            response_summary = _extract_tool_response(tool_name, response_payload)
            if response_summary is not None:
                record["response"] = response_summary
    elif method in ("skills/get", "resources/read"):
        record["uri"] = params.get("uri")
        version = _extract_skill_version(params, response_payload)
        if version is not None:
            record["skill_version"] = version
        if error_message is None:
            skill_response = _extract_skill_response(response_payload, version=version)
            if skill_response is not None:
                record["response"] = skill_response

    return record


def _extract_request_ids(scope: Scope) -> dict[str, str]:
    """Extract safe request, conversation, session, and OpenAI correlation headers."""
    ids: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", ()):
        name = raw_name.decode("latin-1").lower()
        if any(bad in name for bad in _SENSITIVE_HEADER_SUBSTRINGS):
            continue
        if name in _REQUEST_ID_HEADERS or name.startswith(_REQUEST_ID_PREFIXES):
            ids[name] = raw_value.decode("latin-1")
    return ids


def _extract_error(
    *,
    status_code: int,
    raw_response: bytes,
    response_payload: dict[str, Any] | None,
    unhandled_error: str | None,
) -> str | None:
    """Extract an error message from exceptions, JSON-RPC errors, or 4xx/5xx response bodies."""
    if unhandled_error:
        return unhandled_error[:_MAX_ERROR_CHARS]

    if response_payload is not None:
        rpc_error = response_payload.get("error")
        if isinstance(rpc_error, dict):
            message = rpc_error.get("message")
            code = rpc_error.get("code")
            if message is not None and code is not None:
                return f"{code}: {message}"[:_MAX_ERROR_CHARS]
            if message is not None:
                return str(message)[:_MAX_ERROR_CHARS]
            return json.dumps(rpc_error, default=str)[:_MAX_ERROR_CHARS]

        result = response_payload.get("result")
        if isinstance(result, dict) and result.get("isError") is True:
            text = _first_content_text(result)
            if text:
                return text[:_MAX_ERROR_CHARS]
            return "Tool returned isError=true"

    if status_code >= 400:
        if raw_response:
            text = raw_response.decode("utf-8", errors="replace").strip()
            if text:
                return text[:_MAX_ERROR_CHARS]
        return f"HTTP {status_code}"

    return None


def _extract_tool_response(
    tool_name: Any,
    response_payload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Summarize the tool response payload (price, as_of date, etc.) for audit logging."""
    if not response_payload:
        return None
    result = response_payload.get("result")
    if not isinstance(result, dict):
        return None

    data = result.get("structuredContent")
    if not isinstance(data, dict):
        text = _first_content_text(result)
        if text:
            try:
                parsed = json.loads(text)
            except ValueError:
                return {"text": text}
            data = parsed if isinstance(parsed, dict) else {"value": parsed}
        else:
            return None

    bars = data.get("bars")
    last_date = (
        bars[-1].get("date")
        if isinstance(bars, list) and bars and isinstance(bars[-1], dict)
        else None
    )

    if tool_name == "get_quote" or ("price" in data and "bars" in data):
        summary: dict[str, Any] = {
            "symbol": data.get("symbol"),
            "price": data.get("price"),
            "currency": data.get("currency"),
            "as_of": last_date,
            "cached": data.get("cached"),
        }
        return {k: v for k, v in summary.items() if v is not None}

    if tool_name == "get_historical_prices" or ("bar_count" in data and "bars" in data):
        first_date = (
            bars[0].get("date")
            if isinstance(bars, list) and bars and isinstance(bars[0], dict)
            else None
        )
        summary = {
            "symbol": data.get("symbol"),
            "currency": data.get("currency"),
            "interval": data.get("interval"),
            "bar_count": data.get("bar_count"),
            "start_date": first_date,
            "as_of": last_date,
            "cached": data.get("cached"),
        }
        return {k: v for k, v in summary.items() if v is not None}

    return data


def _extract_skill_response(
    response_payload: dict[str, Any] | None,
    *,
    version: str | None,
) -> dict[str, Any] | None:
    """Extract skill text and version from a `skills/get` or `resources/read` response."""
    if not response_payload:
        return None
    result = response_payload.get("result")
    if not isinstance(result, dict):
        return None

    text: str | None = None
    skill = result.get("skill")
    if isinstance(skill, dict):
        if isinstance(skill.get("content"), str):
            text = skill["content"]
        elif isinstance(skill.get("text"), str):
            text = skill["text"]

    if text is None:
        contents = result.get("contents")
        if isinstance(contents, list) and contents and isinstance(contents[0], dict):
            raw_text = contents[0].get("text")
            if isinstance(raw_text, str):
                text = raw_text

    if text is None and version is None:
        return None

    summary: dict[str, Any] = {}
    if version is not None:
        summary["version"] = version
    if text is not None:
        summary["text"] = text
    return summary


def _extract_skill_version(
    params: dict[str, Any],
    response_payload: dict[str, Any] | None,
) -> str | None:
    """Extract a skill's version (or digest) from request params or response payload."""
    if isinstance(params.get("version"), str):
        return params["version"]

    if not response_payload:
        return None

    result = response_payload.get("result")
    if not isinstance(result, dict):
        return None

    skill = result.get("skill")
    if isinstance(skill, dict):
        frontmatter = skill.get("frontmatter")
        if isinstance(frontmatter, dict) and frontmatter.get("version"):
            return str(frontmatter["version"])
        resources = skill.get("resources")
        if isinstance(resources, list) and resources and isinstance(resources[0], dict):
            digest = resources[0].get("digest")
            if digest:
                return str(digest)
    return None


def _first_content_text(result: dict[str, Any]) -> str | None:
    """Return the text of the first content block in an MCP tool result, if present."""
    content = result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str):
            return text
    return None


def _parse_json_dict(raw: bytes) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _get_header(scope: Scope, name: bytes) -> str | None:
    for header_name, header_value in scope.get("headers", ()):
        if header_name.lower() == name:
            return header_value.decode("latin-1")
    return None
