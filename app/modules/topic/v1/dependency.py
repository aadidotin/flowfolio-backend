from fastapi import Depends
from sqlmodel import Session

from app.core.database import get_session
from app.core.storage import Storage, get_storage
from app.modules.topic.v1.service import TopicService


def get_topic_service(session: Session = Depends(get_session), storage: Storage = Depends(get_storage)) -> TopicService:
    return TopicService(session, storage)
