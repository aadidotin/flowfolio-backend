"""Tidy-tree layout for new topic trees (templates), ported from the web-UI's
`src/domain/layout.ts` so server-built workspaces look exactly like ones the
web-UI lays out itself.

Left to right: each level is a column; leaves are stacked top to bottom and a
parent is centred on its children. Users move cards freely afterwards.
"""

from collections.abc import Hashable, Iterable
from dataclasses import dataclass

# Must match LAYOUT in the web-UI (rendered card size and spacing).
COLUMN_GAP = 300.0
ROW_GAP = 124.0
ROOT_GAP = 64.0


@dataclass(frozen=True)
class LayoutItem:
    key: Hashable
    parent_key: Hashable | None
    order: int


def layout_tree(items: Iterable[LayoutItem], origin: tuple[float, float] = (0.0, 0.0)) -> dict[Hashable, tuple[float, float]]:
    """Positions (x, y) for every item reachable from a root (parent_key None)."""
    children: dict[Hashable | None, list[LayoutItem]] = {}
    for item in items:
        children.setdefault(item.parent_key, []).append(item)
    for siblings in children.values():
        siblings.sort(key=lambda item: item.order)

    positions: dict[Hashable, tuple[float, float]] = {}
    cursor_y = origin[1]

    # Iterative post-order walk (templates are small, but recursion depth should
    # not depend on input).
    for root in children.get(None, []):
        stack: list[tuple[LayoutItem, int, bool]] = [(root, 0, False)]
        while stack:
            node, depth, expanded = stack.pop()
            kids = children.get(node.key, [])
            x = origin[0] + depth * COLUMN_GAP
            if not kids:
                positions[node.key] = (x, cursor_y)
                cursor_y += ROW_GAP
            elif not expanded:
                stack.append((node, depth, True))
                stack.extend((kid, depth + 1, False) for kid in reversed(kids))
            else:
                positions[node.key] = (x, (positions[kids[0].key][1] + positions[kids[-1].key][1]) / 2)
        cursor_y += ROOT_GAP
    return positions
