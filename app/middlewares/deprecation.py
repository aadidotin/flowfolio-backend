"""Deprecation and sunset headers for retired API versions (pure ASGI).

Every response under /api/<version>/ of a deprecated version carries
  Deprecation: @<unix time it was deprecated>   (RFC 9745)
  Sunset: <HTTP date it will be removed>       (RFC 8594)
  Link: <migration guide>; rel="deprecation"   (when a guide is given)
so clients can detect it automatically. See docs/Operations.md for the policy.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from email.utils import format_datetime

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass(frozen=True)
class VersionDeprecation:
    deprecated_on: date
    sunset_on: date
    guide_url: str | None = None

    def headers(self) -> dict[str, str]:
        deprecated = datetime.combine(self.deprecated_on, time(), timezone.utc)
        sunset = datetime.combine(self.sunset_on, time(), timezone.utc)
        headers = {"Deprecation": f"@{int(deprecated.timestamp())}", "Sunset": format_datetime(sunset, usegmt=True)}
        if self.guide_url:
            headers["Link"] = f'<{self.guide_url}>; rel="deprecation"'
        return headers


class DeprecationMiddleware:
    def __init__(self, app: ASGIApp, deprecated: Mapping[str, VersionDeprecation]) -> None:
        self.app = app
        self.by_prefix = {f"/api/{version}/": info.headers() for version, info in deprecated.items()}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"] if scope["path"].endswith("/") else scope["path"] + "/"
        extra = next((h for prefix, h in self.by_prefix.items() if path.startswith(prefix)), None)
        if extra is None:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in extra.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_wrapper)
