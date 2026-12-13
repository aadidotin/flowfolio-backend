from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.database import SessionFactory, get_session_factory
from app.modules.auth.v1.dependency import get_auth_service
from app.modules.auth.v1.schema import (
    ConfirmSignupRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResendSignupRequest,
    SignupStarted,
    TokenResponse,
)
from app.modules.auth.v1.service import AuthService
from app.modules.email.outbox import send_soon

router = APIRouter()

Service = Annotated[AuthService, Depends(get_auth_service)]
Sessions = Annotated[SessionFactory, Depends(get_session_factory)]
THROTTLED = {429: {"description": "Too many attempts; see the Retry-After header (seconds)"}}


def client_ip(request: Request) -> str | None:
    """The client address. Behind nginx, uvicorn's --proxy-headers sets it from
    X-Forwarded-For (trusted only from --forwarded-allow-ips)."""
    return request.client.host if request.client else None


@router.post(
    "/register",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SignupStarted,
    responses={**THROTTLED, 409: {"description": "An account with this email already exists"}},
    summary="Start a sign-up: email a 6-digit code",
    description=(
        "Creates no account: it saves a pending sign-up and emails a code. Keep `signup_ticket` "
        "(only this browser gets it) and send it with the code to `POST /auth/register/confirm`, "
        "which creates the account. Signing up again with the same email updates the pending "
        "sign-up and gives a new ticket (the old one stops working)."
    ),
)
def register(
    payload: RegisterRequest, request: Request, service: Service, background: BackgroundTasks, sessions: Sessions
) -> SignupStarted:
    started = service.start_signup(payload, client_ip(request))
    send_soon(background, sessions, service.queued_emails)
    return started


@router.post(
    "/register/confirm",
    status_code=status.HTTP_201_CREATED,
    response_model=TokenResponse,
    responses={
        400: {
            "description": "`data.code`: signup_expired (sign up again), code_expired (or none) or "
            "code_spent (5 wrong tries): ask for a new code"
        },
        409: {"description": "An account with this email already exists"},
        422: {"description": "Wrong code (field `code`)"},
    },
    summary="Enter the emailed code: creates the account and signs in",
)
def confirm_signup(payload: ConfirmSignupRequest, service: Service) -> TokenResponse:
    return service.confirm_signup(payload.signup_ticket, payload.code)


@router.post(
    "/register/resend",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={**THROTTLED, 400: {"description": "`data.code`: signup_expired (sign up again)"}},
    summary="Email a new sign-up code (replaces the previous one)",
    description="At most once a minute and 5 times an hour per email.",
)
def resend_signup_code(
    payload: ResendSignupRequest, service: Service, background: BackgroundTasks, sessions: Sessions
) -> Response:
    service.resend_signup_code(payload.signup_ticket)
    send_soon(background, sessions, service.queued_emails)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/login",
    response_model=TokenResponse,
    responses=THROTTLED,
    summary="Log in (OAuth2 password form: username = email)",
)
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], request: Request, service: Service) -> TokenResponse:
    return service.login(form.username, form.password, client_ip(request))


@router.post("/refresh", response_model=TokenResponse, summary="Exchange a refresh token for new tokens")
def refresh(payload: RefreshRequest, service: Service) -> TokenResponse:
    return service.refresh(payload.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Revoke the session of a refresh token",
)
def logout(payload: LogoutRequest, service: Service) -> Response:
    service.logout(payload.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
