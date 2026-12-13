"""Attachment business rules.

- Every attachment change edits its topic (topic and workspace updated_at).
- Uploads: checked (owner, size, type) and written to storage first; the row
  is then inserted under the workspace lock that topic deletes also take, so a
  file is never left behind by an upload racing a delete. If the database step
  fails the stored file is removed again.
- Stored files are deleted only after the database change is committed.
"""

import logging
import uuid
from datetime import datetime
from typing import BinaryIO, Literal

from sqlmodel import Session

from app.core.config import settings
from app.core.models import utcnow
from app.core.storage import Storage
from app.exceptions import NotFoundError, PayloadTooLargeError, UnprocessableError, UnsupportedMediaTypeError
from app.modules.attachment.files import (
    ALLOWED_DESCRIPTION,
    IMAGE_TYPES,
    UnsupportedFile,
    clean_file_name,
    detect_content_type,
)
from app.modules.attachment.model import Attachment
from app.modules.attachment.repository import AttachmentRepository
from app.modules.live.events import ATTACHMENT_DELETED, ATTACHMENT_UPSERTED, publish
from app.modules.member.access import Role, require
from app.modules.attachment.v1.schema import (
    AttachmentCreate,
    AttachmentList,
    AttachmentRead,
    AttachmentUpdate,
    check_value,
)
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository
from app.modules.user.model import User
from app.modules.workspace.model import Workspace
from app.modules.workspace.repository import WorkspaceRepository

logger = logging.getLogger("app.attachments")


class AttachmentService:
    def __init__(self, session: Session, storage: Storage) -> None:
        self.session = session
        self.storage = storage
        self.attachments = AttachmentRepository(session)
        self.topics = TopicRepository(session)
        self.workspaces = WorkspaceRepository(session)

    def list_for_topic(self, user: User, topic_id: uuid.UUID) -> AttachmentList:
        topic = self._get_topic(user, topic_id, Role.viewer)
        items = self.attachments.list_for_topic(topic.id)
        return AttachmentList(items=[AttachmentRead.from_model(a) for a in items], total=len(items))

    def get(self, user: User, attachment_id: uuid.UUID) -> AttachmentRead:
        return AttachmentRead.from_model(self._get_attachment(user, attachment_id, Role.viewer))

    def create(self, user: User, topic_id: uuid.UUID, data: AttachmentCreate) -> AttachmentRead:
        topic = self._get_topic(user, topic_id, Role.editor)
        now = utcnow()
        attachment = Attachment(
            topic_id=topic.id, kind=data.kind, title=data.title, value=data.value, created_at=now, updated_at=now
        )
        try:
            self.attachments.add(attachment)
            self._touch(user, topic, now)
            result = self._publish_added(user, topic, attachment)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def upload(
        self,
        user: User,
        topic_id: uuid.UUID,
        source: BinaryIO,
        raw_file_name: str | None,
        title: str | None,
        kind: Literal["image", "file"] | None,
    ) -> AttachmentRead:
        topic = self._get_topic(user, topic_id, Role.editor)
        source.seek(0, 2)
        size = source.tell()
        source.seek(0)
        if size > settings.MAX_UPLOAD_BYTES:
            raise PayloadTooLargeError(f"Files can be at most {settings.MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        file_name = clean_file_name(raw_file_name)
        try:
            content_type = detect_content_type(source, file_name)
        except UnsupportedFile:
            raise UnsupportedMediaTypeError(f"Unsupported file type. Allowed: {ALLOWED_DESCRIPTION}") from None
        is_image = content_type in IMAGE_TYPES
        if kind == "image" and not is_image:
            raise UnprocessableError.for_field("file", "Not a supported image (PNG, JPEG, GIF or WebP)")
        kind = kind or ("image" if is_image else "file")

        key = f"attachments/{uuid.uuid4().hex}"
        self.storage.write(key, source)
        try:
            # Serialise with topic/workspace deletes (see module docstring); the
            # caller may also have lost access while the file was being stored.
            found = self.workspaces.get_accessible(topic.workspace_id, user.id, for_update=True)
            topic_now = self.topics.get_in_workspace(topic.id, topic.workspace_id) if found else None
            if found is None or topic_now is None:
                raise NotFoundError("Topic not found")
            require(found, Role.editor, "Topic")
            now = utcnow()
            attachment = Attachment(
                topic_id=topic.id,
                kind=kind,
                title=(title.strip() if title else "")[:200] or file_name[:200],
                file_name=file_name,
                content_type=content_type,
                size_bytes=size,
                storage_key=key,
                created_at=now,
                updated_at=now,
            )
            self.attachments.add(attachment)
            self._touch(user, topic_now, now)
            result = self._publish_added(user, topic_now, attachment)
            self.session.commit()
        except Exception:
            self.session.rollback()
            self.storage.delete_quietly([key])
            raise
        return result

    def update(self, user: User, attachment_id: uuid.UUID, data: AttachmentUpdate) -> AttachmentRead:
        attachment = self._get_attachment(user, attachment_id, Role.editor)
        changes = data.model_dump(exclude_unset=True)
        if "value" in changes:
            if attachment.storage_key is not None:
                raise UnprocessableError.for_field("value", "An uploaded file has no value to change")
            try:
                changes["value"] = check_value(attachment.kind, changes["value"])
            except ValueError as exc:
                raise UnprocessableError.for_field("value", str(exc)) from None
        changes = {field: value for field, value in changes.items() if getattr(attachment, field) != value}
        if not changes:
            return AttachmentRead.from_model(attachment)
        try:
            now = utcnow()
            for field, value in changes.items():
                setattr(attachment, field, value)
            attachment.updated_at = now
            self.attachments.save(attachment)
            topic = self._get_topic(user, attachment.topic_id, Role.editor)
            self._touch(user, topic, now)
            publish(
                self.session, topic.workspace_id, ATTACHMENT_UPSERTED, AttachmentRead.from_model(attachment), actor=user.id
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(attachment)
        return AttachmentRead.from_model(attachment)

    def delete(self, user: User, attachment_id: uuid.UUID) -> None:
        attachment = self._get_attachment(user, attachment_id, Role.editor)
        key = attachment.storage_key
        try:
            topic = self._get_topic(user, attachment.topic_id, Role.editor)
            deleted = {"id": str(attachment.id), "topic_id": str(attachment.topic_id)}
            self.attachments.delete(attachment)
            self._touch(user, topic, utcnow())
            publish(self.session, topic.workspace_id, ATTACHMENT_DELETED, deleted, actor=user.id)
            self._publish_topic(user, topic)  # attachment count
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        if key:
            self.storage.delete_quietly([key])

    def open_file(self, user: User, attachment_id: uuid.UUID) -> tuple[Attachment, BinaryIO]:
        attachment = self._get_attachment(user, attachment_id, Role.viewer)
        if attachment.storage_key is None:
            raise NotFoundError("This attachment has no uploaded file")
        try:
            return attachment, self.storage.open(attachment.storage_key)
        except FileNotFoundError:
            logger.error("Stored file %s of attachment %s is missing", attachment.storage_key, attachment.id)
            raise NotFoundError("File not found") from None

    # --- Helpers ---------------------------------------------------------------------------------

    def _get_attachment(self, user: User, attachment_id: uuid.UUID, needed: Role) -> Attachment:
        return require(self.attachments.get_accessible(attachment_id, user.id), needed, "Attachment")

    def _get_topic(self, user: User, topic_id: uuid.UUID, needed: Role) -> Topic:
        return require(self.topics.get_accessible(topic_id, user.id), needed, "Topic")

    def _publish_added(self, user: User, topic: Topic, attachment: Attachment) -> AttachmentRead:
        result = AttachmentRead.from_model(attachment)
        publish(self.session, topic.workspace_id, ATTACHMENT_UPSERTED, result, actor=user.id)
        self._publish_topic(user, topic)  # attachment count
        return result

    def _publish_topic(self, user: User, topic: Topic) -> None:
        from app.modules.topic.v1.service import publish_topics  # the topic service imports attachment modules

        publish_topics(self.session, topic.workspace_id, [topic], user.id)

    def _touch(self, user: User, topic: Topic, now: datetime) -> None:
        """An attachment change edits its topic, and so its workspace."""
        topic.updated_at = now
        topic.updated_by = user.id
        self.topics.save(topic)
        workspace = self.session.get(Workspace, topic.workspace_id)
        if workspace is not None:
            workspace.updated_at = now
            self.workspaces.save(workspace)
