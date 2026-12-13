from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings
from app.middlewares.access_log import AccessLogMiddleware
from app.middlewares.body_limit import BodySizeLimitMiddleware
from app.middlewares.client_id import ClientIdMiddleware
from app.middlewares.request_id import REQUEST_ID_HEADER, RequestIDMiddleware


def register_middlewares(app: FastAPI, settings: Settings) -> None:
    # add_middleware wraps the app, so the last one added is the outermost.
    # Body limit innermost: its 413 still gets CORS headers and a request id.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(ClientIdMiddleware)  # which browser tab made a change (live events)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        # Bearer tokens, not cookies: browsers never need to send credentials.
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        # Cross-origin JavaScript can only read headers listed here: the request id for
        # error reports, Retry-After for 429 countdowns, Content-Disposition for download
        # file names, and the deprecation notice headers.
        expose_headers=[REQUEST_ID_HEADER, "Retry-After", "Content-Disposition", "Deprecation", "Sunset", "Link"],
    )
    if settings.ACCESS_LOG:
        # Inside the request-id middleware, so its lines carry the request id.
        app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)
