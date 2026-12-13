from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.member.v1.service import MemberService


def get_member_service(session: Session = Depends(get_session)) -> MemberService:
    return MemberService(session)
