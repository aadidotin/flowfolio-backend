"""Unit tests for password hashing and token handling (no database)."""

import uuid
from datetime import timedelta

import jwt
import pytest

from app.core import security
from app.core.config import settings


def test_password_hash_round_trip() -> None:
    hashed = security.hash_password("s3cret-password")
    assert hashed != "s3cret-password"
    assert hashed.startswith("$argon2")
    assert security.verify_password("s3cret-password", hashed)[0] is True
    assert security.verify_password("wrong-password", hashed)[0] is False


def test_access_token_round_trip() -> None:
    user_id, session_id = uuid.uuid4(), uuid.uuid4()
    token, _ = security.create_access_token(user_id, session_id)
    claims = security.decode_token(token, "access")
    assert (claims.user_id, claims.session_id) == (user_id, session_id)


def test_token_types_are_not_interchangeable() -> None:
    user_id, session_id = uuid.uuid4(), uuid.uuid4()
    access, _ = security.create_access_token(user_id, session_id)
    refresh, _ = security.create_refresh_token(user_id, session_id, uuid.uuid4())
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(access, "refresh")
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(refresh, "access")


def test_type_claim_is_checked_even_with_the_right_secret() -> None:
    payload = {"sub": str(uuid.uuid4()), "sid": str(uuid.uuid4()), "jti": str(uuid.uuid4()),
               "type": "refresh", "iat": 0, "exp": 9999999999}
    forged = jwt.encode(payload, settings.JWT_ACCESS_SECRET.get_secret_value(), algorithm="HS256")
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(forged, "access")


def test_expired_token_is_rejected() -> None:
    token, _ = security.create_access_token(uuid.uuid4(), uuid.uuid4(), expires_delta=timedelta(seconds=-1))
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(token, "access")


@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c"])
def test_malformed_token_is_rejected(token: str) -> None:
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(token, "access")


def test_tampered_token_is_rejected() -> None:
    token, _ = security.create_access_token(uuid.uuid4(), uuid.uuid4())
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{signature[:-2]}{'AA' if signature[-2:] != 'AA' else 'BB'}"
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(tampered, "access")


def test_none_algorithm_is_rejected() -> None:
    payload = {"sub": str(uuid.uuid4()), "sid": str(uuid.uuid4()), "jti": str(uuid.uuid4()),
               "type": "access", "iat": 0, "exp": 9999999999}
    unsigned = jwt.encode(payload, key=None, algorithm="none")  # type: ignore[arg-type]
    with pytest.raises(security.InvalidTokenError):
        security.decode_token(unsigned, "access")


def test_refresh_token_hash_is_stable_and_not_the_token() -> None:
    assert security.hash_token("abc") == security.hash_token("abc")
    assert security.hash_token("abc") != "abc"
    assert len(security.hash_token("abc")) == 64
