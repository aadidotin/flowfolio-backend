"""Per-version API documentation.

Each version gets its own OpenAPI schema, Swagger UI and ReDoc, built only from
that version's routes:
    /api/<version>/openapi.json, /api/<version>/docs, /api/<version>/redoc
"""

from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse


def add_versioned_docs(app: FastAPI, version: str, router: APIRouter, *, title: str) -> None:
    prefix = router.prefix
    openapi_url = f"{prefix}/openapi.json"
    doc_title = f"{title} ({version})"
    schema: dict[str, Any] | None = None

    def openapi() -> dict[str, Any]:
        nonlocal schema
        if schema is None:  # built once, on first request
            schema = get_openapi(title=doc_title, version=version, routes=router.routes)
        return schema

    @app.get(openapi_url, include_in_schema=False)
    def openapi_json() -> dict[str, Any]:
        return openapi()

    @app.get(f"{prefix}/docs", include_in_schema=False)
    def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url=openapi_url, title=f"{doc_title} - Swagger UI")

    @app.get(f"{prefix}/redoc", include_in_schema=False)
    def redoc() -> HTMLResponse:
        return get_redoc_html(openapi_url=openapi_url, title=f"{doc_title} - ReDoc")
