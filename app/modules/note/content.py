"""TipTap document handling: structural validation and plain-text extraction.

Validation is deliberately loose about node types (the editor's extensions
decide those) but strict about shape and size, so a hostile document cannot
exhaust memory or recursion. Nothing in a TipTap document is executable, so no
sanitising is needed; the frontend renders it through the editor.
"""

import json
from typing import Any

MAX_CONTENT_BYTES = 1_000_000
MAX_DEPTH = 100
MAX_NODES = 100_000

def empty_document() -> dict[str, Any]:
    """A new empty TipTap document (a fresh object each call, never shared)."""
    return {"type": "doc", "content": []}

# Nodes after which a line break is inserted in the plain-text copy.
_BLOCK_TYPES = frozenset(
    {
        "paragraph", "heading", "blockquote", "codeBlock", "listItem", "taskItem",
        "horizontalRule", "tableRow", "bulletList", "orderedList", "taskList",
    }
)


def validate_document(value: Any) -> dict[str, Any]:
    """Returns the document if it is a well-formed TipTap doc; raises ValueError."""
    if not isinstance(value, dict) or value.get("type") != "doc":
        raise ValueError("Content must be a TipTap document: an object with type 'doc'")
    stack: list[tuple[Any, int]] = [(value, 1)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if depth > MAX_DEPTH:
            raise ValueError(f"Content is nested more than {MAX_DEPTH} levels deep")
        if nodes > MAX_NODES:
            raise ValueError(f"Content has more than {MAX_NODES} nodes")
        if not isinstance(node, dict) or not isinstance(node.get("type"), str):
            raise ValueError("Every content node must be an object with a string 'type'")
        if "text" in node and not isinstance(node["text"], str):
            raise ValueError("A node's 'text' must be a string")
        children = node.get("content", [])
        if not isinstance(children, list):
            raise ValueError("A node's 'content' must be a list")
        stack.extend((child, depth + 1) for child in children)
    if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_CONTENT_BYTES:
        raise ValueError(f"Content is larger than {MAX_CONTENT_BYTES // 1_000_000} MB")
    return value


def extract_text(document: dict[str, Any]) -> str:
    """Plain text of a (validated) document, one line per block, for search."""
    parts: list[str] = []
    stack: list[tuple[dict[str, Any], bool]] = [(document, False)]
    while stack:
        node, closing = stack.pop()
        if closing:
            parts.append("\n")
            continue
        node_type = node.get("type")
        if node_type == "text":
            parts.append(node.get("text", ""))
        elif node_type == "hardBreak":
            parts.append("\n")
        if node_type in _BLOCK_TYPES:
            stack.append((node, True))
        stack.extend((child, False) for child in reversed(node.get("content", [])))
    lines = (" ".join(line.split()) for line in "".join(parts).splitlines())
    return "\n".join(line for line in lines if line)
