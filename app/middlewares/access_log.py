"""One log line per request (pure ASGI): method, path (no query string, which
may hold search terms; no invite token, which is a secret link), status,
duration, client address and user id.

The user id is read from `scope["state"]["user_id"]`, which the auth
dependency sets once it has resolved the access token.
"""

import logging
import re
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.access")

# /api/v1/invites/<token>[/accept]: the token works like a password.
_INVITE_TOKEN = re.compile(r"^(/api/v\d+/invites/)[^/]+")


def loggable_path(path: str) -> str:
    return _INVITE_TOKEN.sub(r"\1***", path)


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})
        started = time.perf_counter()
        status = 500  # if the app fails before sending a response

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            client = scope.get("client")
            user_id = scope["state"].get("user_id")
            path = loggable_path(scope["path"])
            logger.info(
                "%s %s %s",
                scope["method"],
                path,
                status,
                extra={
                    "method": scope["method"],
                    "path": path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "client": client[0] if client else None,
                    "user_id": str(user_id) if user_id else None,
                },
            )
