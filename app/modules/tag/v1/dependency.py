from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.tag.v1.service import TagService


def get_tag_service(session: Session = Depends(get_session)) -> TagService:
    return TagService(session)
