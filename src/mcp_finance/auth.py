"""Bearer-token ASGI authentication middleware."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class BearerTokenMiddleware:
    """ASGI middleware enforcing `Authorization: Bearer <MCP_TOKEN>` on HTTP requests.

    Fails closed when `MCP_TOKEN` is unset or empty.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        token_getter: Callable[[], str] | None = None,
    ) -> None:
        self._app = app
        self._token_getter = token_getter or (lambda: os.environ.get("MCP_TOKEN", ""))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        expected = self._token_getter().strip()
        if not expected:
            response = JSONResponse(
                {"error": "Server misconfigured: MCP_TOKEN is not set"},
                status_code=503,
            )
            await response(scope, receive, send)
            return

        auth_header = _get_header(scope, b"authorization")
        if not auth_header or not auth_header.lower().startswith("bearer "):
            response = JSONResponse(
                {"error": "Unauthorized: missing Bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        presented = auth_header[7:].strip()
        if not secrets.compare_digest(presented, expected):
            response = JSONResponse(
                {"error": "Unauthorized: invalid Bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await self._app(scope, receive, send)


def _get_header(scope: Scope, name: bytes) -> str | None:
    """Read a case-insensitive HTTP header value from an ASGI scope."""
    for header_name, header_value in scope.get("headers", ()):
        if header_name.lower() == name:
            return header_value.decode("latin-1")
    return None
