"""Upload inspection: the file type comes from the bytes, not the name.

Binary types are recognised by their signature (filetype). Text files have no
signature, so a file is accepted as text only if it has a .txt/.csv/.md name
and is valid UTF-8 without control characters. SVG (scriptable) and every
other type are refused.
"""

import codecs
import re
from pathlib import PurePosixPath
from typing import BinaryIO

import filetype

IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
DOCUMENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/zip",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
)
TEXT_TYPES = {".txt": "text/plain", ".csv": "text/csv", ".md": "text/markdown", ".markdown": "text/markdown"}
ALLOWED_DESCRIPTION = "PDF, Word, Excel, PowerPoint, CSV, TXT, Markdown, PNG, JPEG, GIF, WebP or ZIP"

HEAD_BYTES = 8192  # enough for every signature filetype checks (incl. Office zip entries)
CHUNK_SIZE = 1024 * 1024
MAX_NAME_LENGTH = 255
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")  # allows \t \n \f \r


class UnsupportedFile(Exception):
    pass


def clean_file_name(raw: str | None) -> str:
    """The name to show and offer for download: last path part, printable
    characters only, at most 255 characters (keeping the extension)."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip().strip(".") or "file"
    if len(name) > MAX_NAME_LENGTH:
        suffix = PurePosixPath(name).suffix
        suffix = suffix if len(suffix) <= 16 else ""
        name = name[: MAX_NAME_LENGTH - len(suffix)] + suffix
    return name


def _is_utf8_text(source: BinaryIO) -> bool:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    try:
        while chunk := source.read(CHUNK_SIZE):
            if _CONTROL.search(decoder.decode(chunk)):
                return False
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def detect_content_type(source: BinaryIO, file_name: str) -> str:
    """The upload's content type, or UnsupportedFile. Leaves `source` at 0."""
    source.seek(0)
    head = source.read(HEAD_BYTES)
    source.seek(0)
    kind = filetype.guess(head) if head else None
    if kind is not None:
        if kind.mime in IMAGE_TYPES or kind.mime in DOCUMENT_TYPES:
            return kind.mime
        raise UnsupportedFile
    text_type = TEXT_TYPES.get(PurePosixPath(file_name.lower()).suffix)
    if text_type is None:
        raise UnsupportedFile
    is_text = _is_utf8_text(source)
    source.seek(0)
    if not is_text:
        raise UnsupportedFile
    return text_type
