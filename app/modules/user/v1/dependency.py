from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.user.v1.service import UserService


def get_user_service(session: Session = Depends(get_session)) -> UserService:
    return UserService(session)
