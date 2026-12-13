"""The workspace template catalogue.

Each template is a JSON file in `data/`, ported from the web-UI's
`src/domain/templates.ts` (notes converted from HTML to TipTap JSON). Files are
validated when this module is imported, so a broken template stops the app
from starting instead of failing for a user later.

Topics are referenced by title in `relations` (titles are unique within a
template), which keeps the files readable.
"""

import json
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.modules.attachment.v1.schema import check_value
from app.modules.note.content import validate_document
from app.modules.relationship.v1.schema import RelationshipType
from app.modules.tag.v1.schema import TagName
from app.modules.workspace.v1.schema import ColorToken

DATA_DIR = Path(__file__).parent / "data"

# Shown on the Templates page, in this order.
LISTED_TEMPLATE_IDS = (
    "programming",
    "study-notes",
    "software-architecture",
    "project-planning",
    "research-mapping",
    "business-strategy",
    "pkm",
)
# Only used to seed new accounts; not offered on the Templates page.
GUIDE_TEMPLATE_ID = "getting-started"

TemplateId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Icon = Annotated[str, StringConstraints(min_length=1, max_length=32)]


class TemplateNote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Annotated[str, StringConstraints(max_length=200)]
    content: dict[str, Any]

    @field_validator("content")
    @classmethod
    def _valid_document(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_document(value)


class TemplateLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Annotated[str, StringConstraints(max_length=200)]
    url: str

    @field_validator("url")
    @classmethod
    def _web_url(cls, value: str) -> str:
        return check_value("link", value)


class TemplateNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Title
    description: Annotated[str, StringConstraints(max_length=5000)] = ""
    icon: Icon | None = None
    color: ColorToken | None = None
    tags: list[TagName] = Field(default_factory=list, max_length=100)
    notes: list[TemplateNote] = Field(default_factory=list)
    links: list[TemplateLink] = Field(default_factory=list)
    children: list["TemplateNode"] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _unique_tags(cls, tags: list[str]) -> list[str]:
        lowered = [tag.lower() for tag in tags]
        if len(set(lowered)) != len(lowered):
            raise ValueError("A topic's tags must be unique (ignoring case)")
        return tags


class TemplateRelation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    source: Title = Field(alias="from")
    target: Title = Field(alias="to")
    type: RelationshipType
    label: Annotated[str, StringConstraints(max_length=100)] = ""

    @property
    def direction(self) -> str:
        # As the web-UI: "related" links have no arrow, every other type points forward.
        return "none" if self.type == "related" else "forward"


class WorkspaceTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TemplateId
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    description: Annotated[str, StringConstraints(max_length=1000)]
    icon: Icon
    color: ColorToken
    category: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    roots: list[TemplateNode] = Field(min_length=1)
    relations: list[TemplateRelation] = Field(default_factory=list)

    @cached_property
    def nodes(self) -> list[TemplateNode]:
        """Every topic, parents before children, siblings in order (pre-order)."""
        out: list[TemplateNode] = []
        stack = list(reversed(self.roots))
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(reversed(node.children))
        return out

    @model_validator(mode="after")
    def _consistent(self) -> "WorkspaceTemplate":
        titles = [node.title for node in self.nodes]
        duplicates = sorted({t for t in titles if titles.count(t) > 1})
        if duplicates:
            raise ValueError(f"Topic titles must be unique within a template: {duplicates}")
        known = set(titles)
        pairs: set[tuple[frozenset[str], str]] = set()
        for relation in self.relations:
            for end in (relation.source, relation.target):
                if end not in known:
                    raise ValueError(f"Relation refers to an unknown topic: {end!r}")
            if relation.source == relation.target:
                raise ValueError(f"Relation links {relation.source!r} to itself")
            pair = (frozenset((relation.source, relation.target)), relation.type)
            if pair in pairs:
                raise ValueError(f"Duplicate relation: {relation.source!r} - {relation.target!r} ({relation.type})")
            pairs.add(pair)
        return self


def load_catalog(directory: Path = DATA_DIR) -> dict[str, WorkspaceTemplate]:
    """Reads and validates every template file; ValueError names the bad file."""
    catalog: dict[str, WorkspaceTemplate] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            template = WorkspaceTemplate.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as exc:  # includes pydantic.ValidationError and JSONDecodeError
            raise ValueError(f"Invalid template file {path.name}: {exc}") from exc
        if template.id != path.stem:
            raise ValueError(f"Template file {path.name} has id {template.id!r}; they must match")
        catalog[template.id] = template
    missing = [tid for tid in (*LISTED_TEMPLATE_IDS, GUIDE_TEMPLATE_ID) if tid not in catalog]
    if missing:
        raise ValueError(f"Template files missing: {missing}")
    return catalog


CATALOG = load_catalog()


def get_template(template_id: str) -> WorkspaceTemplate | None:
    return CATALOG.get(template_id)


def listed_templates() -> list[WorkspaceTemplate]:
    return [CATALOG[tid] for tid in LISTED_TEMPLATE_IDS]
