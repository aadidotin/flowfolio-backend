import math
import uuid
from datetime import datetime, timedelta
from typing import Any, NoReturn

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.models import utcnow
from app.core.security import (
    InvalidTokenError,
    burn_password_check,
    code_matches,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_code,
    hash_password,
    hash_token,
    new_code,
    new_url_token,
    verify_password,
)
from app.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    TooManyRequestsError,
    UnauthorizedError,
    UnprocessableError,
)
from app.modules.auth.model import AuthAttempt, AuthSession, PendingSignup, RefreshToken
from app.modules.auth.repository import AttemptRepository, AuthRepository
from app.modules.auth.v1.schema import RegisterRequest, SignupStarted, TokenResponse
from app.modules.email.messages import verification_code_email
from app.modules.email.outbox import queue_email
from app.modules.template.samples import add_sample_workspaces
from app.modules.user.model import User
from app.modules.user.repository import UserRepository
from app.modules.user.v1.schema import normalise_email

INVALID_CREDENTIALS = "Incorrect email or password"
INVALID_TOKEN = "Invalid or expired token"
INVALID_REFRESH_TOKEN = "Invalid or expired refresh token"
LOGIN_FAILURE = "login_failure"
REGISTER = "register"
EMAIL_CODE = "email_code"

# Email confirmation (docs/Collaboration_Design.md §7.3)
MAX_CODE_ATTEMPTS = 5  # wrong tries before a code is spent
CODE_RESEND_INTERVAL = timedelta(seconds=60)
MAX_CODES_PER_HOUR = 5
SIGNUP_EXPIRED = "signup_expired"
SIGNUP_EXPIRED_MESSAGE = "This sign-up has expired. Please sign up again."
SIGNUP_PENDING = "signup_pending"
ACCOUNT_EXISTS = "An account with this email already exists"


class AuthService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.auth = AuthRepository(session)
        self.attempts = AttemptRepository(session)
        # Outbox messages queued by this request; the router sends them after the response.
        self.queued_emails: list[uuid.UUID] = []

    # --- Registration and login ---------------------------------------------------

    # --- Sign-up: the account exists only once the emailed code is entered -------------

    def start_signup(self, data: RegisterRequest, client_ip: str | None = None) -> SignupStarted:
        """Saves a pending sign-up (or updates the email's one in place) and emails
        a code. Returns a new ticket: an earlier one for this email stops working.
        Anyone may sign up again with an address, so its owner can't be blocked;
        the cost (an accepted risk) is that after MAX_CODES_PER_HOUR codes no new
        one goes out for the hour, though the last one sent keeps working."""
        self._limit_registrations(data.email, client_ip)
        try:
            # Sign-ups of one email run one after another (the row and the code budget).
            self.attempts.lock(f"{EMAIL_CODE}:{data.email}")
            if self.users.get_by_email(data.email) is not None:
                raise ConflictError(ACCOUNT_EXISTS)
            now = utcnow()
            pending = self._pending_by(col(PendingSignup.email) == data.email)
            if pending is None:
                pending = PendingSignup(
                    email=data.email, full_name="", password_hash="", ticket_hash="", code_hash="",
                    code_expires_at=now, code_sent_at=now - CODE_RESEND_INTERVAL, expires_at=now,
                )  # fmt: skip
            ticket = new_url_token()
            pending.full_name = data.full_name
            pending.password_hash = hash_password(data.password)
            pending.ticket_hash = hash_token(ticket)
            pending.expires_at = now + timedelta(hours=settings.PENDING_SIGNUP_HOURS)
            self.session.add(pending)
            self.session.flush()
            # Over the hour's budget: no new code, the one already sent stays valid.
            self._send_signup_code(pending)
            resend_in = self._resend_in(pending)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return SignupStarted(signup_ticket=ticket, email=data.email, resend_in=resend_in)

    def confirm_signup(self, ticket: str, code: str) -> TokenResponse:
        """The right code creates the account (confirmed), signs in, and removes
        the pending sign-up, all at once. Two confirms of one ticket at once: the
        second waits on the row lock, then finds it gone (signup_expired)."""
        try:
            pending = self._pending_by(col(PendingSignup.ticket_hash) == hash_token(ticket))
            now = utcnow()
            if pending is None or pending.expires_at <= now:
                raise BadRequestError(SIGNUP_EXPIRED_MESSAGE, data={"code": SIGNUP_EXPIRED})
            self._check_code(pending, code, now)
            if self.users.get_by_email(pending.email) is not None:
                # Another sign-up finished first: nothing to confirm any more.
                self.session.delete(pending)
                self.session.commit()
                raise ConflictError(ACCOUNT_EXISTS)
            user = User(
                email=pending.email,
                full_name=pending.full_name,
                password_hash=pending.password_hash,
                email_verified_at=now,
            )
            self.users.add(user)
            if settings.SAMPLE_DATA_ON_REGISTER:
                add_sample_workspaces(self.session, user.id, now)
            self.session.delete(pending)
            auth_session = self.auth.add_session(AuthSession(user_id=user.id))
            tokens = self._issue_tokens(user.id, auth_session.id)
            self.session.commit()
        except IntegrityError as exc:
            # The account was created concurrently by another sign-up of this email.
            self.session.rollback()
            raise ConflictError(ACCOUNT_EXISTS) from exc
        except Exception:
            self.session.rollback()
            raise
        return tokens

    def resend_signup_code(self, ticket: str) -> None:
        """A new code (replacing the last): at most once a minute and
        MAX_CODES_PER_HOUR an hour. Keeps the pending sign-up for another
        PENDING_SIGNUP_HOURS."""
        try:
            found = self._pending_by(col(PendingSignup.ticket_hash) == hash_token(ticket), lock=False)
            if found is None or found.expires_at <= utcnow():
                raise BadRequestError(SIGNUP_EXPIRED_MESSAGE, data={"code": SIGNUP_EXPIRED})
            self.attempts.lock(f"{EMAIL_CODE}:{found.email}")
            pending = self._pending_by(col(PendingSignup.ticket_hash) == hash_token(ticket))
            now = utcnow()
            if pending is None:
                raise BadRequestError(SIGNUP_EXPIRED_MESSAGE, data={"code": SIGNUP_EXPIRED})
            if pending.code_sent_at + CODE_RESEND_INTERVAL > now:
                wait = math.ceil((pending.code_sent_at + CODE_RESEND_INTERVAL - now).total_seconds())
                raise TooManyRequestsError(wait, "Please wait a moment before asking for another code.")
            if not self._send_signup_code(pending):
                self._check_limit(EMAIL_CODE, MAX_CODES_PER_HOUR, timedelta(hours=1), email=pending.email)
            pending.expires_at = now + timedelta(hours=settings.PENDING_SIGNUP_HOURS)
            self.session.add(pending)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def _pending_by(self, condition: Any, *, lock: bool = True) -> PendingSignup | None:
        statement = select(PendingSignup).where(condition).execution_options(populate_existing=True)
        if lock:
            statement = statement.with_for_update()
        return self.session.exec(statement).first()

    def _check_code(self, pending: PendingSignup, code: str, now: datetime) -> None:
        """Raises unless `code` is the pending sign-up's current, unexpired code.
        A wrong try is counted (and committed) before raising."""
        if pending.code_expires_at <= now:
            raise BadRequestError("This code has expired. Ask for a new one.", data={"code": "code_expired"})
        if pending.attempts >= MAX_CODE_ATTEMPTS:
            raise BadRequestError("Too many wrong tries. Ask for a new code.", data={"code": "code_spent"})
        if code_matches(pending.id, code, pending.code_hash):
            return
        pending.attempts += 1
        self.session.add(pending)
        self.session.commit()
        if pending.attempts >= MAX_CODE_ATTEMPTS:
            raise BadRequestError("Too many wrong tries. Ask for a new code.", data={"code": "code_spent"})
        raise UnprocessableError.for_field("code", "That code isn't right")

    def _send_signup_code(self, pending: PendingSignup) -> bool:
        """A new code for the pending sign-up, emailed, unless the address already
        got MAX_CODES_PER_HOUR codes this hour. Caller commits."""
        since = utcnow() - timedelta(hours=1)
        if self.attempts.count_since(EMAIL_CODE, since, email=pending.email) >= MAX_CODES_PER_HOUR:
            return False
        code = new_code()
        minutes = settings.EMAIL_CODE_EXPIRE_MINUTES
        now = utcnow()
        pending.code_hash = hash_code(pending.id, code)
        pending.code_expires_at = now + timedelta(minutes=minutes)
        pending.attempts = 0
        pending.code_sent_at = now
        self.session.add(pending)
        self.attempts.add(AuthAttempt(kind=EMAIL_CODE, email=pending.email))
        self.queued_emails.append(queue_email(self.session, verification_code_email(pending.email, code, minutes)))
        return True

    def _resend_in(self, pending: PendingSignup) -> int:
        """Seconds until another code may be asked for: the minute after the last
        one, or until the hour's code budget frees up when it's used."""
        now = utcnow()
        wait = math.ceil((pending.code_sent_at + CODE_RESEND_INTERVAL - now).total_seconds())
        hour = timedelta(hours=1)
        count = self.attempts.count_since(EMAIL_CODE, now - hour, email=pending.email)
        if count >= MAX_CODES_PER_HOUR:
            freeing = self.attempts.nth_oldest_since(EMAIL_CODE, now - hour, count - MAX_CODES_PER_HOUR, email=pending.email)
            wait = max(wait, math.ceil(((freeing or now) + hour - now).total_seconds()))
        return max(0, wait)

    def _offer_pending_signup(self, email: str, password: str) -> bool:
        """Signing in to an email that has no account: if it has a pending sign-up
        and the password is its password, answer 403 signup_pending with a new
        ticket (the code screen continues from there). Returns whether a pending
        sign-up was checked (its password hash was computed either way)."""
        pending = self._pending_by(col(PendingSignup.email) == email)
        if pending is None or pending.expires_at <= utcnow():
            return False
        valid, _ = verify_password(password, pending.password_hash)
        if not valid:
            return True
        ticket = new_url_token()
        pending.ticket_hash = hash_token(ticket)
        self.session.add(pending)
        resend_in = self._resend_in(pending)
        self.session.commit()
        raise ForbiddenError(
            "Finish signing up: enter the code we sent to your email",
            data={"code": SIGNUP_PENDING, "signup_ticket": ticket, "email": email, "resend_in": resend_in},
        )

    def _limit_registrations(self, email: str, client_ip: str | None) -> None:
        if not client_ip:
            return
        # Every attempt counts (also 409s), which slows down probing for registered emails.
        try:
            self._check_limit(REGISTER, settings.REGISTER_MAX_PER_IP_PER_HOUR, timedelta(hours=1), ip=client_ip)
            self.attempts.add(AuthAttempt(kind=REGISTER, ip=client_ip, email=email))
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def login(self, email: str, password: str, client_ip: str | None = None) -> TokenResponse:
        """Too many recent failures for the email or the client address: 429,
        checked before the password (so it reveals nothing about it)."""
        email = normalise_email(email)
        window = timedelta(minutes=settings.LOGIN_FAILURE_WINDOW_MINUTES)
        try:
            # Attempts for one email run one after another, so parallel guesses cannot overshoot the limit.
            self.attempts.lock(f"login:{email}")
            self._check_limit(LOGIN_FAILURE, settings.LOGIN_MAX_FAILURES_PER_EMAIL, window, email=email)
            if client_ip:
                self._check_limit(LOGIN_FAILURE, settings.LOGIN_MAX_FAILURES_PER_IP, window, ip=client_ip)
        except Exception:
            self.session.rollback()
            raise
        user = self.users.get_by_email(email)
        if user is None:
            try:
                checked = self._offer_pending_signup(email, password)
            except ForbiddenError:
                raise
            except Exception:
                self.session.rollback()
                raise
            if not checked:
                burn_password_check(password)
            self._record_login_failure(email, client_ip)
        assert user is not None
        valid, new_hash = verify_password(password, user.password_hash)
        if not valid:
            self._record_login_failure(email, client_ip)
        # Checked after the password, so account status is not revealed to guessers.
        if not user.is_active:
            raise ForbiddenError("This account is disabled")
        try:
            self.attempts.clear(LOGIN_FAILURE, email=email)
            if new_hash:
                user.password_hash = new_hash
            auth_session = self.auth.add_session(AuthSession(user_id=user.id))
            tokens = self._issue_tokens(user.id, auth_session.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return tokens

    def _record_login_failure(self, email: str, client_ip: str | None) -> NoReturn:
        try:
            self.attempts.add(AuthAttempt(kind=LOGIN_FAILURE, email=email, ip=client_ip))
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        raise UnauthorizedError(INVALID_CREDENTIALS)

    def _check_limit(
        self, kind: str, maximum: int, window: timedelta, *, email: str | None = None, ip: str | None = None
    ) -> None:
        now = utcnow()
        since = now - window
        count = self.attempts.count_since(kind, since, email=email, ip=ip)
        if count < maximum:
            return
        # Allowed again once enough attempts have left the window.
        freeing = self.attempts.nth_oldest_since(kind, since, count - maximum, email=email, ip=ip)
        retry_after = math.ceil(((freeing or now) + window - now).total_seconds())
        raise TooManyRequestsError(retry_after)

    # --- Refresh and logout ---------------------------------------------------------

    def refresh(self, refresh_token: str) -> TokenResponse:
        try:
            claims = decode_token(refresh_token, "refresh")
        except InvalidTokenError as exc:
            raise UnauthorizedError(INVALID_REFRESH_TOKEN) from exc

        found = self.auth.get_refresh_token_for_update(hash_token(refresh_token))
        if found is None:
            raise UnauthorizedError(INVALID_REFRESH_TOKEN)
        token, auth_session = found
        if auth_session.revoked_at is not None:
            raise UnauthorizedError(INVALID_REFRESH_TOKEN)

        now = utcnow()
        if token.used_at is not None:
            # A rotated-out token came back: it was copied. Revoke the whole session
            # so both the legitimate client and whoever holds the copy are logged out.
            self._revoke(auth_session, "refresh_token_reuse")
            raise UnauthorizedError(INVALID_REFRESH_TOKEN)
        if token.expires_at <= now:
            raise UnauthorizedError(INVALID_REFRESH_TOKEN)

        user = self.users.get_by_id(claims.user_id)
        if user is None or user.id != auth_session.user_id or not user.is_active:
            raise UnauthorizedError(INVALID_REFRESH_TOKEN)

        try:
            token.used_at = now
            self.auth.save(token)
            tokens = self._issue_tokens(user.id, auth_session.id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return tokens

    def logout(self, refresh_token: str) -> None:
        """Revokes the refresh token's session. Idempotent: unknown, expired or
        already-revoked tokens are accepted silently."""
        try:
            decode_token(refresh_token, "refresh")
        except InvalidTokenError:
            return
        found = self.auth.get_refresh_token_for_update(hash_token(refresh_token))
        if found is None:
            return
        _, auth_session = found
        if auth_session.revoked_at is None:
            self._revoke(auth_session, "logout")

    # --- Access-token resolution ------------------------------------------------------

    def get_user_for_access_token(self, access_token: str) -> User:
        """The user of a valid access token with a live session. (Every account
        has confirmed its email: it is created only once the code is entered.)"""
        try:
            claims = decode_token(access_token, "access")
        except InvalidTokenError as exc:
            raise UnauthorizedError(INVALID_TOKEN) from exc
        user = self.auth.get_active_session_user(claims.session_id, claims.user_id)
        if user is None:
            raise UnauthorizedError(INVALID_TOKEN)
        return user

    # --- Helpers --------------------------------------------------------------------------

    def _issue_tokens(self, user_id: uuid.UUID, session_id: uuid.UUID) -> TokenResponse:
        """Creates an access token and a persisted refresh token. Caller commits."""
        now = utcnow()
        token_id = uuid.uuid4()
        refresh_token, refresh_expires_at = create_refresh_token(user_id, session_id, token_id)
        self.auth.add_refresh_token(
            RefreshToken(
                id=token_id,
                session_id=session_id,
                token_hash=hash_token(refresh_token),
                expires_at=refresh_expires_at,
            )
        )
        access_token, access_expires_at = create_access_token(user_id, session_id)
        return TokenResponse(
            access_token=access_token,
            expires_in=int((access_expires_at - now).total_seconds()),
            refresh_token=refresh_token,
            refresh_token_expires_in=int((refresh_expires_at - now).total_seconds()),
        )

    def _revoke(self, auth_session: AuthSession, reason: str) -> None:
        try:
            auth_session.revoked_at = utcnow()
            auth_session.revoke_reason = reason
            self.auth.save(auth_session)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
