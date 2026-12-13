import uuid
from datetime import datetime

from sqlalchemy import delete, func, text
from sqlmodel import Session, col, select

from app.modules.auth.model import AuthAttempt, AuthSession, RefreshToken
from app.modules.user.model import User


class AuthRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_session(self, auth_session: AuthSession) -> AuthSession:
        self.session.add(auth_session)
        self.session.flush()
        return auth_session

    def add_refresh_token(self, token: RefreshToken) -> RefreshToken:
        self.session.add(token)
        self.session.flush()
        return token

    def get_refresh_token_for_update(self, token_hash: str) -> tuple[RefreshToken, AuthSession] | None:
        """Locks the token and its session row, so concurrent refreshes with the
        same token are serialised (the second one sees it as already used)."""
        statement = (
            select(RefreshToken, AuthSession)
            .join(AuthSession, col(AuthSession.id) == col(RefreshToken.session_id))
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        row = self.session.exec(statement).first()
        return (row[0], row[1]) if row else None

    def get_active_session_user(self, session_id: uuid.UUID, user_id: uuid.UUID) -> User | None:
        """The user behind an access token, if its session is live and the user is active."""
        statement = (
            select(User)
            .join(AuthSession, col(AuthSession.user_id) == col(User.id))
            .where(
                AuthSession.id == session_id,
                User.id == user_id,
                col(AuthSession.revoked_at).is_(None),
                col(User.is_active).is_(True),
            )
        )
        return self.session.exec(statement).first()

    def save(self, *instances: AuthSession | RefreshToken) -> None:
        for instance in instances:
            self.session.add(instance)
        self.session.flush()


class AttemptRepository:
    """Counters for brute-force protection."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def lock(self, key: str) -> None:
        """Serialises transactions using the same key until they end (Postgres
        advisory lock), so concurrent attempts are counted one after another."""
        self.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})

    def _filter(self, kind: str, since: datetime, email: str | None, ip: str | None):  # type: ignore[no-untyped-def]
        conditions = [col(AuthAttempt.kind) == kind, col(AuthAttempt.created_at) >= since]
        if email is not None:
            conditions.append(col(AuthAttempt.email) == email)
        if ip is not None:
            conditions.append(col(AuthAttempt.ip) == ip)
        return conditions

    def count_since(self, kind: str, since: datetime, *, email: str | None = None, ip: str | None = None) -> int:
        statement = select(func.count()).select_from(AuthAttempt).where(*self._filter(kind, since, email, ip))
        return self.session.exec(statement).one()

    def nth_oldest_since(
        self, kind: str, since: datetime, n: int, *, email: str | None = None, ip: str | None = None
    ) -> datetime | None:
        """created_at of the n-th oldest matching attempt (0-based)."""
        statement = (
            select(AuthAttempt.created_at)
            .where(*self._filter(kind, since, email, ip))
            .order_by(col(AuthAttempt.created_at))
            .offset(n)
            .limit(1)
        )
        return self.session.exec(statement).first()

    def add(self, attempt: AuthAttempt) -> None:
        self.session.add(attempt)
        self.session.flush()

    def clear(self, kind: str, *, email: str) -> None:
        self.session.execute(delete(AuthAttempt).where(col(AuthAttempt.kind) == kind, col(AuthAttempt.email) == email))
