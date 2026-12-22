"""Which requests the Studio's web server answers: the ones a program on this computer sends, and
the ones the Studio's own page sends.

A page of any website that is open in the browser can send requests to 127.0.0.1 as well. It
gives itself away by its `Origin`, or by the name it reached this server under when its own
domain points at 127.0.0.1 (DNS rebinding)."""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Mapping
from urllib.parse import urlsplit

# keeps other sites from showing the Studio in a frame and steering clicks into it
PAGE_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'self'",
    "X-Frame-Options": "SAMEORIGIN",
}


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").rstrip(".")
    except ValueError:
        return ""


def _ip(name: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(name.partition("%")[0])
    except ValueError:
        return None


def is_loopback(name: str) -> bool:
    ip = _ip(name)
    return name == "localhost" or bool(ip and ip.is_loopback)


def _listed(name: str) -> bool:
    return name in os.environ.get("FL_MCP_ALLOWED_HOSTS", "").lower().replace(",", " ").split()


def _own_name(name: str, bound: str) -> bool:
    if is_loopback(name) or _listed(name) or name == bound.lower().rstrip("."):
        return bool(name)
    if is_loopback(bound):
        return False
    # Bound to the network on purpose: any address will do, because rebinding needs a domain.
    here = socket.gethostname().lower()
    return _ip(name) is not None or name in {here, f"{here}.local", "host.docker.internal"}


def refusal(path: str, headers: Mapping[str, str], bound: str) -> tuple[int, str] | None:
    """The status and reason to refuse a request with, or None to answer it.

    `headers` must find names in lower case, `bound` is the address the server listens on."""
    host = headers.get("host") or ""
    if not _own_name(_hostname(host), bound):
        return 421, f"this server does not answer to the name {host!r} (see FL_MCP_ALLOWED_HOSTS)"
    origin = headers.get("origin")
    if origin:
        try:
            netloc = urlsplit(origin).netloc
        except ValueError:
            netloc = ""
        # a proxy may pass its own name on in Origin only
        if netloc.lower() != host.lower() and not _listed(_hostname(netloc)):
            return 403, "requests from other web pages are refused"
    elif headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        # a link to the Studio may stand anywhere; a page may not load it into itself
        opened = headers.get("sec-fetch-dest", "document") == "document"
        if path.startswith("/api/") or not opened:
            return 403, "requests from other web pages are refused"
    return None


class LocalOnly:
    """ASGI middleware that refuses what `refusal` refuses."""

    def __init__(self, app, bound: str) -> None:
        self.app = app
        self.bound = bound

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            from starlette.datastructures import Headers
            from starlette.responses import JSONResponse

            refused = refusal(scope["path"], Headers(scope=scope), self.bound)
            if refused is not None:
                status, reason = refused
                await JSONResponse({"error": reason}, status_code=status)(scope, receive, send)
                return
        await self.app(scope, receive, send)
