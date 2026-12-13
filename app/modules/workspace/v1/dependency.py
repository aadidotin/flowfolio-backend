from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.core.storage import Storage, get_storage
from app.modules.workspace.v1.service import WorkspaceService


def get_workspace_service(session: Session = Depends(get_session), storage: Storage = Depends(get_storage)) -> WorkspaceService:
    return WorkspaceService(session, storage)
