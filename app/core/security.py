"""Password hashing, JWT creation/decoding, token hashing and one-time codes.

Access and refresh tokens are HS256 JWTs signed with different secrets and
tagged with a `type` claim, so neither can be used in place of the other.
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import settings
from app.core.models import utcnow

ALGORITHM = "HS256"
TokenType = Literal["access", "refresh"]

_password_hash = PasswordHash((Argon2Hasher(),))

# Verified against when the email is unknown, so a failed login takes the same
# time whether or not the account exists.
_DUMMY_PASSWORD_HASH = _password_hash.hash("dummy-password-for-timing-equalisation")


class InvalidTokenError(Exception):
    """The token is malformed, has a bad signature, is expired or of the wrong type."""


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID
    token_id: uuid.UUID
    expires_at: datetime


# --- Passwords -------------------------------------------------------------------


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> tuple[bool, str | None]:
    """Returns (is_valid, new_hash). new_hash is set when the stored hash uses
    outdated parameters and should be replaced."""
    return _password_hash.verify_and_update(password, password_hash)


def burn_password_check(password: str) -> None:
    """Spend the same time as a real verification (for unknown accounts)."""
    _password_hash.verify(password, _DUMMY_PASSWORD_HASH)


# --- JWTs -------------------------------------------------------------------------


def _secret(token_type: TokenType) -> str:
    secret = settings.JWT_ACCESS_SECRET if token_type == "access" else settings.JWT_REFRESH_SECRET
    return secret.get_secret_value()


def _create_token(
    token_type: TokenType,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_id: uuid.UUID,
    expires_delta: timedelta,
) -> tuple[str, datetime]:
    now = utcnow()
    expires_at = now + expires_delta
    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": str(token_id),
        "type": token_type,
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(payload, _secret(token_type), algorithm=ALGORITHM), expires_at


def create_access_token(
    user_id: uuid.UUID, session_id: uuid.UUID, expires_delta: timedelta | None = None
) -> tuple[str, datetime]:
    delta = expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return _create_token("access", user_id, session_id, uuid.uuid4(), delta)


def create_refresh_token(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_id: uuid.UUID,
    expires_delta: timedelta | None = None,
) -> tuple[str, datetime]:
    delta = expires_delta or timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    return _create_token("refresh", user_id, session_id, token_id, delta)


def decode_token(token: str, token_type: TokenType) -> TokenClaims:
    try:
        payload = jwt.decode(
            token,
            _secret(token_type),
            algorithms=[ALGORITHM],
            options={"require": ["sub", "sid", "jti", "type", "iat", "exp"]},
        )
        if payload["type"] != token_type:
            raise InvalidTokenError("Wrong token type")
        return TokenClaims(
            user_id=uuid.UUID(payload["sub"]),
            session_id=uuid.UUID(payload["sid"]),
            token_id=uuid.UUID(payload["jti"]),
            expires_at=datetime.fromtimestamp(payload["exp"], tz=utcnow().tzinfo),
        )
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
        raise InvalidTokenError(str(exc)) from exc


def hash_token(token: str) -> str:
    """SHA-256 of a refresh token or invite token. Only the hash is stored, never the token."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_url_token() -> str:
    """A 256-bit random token for links (e.g. invites): unguessable."""
    return secrets.token_urlsafe(32)


# --- Email confirmation codes ------------------------------------------------------

CODE_DIGITS = 6


def new_code() -> str:
    """A random 6-digit code ("000000" to "999999")."""
    return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"


def hash_code(user_id: uuid.UUID, code: str) -> str:
    """HMAC-SHA256 of the code, keyed with a server secret and bound to the account:
    a leaked hash can't be turned back into the code by trying all million."""
    key = settings.JWT_ACCESS_SECRET.get_secret_value().encode()
    return hmac.new(key, f"{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


def code_matches(user_id: uuid.UUID, code: str, code_hash: str) -> bool:
    return hmac.compare_digest(hash_code(user_id, code), code_hash)
