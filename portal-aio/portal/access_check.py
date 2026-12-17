"""Which callers the portal and the tunnel manager accept (ADR 0078).

A caller inside the container is always accepted. The portal also
accepts a request that Caddy forwarded, which carries the key Caddy was configured
with. The tunnel manager accepts local callers only.
"""
import hmac
import os

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from control_access import is_proxied

# Written by caddy_manager/caddy_config_manager.py, which configures Caddy to send the
# key on the requests it forwards to the portal. The file holds the container label,
# the key and a hash, one per line.
EDGE_KEY_FILE = "/etc/vast-portal/edge-key"
EDGE_HEADER = "x-vast-portal-edge"
# The Caddyfile Caddy runs, and the line in it that brings in the snippet sending the
# key: a Caddyfile written by an older portal does not have it.
CADDY_CONFIG = "/etc/Caddyfile"
CADDY_KEY_IMPORT = "import /etc/vast-portal/auth.caddy"


def _edge_key():
    try:
        with open(EDGE_KEY_FILE) as f:
            lines = f.read().split("\n")
    except OSError:
        return None
    return lines[1].strip() if len(lines) > 1 and lines[1].strip() else None


def came_through_caddy(headers) -> bool:
    """True if the request carries the key Caddy sends to the portal."""
    sent = headers.get(EDGE_HEADER)
    key = _edge_key()
    return bool(sent and key) and hmac.compare_digest(sent.encode(), key.encode())


def caddy_config_is_older(caddy_started, caddyfile=CADDY_CONFIG):
    """True when Caddy's running configuration was written, during this run of Caddy,
    by an older portal: it sends no key, so the portal refuses everything Caddy
    forwards. A Caddyfile older than this run of Caddy is about to be rewritten, so it
    says nothing."""
    try:
        written = os.stat(caddyfile).st_mtime
        with open(caddyfile) as f:
            text = f.read()
    except OSError:
        return False
    # Empty: the config writer is part way through writing it.
    return bool(text) and written >= caddy_started and CADDY_KEY_IMPORT not in text


class AccessCheck:
    """ASGI middleware: admit local callers, and requests Caddy forwarded when
    ``allow_caddy`` is set. Covers HTTP and WebSocket requests."""

    def __init__(self, app, allow_caddy: bool):
        self.app = app
        self.allow_caddy = allow_caddy

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            if is_proxied(headers) and not (self.allow_caddy and came_through_caddy(headers)):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": "Forbidden"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)
