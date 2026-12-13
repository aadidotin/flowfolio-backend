"""Rejects request bodies larger than a limit with 413 (pure ASGI).

A declared Content-Length over the limit is refused before the body is read.
Bodies without one (chunked) are counted as they stream in, and reading stops
as soon as the limit is passed, so an oversized upload never fills the disk.
"""

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MESSAGE = "Request body too large"


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_bytes:
            from app.exceptions.handler import error_response  # deferred: the handlers import this package

            await error_response(413, MESSAGE, headers={"Connection": "close"})(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # FastAPI re-raises HTTPExceptions from body reading; the
                    # exception handlers turn it into the standard 413 body.
                    raise HTTPException(413, MESSAGE)
            return message

        await self.app(scope, limited_receive, send)
