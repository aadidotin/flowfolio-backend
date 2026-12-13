from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.core.storage import Storage, get_storage
from app.modules.attachment.v1.service import AttachmentService


def get_attachment_service(
    session: Session = Depends(get_session), storage: Storage = Depends(get_storage)
) -> AttachmentService:
    return AttachmentService(session, storage)
