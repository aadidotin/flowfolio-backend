"""Copies topic subtrees, with everything attached, into a workspace.

Shared by "duplicate workspace" and "copy topics" (paste and duplicate on the
canvas). Flush only: the calling service locks, commits or rolls back. Copied
files are written before the commit; if the transaction fails, the caller
deletes `stored_keys`.

What a copy gets:
- topics: same content, layout and collapse state; new ids; timestamps "now";
- tags: the same tags within one workspace; in another workspace, its tags of
  the same name (ignoring case), created if missing with the source colour;
- notes and attachments: copied, uploaded files included (each copy gets its own
  stored file, so deleting either never breaks the other);
- relationships: only those between two copied topics.
"""

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlmodel import Session

from app.core.storage import Storage
from app.modules.attachment.model import Attachment
from app.modules.attachment.repository import AttachmentRepository
from app.modules.note.model import Note
from app.modules.note.repository import NoteRepository
from app.modules.relationship.model import Relationship
from app.modules.relationship.repository import RelationshipRepository
from app.modules.tag.model import Tag, TopicTag
from app.modules.tag.repository import TagRepository
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository

logger = logging.getLogger("app.copy")

MAX_COPY_TOPICS = 5000
MAX_TITLE_LENGTH = 200
# Copies share one "now"; a microsecond apart they still list in source order
# (notes, attachments and relationships are listed by created_at, then id).
ITEM_STAGGER = timedelta(microseconds=1)


@dataclass
class CopyResult:
    roots: list[Topic]
    topics: list[Topic]
    tag_ids_by_topic: dict[uuid.UUID, list[uuid.UUID]]
    tags_created: list[Tag]
    relationships: list[Relationship]
    notes: list[Note]
    attachments: list[Attachment]
    # Source id -> copy id, for every copied record (and source tag -> target tag).
    id_map: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    # Attachments not copied because their stored file is missing.
    skipped_attachment_ids: list[uuid.UUID] = field(default_factory=list)


def top_most(selected: Iterable[uuid.UUID], by_id: dict[uuid.UUID, Topic]) -> list[Topic]:
    """The selected topics without those whose ancestor is also selected (they
    come along with it), in selection order."""
    chosen = list(dict.fromkeys(selected))
    selected_set = set(chosen)
    roots = []
    for topic_id in chosen:
        parent_id = by_id[topic_id].parent_id
        while parent_id is not None and parent_id not in selected_set:
            parent_id = by_id[parent_id].parent_id
        if parent_id is None:
            roots.append(by_id[topic_id])
    return roots


def subtrees(roots: list[Topic], workspace_topics: Iterable[Topic]) -> list[Topic]:
    """The roots and all their descendants, parents before children (pre-order,
    siblings by sort_order)."""
    children: dict[uuid.UUID, list[Topic]] = {}
    for topic in workspace_topics:
        if topic.parent_id is not None:
            children.setdefault(topic.parent_id, []).append(topic)
    for siblings in children.values():
        siblings.sort(key=lambda t: (t.sort_order, str(t.id)))
    out: list[Topic] = []
    stack = list(reversed(roots))
    while stack:
        topic = stack.pop()
        out.append(topic)
        stack.extend(reversed(children.get(topic.id, [])))
    return out


class TopicCopier:
    def __init__(self, session: Session, storage: Storage | None) -> None:
        self.session = session
        self.storage = storage
        self.topics = TopicRepository(session)
        self.tags = TagRepository(session)
        self.notes = NoteRepository(session)
        self.attachments = AttachmentRepository(session)
        self.relationships = RelationshipRepository(session)
        # Files written so far; the caller deletes them if the transaction fails.
        self.stored_keys: list[str] = []

    def copy(
        self,
        source: list[Topic],
        roots: list[Topic],
        *,
        target_workspace_id: uuid.UUID,
        parent_id: uuid.UUID | None,
        offset: tuple[float, float] = (0.0, 0.0),
        title_suffix: str = "",
        tag_map: dict[uuid.UUID, uuid.UUID] | None = None,
        now: datetime,
        user_id: uuid.UUID,
    ) -> CopyResult:
        """Copies `source` (from `subtrees(roots, ...)`, all in one workspace).
        The copied roots go under `parent_id` and keep their source sort_order:
        the caller places them among their new siblings.

        `tag_map` maps source tags to target tags; without it, tags are matched
        (or created) by name in the target workspace. `user_id` (the person
        copying) is recorded as the copies' last editor, and the copies are
        folded for them where the originals are."""
        root_ids = {root.id for root in roots}
        source_workspace_id = source[0].workspace_id
        id_map: dict[uuid.UUID, uuid.UUID] = {topic.id: uuid.uuid4() for topic in source}
        dx, dy = offset

        topics: list[Topic] = []
        for topic in source:
            is_root = topic.id in root_ids
            topics.append(
                Topic(
                    id=id_map[topic.id],
                    workspace_id=target_workspace_id,
                    parent_id=parent_id if is_root else id_map[topic.parent_id],  # type: ignore[index]
                    title=(topic.title + title_suffix)[:MAX_TITLE_LENGTH] if is_root else topic.title,
                    description=topic.description,
                    icon=topic.icon,
                    color=topic.color,
                    sort_order=topic.sort_order,
                    position_x=topic.position_x + dx,
                    position_y=topic.position_y + dy,
                    direction=topic.direction,
                    created_at=now,
                    updated_at=now,
                    updated_by=user_id,
                )
            )
        self.topics.add_many(topics)
        folded = self.topics.collapsed_ids(user_id, [topic.id for topic in source])
        self.topics.add_collapsed(user_id, [id_map[topic_id] for topic_id in folded])

        # Tags (links keep their order).
        source_ids = [topic.id for topic in source]
        source_tag_ids = self.tags.tag_ids_by_topic(source_ids)
        tags_created: list[Tag] = []
        if tag_map is None:
            used = list(dict.fromkeys(tid for tids in source_tag_ids.values() for tid in tids))
            if source_workspace_id == target_workspace_id:
                tag_map = {tid: tid for tid in used}
            else:
                tag_map, tags_created = self._match_tags(used, source_workspace_id, target_workspace_id, now)
        tag_ids_by_topic: dict[uuid.UUID, list[uuid.UUID]] = {}
        links: list[TopicTag] = []
        for topic_id, tag_ids in source_tag_ids.items():
            new_topic_id = id_map[topic_id]
            mapped = [tag_map[tid] for tid in tag_ids]
            tag_ids_by_topic[new_topic_id] = mapped
            links.extend(
                TopicTag(
                    topic_id=new_topic_id,
                    tag_id=tag_id,
                    workspace_id=target_workspace_id,
                    position=position,
                    created_at=now,
                )
                for position, tag_id in enumerate(mapped)
            )
        self.tags.add_many(links)

        notes = []
        for i, note in enumerate(self.notes.list_for_topics(source_ids)):
            copy = Note(
                topic_id=id_map[note.topic_id],
                title=note.title,
                content=note.content,
                content_format=note.content_format,
                content_text=note.content_text,
                created_at=now + i * ITEM_STAGGER,
                updated_at=now + i * ITEM_STAGGER,
                updated_by=user_id,
            )
            id_map[note.id] = copy.id
            notes.append(copy)
        self.notes.add_many(notes)

        attachments, skipped = self._copy_attachments(source_ids, id_map, now)
        self.attachments.add_many(attachments)

        relationships = []
        for i, link in enumerate(self.relationships.list_between(source_ids)):
            copy = Relationship(
                workspace_id=target_workspace_id,
                source_topic_id=id_map[link.source_topic_id],
                target_topic_id=id_map[link.target_topic_id],
                relationship_type=link.relationship_type,
                label=link.label,
                direction=link.direction,
                line_style=link.line_style,
                color=link.color,
                created_at=now + i * ITEM_STAGGER,
                updated_at=now + i * ITEM_STAGGER,
            )
            id_map[link.id] = copy.id
            relationships.append(copy)
        self.relationships.add_many(relationships)

        copies = {topic.id: topic for topic in topics}
        roots_copied = [copies[id_map[root.id]] for root in roots]
        id_map.update(tag_map)
        return CopyResult(
            roots=roots_copied,
            topics=topics,
            tag_ids_by_topic=tag_ids_by_topic,
            tags_created=tags_created,
            relationships=relationships,
            notes=notes,
            attachments=attachments,
            id_map=id_map,
            skipped_attachment_ids=skipped,
        )

    def _match_tags(
        self, tag_ids: list[uuid.UUID], source_workspace_id: uuid.UUID, target_workspace_id: uuid.UUID, now: datetime
    ) -> tuple[dict[uuid.UUID, uuid.UUID], list[Tag]]:
        """Maps source tags to the target workspace's tags of the same name,
        creating missing ones with the source colour."""
        source_tags = self.tags.get_many_in_workspace(tag_ids, source_workspace_id)
        mapping: dict[uuid.UUID, uuid.UUID] = {}
        created: list[Tag] = []
        for tag_id in tag_ids:
            source_tag = source_tags[tag_id]
            existing = self.tags.find_by_name(target_workspace_id, source_tag.name)
            if existing is None:
                tag = Tag(
                    workspace_id=target_workspace_id,
                    name=source_tag.name,
                    color=source_tag.color,
                    created_at=now,
                    updated_at=now,
                )
                if self.tags.add_unless_taken(tag):
                    created.append(tag)
                    existing = tag
                else:
                    # A concurrent request created the name first: use theirs.
                    existing = self.tags.find_by_name(target_workspace_id, source_tag.name)
                    if existing is None:
                        raise RuntimeError(f"Tag {source_tag.name!r} could not be created or found")
            mapping[tag_id] = existing.id
        return mapping, created

    def _copy_attachments(
        self, source_ids: list[uuid.UUID], id_map: dict[uuid.UUID, uuid.UUID], now: datetime
    ) -> tuple[list[Attachment], list[uuid.UUID]]:
        copies: list[Attachment] = []
        skipped: list[uuid.UUID] = []
        for attachment in self.attachments.list_for_topics(source_ids):
            storage_key = None
            if attachment.storage_key is not None:
                if self.storage is None:
                    raise RuntimeError("Copying uploaded files needs a storage backend")
                storage_key = f"attachments/{uuid.uuid4().hex}"
                try:
                    self.storage.copy(attachment.storage_key, storage_key)
                except FileNotFoundError:
                    logger.warning("Stored file %s of attachment %s is missing; not copied",
                                   attachment.storage_key, attachment.id)
                    skipped.append(attachment.id)
                    continue
                self.stored_keys.append(storage_key)
            stamp = now + len(copies) * ITEM_STAGGER
            copy = Attachment(
                topic_id=id_map[attachment.topic_id],
                kind=attachment.kind,
                title=attachment.title,
                value=attachment.value,
                file_name=attachment.file_name,
                content_type=attachment.content_type,
                size_bytes=attachment.size_bytes,
                storage_key=storage_key,
                created_at=stamp,
                updated_at=stamp,
            )
            id_map[attachment.id] = copy.id
            copies.append(copy)
        return copies, skipped
