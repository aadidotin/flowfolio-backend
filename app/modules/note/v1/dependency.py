from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.modules.note.v1.service import NoteService


def get_note_service(session: Session = Depends(get_session)) -> NoteService:
    return NoteService(session)
