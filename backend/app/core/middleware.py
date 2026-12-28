"""ASGI middleware: request id, access log, no-store by default and JSON 500s."""

import ipaddress
import logging
import time
from collections.abc import Collection
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import (
    HostNotAllowedError,
    OriginNotAllowedError,
    app_error_response,
    internal_error_response,
)
from app.core.request_id import REQUEST_ID_HEADER, request_id_var, resolve_request_id

logger = logging.getLogger("app.request")


# Names nobody can register in the public DNS (and Tailscale's, which only it assigns).
_PRIVATE_SUFFIXES = (".localhost", ".local", ".lan", ".home.arpa", ".internal", ".ts.net")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_home_host(host: str, allowed: Collection[str] = ()) -> bool:
    """Whether a Host header is one the app is really opened with.

    A public web page can make its own domain point to an address of the home network (DNS
    rebinding), and the browser then treats the app as that page. It can't choose the Host header:
    it carries its domain. An IP address or a name without a public domain can't be one of those.

    Args:
        host: The header, with or without port.
        allowed: Other names to accept (ALLOWED_HOSTS).
    """
    try:
        name = urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return False
    if not name:
        return False
    if "." not in name or name in allowed or name.endswith(_PRIVATE_SUFFIXES):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class SameOriginMiddleware:
    """Only the app's own page uses the API: checks Host always, and Origin on what changes data.

    SameSite=Strict isn't enough for the second one: a page on another port of the same machine is
    the same site, and the cookie goes with its requests.
    """

    def __init__(
        self, app: ASGIApp, *, allowed_hosts: Collection[str], allowed_origins: Collection[str]
    ) -> None:
        self.app = app
        self._hosts = allowed_hosts
        self._origins = allowed_origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 403 to the requests of other pages."""
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            host = headers.get("host", "").lower()
            if not is_home_host(host, self._hosts):
                await app_error_response(HostNotAllowedError())(scope, receive, send)
                return
            if scope["method"] not in _SAFE_METHODS and not self._own_page(headers, host):
                await app_error_response(OriginNotAllowedError())(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _own_page(self, headers: Headers, host: str) -> bool:
        origin = headers.get("origin")
        if origin is not None:
            return origin in self._origins or origin.lower().partition("://")[2] == host
        # Browsers send Origin on every write; without it, it's a program (curl, the tests).
        return headers.get("sec-fetch-site", "same-origin") == "same-origin"


class RequestContextMiddleware:
    """Assigns a request_id, logs each request and turns unhandled errors into a JSON 500.

    API responses default to `Cache-Control: no-store`: conversations, attachments and session
    data must not stay in the browser's HTTP cache after a logout (shared or stolen device).

    Pure ASGI (not BaseHTTPMiddleware) so streaming responses (SSE) pass through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one HTTP request (other ASGI scopes pass straight through)."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_api = str(scope.get("path", "")).startswith("/api")
        request_id = resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                if is_api and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("Unhandled error on %s %s", scope["method"], scope["path"])
            if response_started:
                raise
            await internal_error_response()(scope, receive, send_with_request_id)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "%s %s -> %d (%.1f ms)", scope["method"], scope["path"], status_code, elapsed_ms
            )
            request_id_var.reset(token)
