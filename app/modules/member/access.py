"""Who may do what in a workspace (docs/Collaboration_Design.md §4).

Every module's repository has `get_accessible(id, user_id)`, returning the
record together with the caller's role in its workspace (None if the record
doesn't exist or the caller isn't a member). Services pass that to `require`
with the level the operation needs:

- not a member -> 404, exactly like a record that doesn't exist (nothing is revealed);
- a member without enough rights -> 403 with data.code "role_required".
"""

from enum import Enum
from typing import TypeVar

from app.exceptions import ForbiddenError, NotFoundError

T = TypeVar("T")


class Role(str, Enum):  # StrEnum needs Python 3.11; the project supports 3.10
    viewer = "viewer"
    editor = "editor"
    owner = "owner"


RANK = {Role.viewer: 1, Role.editor: 2, Role.owner: 3}
ROLE_REQUIRED = "role_required"


def has_role(role: str, needed: Role) -> bool:
    return RANK[Role(role)] >= RANK[needed]


def require(found: tuple[T, str] | None, needed: Role, what: str) -> T:
    """The record from a `get_accessible` result, if the caller's role is enough."""
    if found is None:
        raise NotFoundError(f"{what} not found")
    record, role = found
    check_role(role, needed)
    return record


def check_role(role: str, needed: Role) -> None:
    if not has_role(role, needed):
        raise ForbiddenError(
            "You don't have permission to do this", data={"code": ROLE_REQUIRED, "role": needed.value}
        )
