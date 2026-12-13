"""Writes a template's content into a workspace (flush only; the caller commits).

Used when a workspace is created from a template and when a new account's
sample workspaces are seeded. Mirrors the web-UI's `instantiateTemplate`:
tidy-tree positions, tag colours rotating through the palette in order of first
use, "related" links without arrows, dashed lines.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlmodel import Session

from app.modules.attachment.model import Attachment
from app.modules.attachment.repository import AttachmentRepository
from app.modules.note.content import extract_text
from app.modules.note.model import Note
from app.modules.note.repository import NoteRepository
from app.modules.relationship.model import Relationship
from app.modules.relationship.repository import RelationshipRepository
from app.modules.tag.model import Tag, TopicTag
from app.modules.tag.repository import TagRepository
from app.modules.tag.v1.service import TAG_COLORS
from app.modules.template.catalog import TemplateNode, WorkspaceTemplate
from app.modules.topic.layout import LayoutItem, layout_tree
from app.modules.topic.model import Topic
from app.modules.topic.repository import TopicRepository

# The web-UI staggers template topics a minute apart so "recently modified"
# ordering is stable; notes and links of one topic are a microsecond apart so
# they list in template order.
TOPIC_STAGGER = timedelta(minutes=1)
ITEM_STAGGER = timedelta(microseconds=1)


@dataclass(frozen=True)
class TemplateLayout:
    """Keyed by id(node): each node's parent node, sibling index and canvas position."""

    parents: dict[int, TemplateNode | None]
    orders: dict[int, int]
    positions: dict[int, tuple[float, float]]


def template_layout(template: WorkspaceTemplate) -> TemplateLayout:
    parents: dict[int, TemplateNode | None] = {id(root): None for root in template.roots}
    orders: dict[int, int] = {id(root): i for i, root in enumerate(template.roots)}
    for node in template.nodes:
        for i, child in enumerate(node.children):
            parents[id(child)] = node
            orders[id(child)] = i
    positions = layout_tree(
        LayoutItem(id(node), id(parent) if (parent := parents[id(node)]) is not None else None, orders[id(node)])
        for node in template.nodes
    )
    return TemplateLayout(parents, orders, positions)  # type: ignore[arg-type]


def build_template(
    session: Session, workspace_id: uuid.UUID, template: WorkspaceTemplate, now: datetime, *, user_id: uuid.UUID
) -> list[Topic]:
    """Adds the template's topics, tags, notes, links and relationships to the
    workspace, recording `user_id` as their creator (last editor). Topics start
    unfolded. Returns the new top-level topics in order."""
    topics: list[Topic] = []
    by_node: dict[int, Topic] = {}  # id(template node) -> topic
    roots: list[Topic] = []
    tags: dict[str, Tag] = {}  # by lower-case name
    links: list[TopicTag] = []
    notes: list[Note] = []
    attachments: list[Attachment] = []
    layout = template_layout(template)
    parents, orders, positions = layout.parents, layout.orders, layout.positions

    for tick, node in enumerate(template.nodes):
        stamp = now - tick * TOPIC_STAGGER
        parent = parents[id(node)]
        x, y = positions[id(node)]
        topic = Topic(
            workspace_id=workspace_id,
            parent_id=by_node[id(parent)].id if parent else None,
            title=node.title,
            description=node.description,
            icon=node.icon,
            color=node.color,
            sort_order=orders[id(node)],
            position_x=x,
            position_y=y,
            created_at=stamp,
            updated_at=stamp,
            updated_by=user_id,
        )
        by_node[id(node)] = topic
        topics.append(topic)
        if parent is None:
            roots.append(topic)

        for position, name in enumerate(node.tags):
            tag = tags.get(name.lower())
            if tag is None:
                tag = Tag(
                    workspace_id=workspace_id,
                    name=name,
                    color=TAG_COLORS[len(tags) % len(TAG_COLORS)],
                    created_at=now,
                    updated_at=now,
                )
                tags[name.lower()] = tag
            links.append(
                TopicTag(topic_id=topic.id, tag_id=tag.id, workspace_id=workspace_id, position=position, created_at=now)
            )
        for i, note in enumerate(node.notes):
            notes.append(
                Note(
                    topic_id=topic.id,
                    title=note.title,
                    content=note.content,
                    content_text=extract_text(note.content),
                    created_at=stamp + i * ITEM_STAGGER,
                    updated_at=stamp + i * ITEM_STAGGER,
                    updated_by=user_id,
                )
            )
        for i, link in enumerate(node.links):
            attachments.append(
                Attachment(
                    topic_id=topic.id,
                    kind="link",
                    title=link.title,
                    value=link.url,
                    created_at=stamp + i * ITEM_STAGGER,
                    updated_at=stamp + i * ITEM_STAGGER,
                )
            )

    by_title = {topic.title: topic for topic in topics}
    relationships = [
        Relationship(
            workspace_id=workspace_id,
            source_topic_id=by_title[relation.source].id,
            target_topic_id=by_title[relation.target].id,
            relationship_type=relation.type,
            label=relation.label,
            direction=relation.direction,
            line_style="dashed",
            created_at=now + i * ITEM_STAGGER,
            updated_at=now + i * ITEM_STAGGER,
        )
        for i, relation in enumerate(template.relations)
    ]

    # Parents before children (pre-order), tags before their links, topics before
    # everything that refers to them.
    TopicRepository(session).add_many(topics)
    tag_repository = TagRepository(session)
    tag_repository.add_many(list(tags.values()))
    tag_repository.add_many(links)
    NoteRepository(session).add_many(notes)
    AttachmentRepository(session).add_many(attachments)
    RelationshipRepository(session).add_many(relationships)
    return roots
