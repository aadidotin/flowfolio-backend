from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.search.v1.service import SearchService


def get_search_service(session: Session = Depends(get_session)) -> SearchService:
    return SearchService(session)
