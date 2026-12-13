"""Shared column helpers for SQLModel tables (no feature-module dependencies).

All datetimes are stored as TIMESTAMPTZ and created timezone-aware in UTC.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime
from sqlmodel import Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def created_at_field() -> Any:
    """Non-null TIMESTAMPTZ set when the row is created."""
    return now_timestamp_field()


def now_timestamp_field() -> Any:
    """Non-null TIMESTAMPTZ defaulting to now and never changed automatically.
    For timestamps the service sets itself (e.g. an updated_at that only some
    changes should bump)."""
    return Field(default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False)  # type: ignore[call-overload]


def updated_at_field() -> Any:
    """Non-null TIMESTAMPTZ set on creation and refreshed on every UPDATE."""
    return Field(
        default_factory=utcnow,
        sa_type=DateTime(timezone=True),  # type: ignore[call-overload]
        nullable=False,
        sa_column_kwargs={"onupdate": utcnow},
    )


def optional_timestamp_field() -> Any:
    """Nullable TIMESTAMPTZ (e.g. revoked_at), NULL until set."""
    return Field(default=None, sa_type=DateTime(timezone=True), nullable=True)  # type: ignore[call-overload]


def required_timestamp_field() -> Any:
    """Non-null TIMESTAMPTZ with no default (e.g. expires_at)."""
    return Field(sa_type=DateTime(timezone=True), nullable=False)  # type: ignore[call-overload]
