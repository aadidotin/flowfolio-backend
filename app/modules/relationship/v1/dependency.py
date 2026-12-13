from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.relationship.v1.service import RelationshipService


def get_relationship_service(session: Session = Depends(get_session)) -> RelationshipService:
    return RelationshipService(session)
