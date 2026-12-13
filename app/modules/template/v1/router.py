from functools import cache

from fastapi import APIRouter

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.template.builder import template_layout
from app.modules.template.catalog import CATALOG, listed_templates
from app.modules.template.v1.schema import TemplateList, TemplatePreviewTopic, TemplateSummary

router = APIRouter()


@cache
def _summary(template_id: str) -> TemplateSummary:
    """Built once per template (the catalogue never changes while running)."""
    template = CATALOG[template_id]
    layout = template_layout(template)
    keys = {id(node): i for i, node in enumerate(template.nodes)}
    return TemplateSummary(
        id=template.id,
        name=template.name,
        description=template.description,
        icon=template.icon,
        color=template.color,
        category=template.category,
        topic_count=len(template.nodes),
        relationship_count=len(template.relations),
        preview=[
            TemplatePreviewTopic(
                key=keys[id(node)],
                parent_key=keys[id(parent)] if (parent := layout.parents[id(node)]) is not None else None,
                x=layout.positions[id(node)][0],
                y=layout.positions[id(node)][1],
            )
            for node in template.nodes
        ],
    )


@router.get("", response_model=TemplateList, summary="List the workspace templates")
def list_templates(user: CurrentUser) -> TemplateList:
    return TemplateList(items=[_summary(template.id) for template in listed_templates()])
