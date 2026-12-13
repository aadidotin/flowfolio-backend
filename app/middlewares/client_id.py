"""Reads the browser tab's id from the `X-Client-Id` header into a ContextVar,
so live events can say which tab made a change (that tab marks them "mine").

Set here, in the request's outer async context, so it reaches the endpoint and
its services (sync endpoints run in a worker thread with a copy of this
context). Values that aren't 1-64 characters of [A-Za-z0-9_-] are ignored.
"""

import re
from contextvars import ContextVar

from starlette.types import ASGIApp, Receive, Scope, Send

CLIENT_ID_HEADER = b"x-client-id"
_VALID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

current_client_id: ContextVar[str | None] = ContextVar("current_client_id", default=None)


def valid_client_id(value: object) -> str | None:
    return value if isinstance(value, str) and _VALID.match(value) else None


class ClientIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = dict(scope["headers"]).get(CLIENT_ID_HEADER, b"")
        token = current_client_id.set(valid_client_id(raw.decode("latin-1")))
        try:
            await self.app(scope, receive, send)
        finally:
            current_client_id.reset(token)
