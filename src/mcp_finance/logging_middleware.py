"""Structured JSON-RPC request logging middleware for the MCP ASGI app."""

from __future__ import annotations

import json
import logging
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


class MCPRequestLoggingMiddleware:
    """ASGI middleware that logs every MCP JSON-RPC request with timestamp and action details.

    Records:
    - `tools/list`
    - `tools/call` (with `tool` name and `arguments`)
    - `skills/list`
    - `skills/get` and `resources/read` (with `uri` and `skill_version` when available)
    - any other MCP JSON-RPC method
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

        try:
            await self._app(scope, replay_receive, capture_send)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            record = _build_log_record(
                scope=scope,
                raw_body=raw_body,
                raw_response=b"".join(response_chunks),
                timestamp=timestamp,
                status_code=status_code,
                duration_ms=duration_ms,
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
) -> dict[str, Any]:
    """Build a structured audit log dictionary from the MCP request and response."""
    record: dict[str, Any] = {
        "timestamp": timestamp,
        "http_method": scope.get("method"),
        "path": scope.get("path"),
        "status_code": status_code,
        "duration_ms": duration_ms,
    }

    protocol_version = _get_header(scope, b"mcp-protocol-version")
    if protocol_version:
        record["protocol_version"] = protocol_version

    payload = _parse_json_dict(raw_body)
    if payload is None:
        return record

    method = payload.get("method")
    if method:
        record["mcp_method"] = method

    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    if method == "tools/call":
        record["tool"] = params.get("name")
        record["arguments"] = params.get("arguments", {})
    elif method in ("skills/get", "resources/read"):
        record["uri"] = params.get("uri")
        version = _extract_skill_version(params, _parse_json_dict(raw_response))
        if version is not None:
            record["skill_version"] = version

    return record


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
