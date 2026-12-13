"""Login sessions and their refresh tokens.

An AuthSession is one login (one device/browser). Every access token carries its
session ID, so revoking the session (logout, or refresh-token reuse) invalidates
the session's access tokens immediately. Refresh tokens are rotated: each is
single-use, and presenting a used one revokes the whole session.

Rows are deleted with their user (ON DELETE CASCADE): auth data has no meaning
without the account.

AuthAttempt rows count failed logins, registrations and sent confirmation
codes for brute-force protection. They are not linked to users (an attacker may try emails that have
no account) and are purged by the maintenance command once old.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Index
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, optional_timestamp_field, required_timestamp_field


class AuthSession(SQLModel, table=True):
    __tablename__ = "auth_sessions"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN ('logout', 'refresh_token_reuse')",
            name="revoke_reason_valid",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    created_at: datetime = created_at_field()
    revoked_at: datetime | None = optional_timestamp_field()
    # "logout" or "refresh_token_reuse" (enforced by a CHECK); kept for auditing.
    revoke_reason: str | None = Field(default=None, max_length=32)


class RefreshToken(SQLModel, table=True):
    __tablename__ = "refresh_tokens"  # type: ignore[assignment]

    # Also the token's `jti` claim.
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    session_id: uuid.UUID = Field(foreign_key="auth_sessions.id", ondelete="CASCADE", index=True)
    # SHA-256 of the token; the token itself is never stored.
    token_hash: str = Field(max_length=64, unique=True, index=True)
    expires_at: datetime = required_timestamp_field()
    used_at: datetime | None = optional_timestamp_field()
    created_at: datetime = created_at_field()


class AuthAttempt(SQLModel, table=True):
    __tablename__ = "auth_attempts"  # type: ignore[assignment]
    __table_args__ = (
        # email_code: a confirmation code was sent (limits resends per hour).
        CheckConstraint("kind IN ('login_failure', 'register', 'email_code')", name="kind_valid"),
        Index("ix_auth_attempts_kind_email_created_at", "kind", "email", "created_at"),
        Index("ix_auth_attempts_kind_ip_created_at", "kind", "ip", "created_at"),
        Index("ix_auth_attempts_created_at", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    kind: str = Field(max_length=16)
    email: str | None = Field(default=None, max_length=320)  # normalised (lower-case)
    ip: str | None = Field(default=None, max_length=45)
    created_at: datetime = created_at_field()


class PendingSignup(SQLModel, table=True):
    """A sign-up waiting for its emailed code: no account exists until the code
    is entered (POST /auth/register/confirm creates it). One per email; signing
    up again updates it in place. Only hashes of the ticket (held by the browser
    that signed up) and of the code are stored. Purged once `expires_at` passes."""

    __tablename__ = "pending_signups"  # type: ignore[assignment]

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    email: str = Field(max_length=320, unique=True, index=True)  # normalised
    full_name: str = Field(max_length=100)
    password_hash: str = Field(max_length=255)
    # SHA-256 of the sign-up ticket; the ticket itself is never stored.
    ticket_hash: str = Field(max_length=64, unique=True, index=True)
    # HMAC of the current code, keyed with this row's id ("" until one is sent).
    code_hash: str = Field(max_length=64)
    code_expires_at: datetime = required_timestamp_field()
    attempts: int = Field(default=0)  # wrong tries on the current code
    code_sent_at: datetime = required_timestamp_field()
    expires_at: datetime = required_timestamp_field()
    created_at: datetime = created_at_field()
