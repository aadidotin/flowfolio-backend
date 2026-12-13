from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlmodel import Session

from app.core.database import get_session
from app.exceptions import UnauthorizedError
from app.modules.auth.v1.service import AuthService
from app.modules.user.model import User

# auto_error=False: a missing token goes through our UnauthorizedError (uniform body).
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


def get_auth_service(session: Session = Depends(get_session)) -> AuthService:
    return AuthService(session)


def get_current_user(
    request: Request,
    token: Annotated[str | None, Depends(oauth2_scheme)],
    service: Annotated[AuthService, Depends(get_auth_service)],
) -> User:
    """Resolves the bearer access token to an active user with a live session.
    Reused by every protected endpoint."""
    if not token:
        raise UnauthorizedError()
    user = service.get_user_for_access_token(token)
    request.state.user_id = user.id  # for the access log
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
