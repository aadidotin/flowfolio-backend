"""Attachments API: links/code, uploads (type detection, limits, storage), downloads, cleanup, isolation."""

import io
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.config import settings
from app.core.database import get_session
from app.core.storage import LocalStorage, get_storage
from app.main import create_app
from app.modules.attachment.files import clean_file_name
from app.modules.attachment.repository import AttachmentRepository

WS = "/api/v1/workspaces"
TOPICS = "/api/v1/topics"
ATTACHMENTS = "/api/v1/attachments"

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n"
GIF = b"GIF89a" + b"\0" * 32
EXE = b"MZ" + b"\0" * 128


def docx() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


@pytest.fixture
def ada(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("ada@example.com")


@pytest.fixture
def grace(auth_headers) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return auth_headers("grace@example.com")


@pytest.fixture
def ws(client: TestClient, ada: dict[str, str]) -> dict:  # type: ignore[type-arg]
    return client.post(WS, json={"name": "Rust"}, headers=ada).json()


@pytest.fixture
def topic(client: TestClient, ada: dict[str, str], ws: dict) -> dict:  # type: ignore[type-arg]
    return client.post(f"{WS}/{ws['id']}/topics", json={"title": "Borrowing", "parent_id": ws["root_topic_id"]}, headers=ada).json()


def stored_files(storage: LocalStorage) -> list[Path]:
    return sorted(p for p in storage.root.rglob("*") if p.is_file()) if storage.root.exists() else []


def add(client: TestClient, headers: dict[str, str], topic: dict, **fields: object) -> dict:  # type: ignore[type-arg]
    response = client.post(f"{TOPICS}/{topic['id']}/attachments", json=fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client: TestClient, headers: dict[str, str], topic: dict, name: str, content: bytes, **form: str):  # type: ignore[no-untyped-def, type-arg]
    return client.post(
        f"{TOPICS}/{topic['id']}/attachments/upload", files={"file": (name, content)}, data=form, headers=headers
    )


def uploaded(client: TestClient, headers: dict[str, str], topic: dict, name: str, content: bytes, **form: str) -> dict:  # type: ignore[type-arg]
    response = upload(client, headers, topic, name, content, **form)
    assert response.status_code == 201, response.text
    return response.json()


def field_errors(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 422, response.text
    return [e["field"] for e in response.json()["errors"]]


# --- Links, URLs and code ---------------------------------------------------------------------------------


def test_create_link_and_code(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    link = add(client, ada, topic, kind="link", title=" Docs ", value="  https://doc.rust-lang.org/book/  ")
    assert (link["kind"], link["title"], link["value"], link["file"]) == ("link", "Docs", "https://doc.rust-lang.org/book/", None)
    code = add(client, ada, topic, kind="code", value="  fn main() {\n    println!(\"hi\");\n}\n")
    assert code["value"] == "  fn main() {\n    println!(\"hi\");\n}\n"  # code is stored exactly
    assert code["title"] == ""
    image = add(client, ada, topic, kind="image", value="https://example.com/a.png")
    file = add(client, ada, topic, kind="file", value="http://example.com/a.pdf")
    body = client.get(f"{TOPICS}/{topic['id']}/attachments", headers=ada).json()
    assert ([a["id"] for a in body["items"]], body["total"]) == ([link["id"], code["id"], image["id"], file["id"]], 4)
    assert client.get(f"{ATTACHMENTS}/{link['id']}", headers=ada).json() == link


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "link", "value": "javascript:alert(1)"},
        {"kind": "image", "value": "data:image/png;base64,AAAA"},
        {"kind": "link", "value": "example.com"},
        {"kind": "link", "value": "https://exa mple.com"},
        {"kind": "link", "value": "https://" + "a" * 2050},
        {"kind": "code", "value": "   \n  "},
    ],
)
def test_create_rejects_bad_values(client: TestClient, ada: dict[str, str], topic: dict, payload: dict) -> None:  # type: ignore[type-arg]
    assert field_errors(client.post(f"{TOPICS}/{topic['id']}/attachments", json=payload, headers=ada)) == ["value"]


@pytest.mark.parametrize(
    ("payload", "field"),
    [({"kind": "video", "value": "https://x.io"}, "kind"), ({"kind": "link"}, "value"),
     ({"kind": "link", "value": "https://x.io", "title": "t" * 201}, "title"),
     ({"kind": "link", "value": "https://x.io", "storage_key": "attachments/" + "0" * 32}, "storage_key")],
)
def test_create_validation(client: TestClient, ada: dict[str, str], topic: dict, payload: dict, field: str) -> None:  # type: ignore[type-arg]
    assert field_errors(client.post(f"{TOPICS}/{topic['id']}/attachments", json=payload, headers=ada)) == [field]


def test_update_validates_value_by_kind(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    link = add(client, ada, topic, kind="link", value="https://a.io")
    url = f"{ATTACHMENTS}/{link['id']}"
    assert field_errors(client.patch(url, json={"value": "javascript:x"}, headers=ada)) == ["value"]
    assert field_errors(client.patch(url, json={"title": None}, headers=ada)) == ["title"]
    assert field_errors(client.patch(url, json={"kind": "code"}, headers=ada)) == ["kind"]
    body = client.patch(url, json={"title": "A", "value": " https://b.io "}, headers=ada).json()
    assert (body["title"], body["value"]) == ("A", "https://b.io")
    assert body["updated_at"] > link["updated_at"]
    assert client.patch(url, json={"title": "A"}, headers=ada).json() == body  # no change
    code = add(client, ada, topic, kind="code", value="x = 1")
    assert client.patch(f"{ATTACHMENTS}/{code['id']}", json={"value": "not a url"}, headers=ada).json()["value"] == "not a url"


def test_changes_bump_topic_and_workspace(client: TestClient, ada: dict[str, str], ws: dict, topic: dict) -> None:  # type: ignore[type-arg]
    def stamps() -> tuple[str, str]:
        return (
            client.get(f"{TOPICS}/{topic['id']}", headers=ada).json()["updated_at"],
            client.get(f"{WS}/{ws['id']}", headers=ada).json()["updated_at"],
        )

    link = add(client, ada, topic, kind="link", value="https://a.io")
    assert stamps() == (link["created_at"], link["created_at"])
    before = stamps()
    client.patch(f"{ATTACHMENTS}/{link['id']}", json={"title": "x"}, headers=ada)
    after_update = stamps()
    assert after_update[0] > before[0]
    client.delete(f"{ATTACHMENTS}/{link['id']}", headers=ada)
    assert stamps()[0] > after_update[0]
    uploaded(client, ada, topic, "a.png", PNG)
    assert stamps()[0] > after_update[0]


# --- Uploads ------------------------------------------------------------------------------------------------------


def test_upload_image_and_download_inline(client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    body = uploaded(client, ada, topic, "diagram.png", PNG)
    assert (body["kind"], body["title"], body["value"]) == ("image", "diagram.png", None)
    assert body["file"] == {
        "name": "diagram.png",
        "content_type": "image/png",
        "size_bytes": len(PNG),
        "download_url": f"/api/v1/attachments/{body['id']}/download",
    }
    [path] = stored_files(storage)
    assert path.read_bytes() == PNG and "diagram" not in str(path)  # stored under a random key
    response = client.get(body["file"]["download_url"], headers=ada)
    assert response.status_code == 200 and response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"].startswith("inline;")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["content-length"] == str(len(PNG))


@pytest.mark.parametrize(
    ("name", "content", "content_type", "kind"),
    [
        ("report.pdf", PDF, "application/pdf", "file"),
        ("spec.docx", docx(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "file"),
        ("anim.gif", GIF, "image/gif", "image"),
        ("notes.md", "# Héllo\n\n- tab\there\r\n".encode(), "text/markdown", "file"),
        ("data.csv", b"a,b\n1,2\n", "text/csv", "file"),
        ("empty.txt", b"", "text/plain", "file"),
        ("misnamed.pdf", PNG, "image/png", "image"),  # the content decides, not the name
    ],
)
def test_upload_detects_type_from_content(
    client: TestClient, ada: dict[str, str], topic: dict, name: str, content: bytes, content_type: str, kind: str  # type: ignore[type-arg]
) -> None:
    body = uploaded(client, ada, topic, name, content)
    assert (body["kind"], body["file"]["content_type"], body["file"]["size_bytes"]) == (kind, content_type, len(content))
    response = client.get(body["file"]["download_url"], headers=ada)
    assert response.content == content


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tool.exe", EXE),
        ("tool.txt", EXE),  # a renamed binary is not text
        ("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
        ("page.html", b"<html><script>alert(1)</script></html>"),
        ("latin1.txt", "caf\xe9".encode("latin-1")),  # not UTF-8
        ("nul.txt", b"abc\x00def"),
        ("noext", b"plain words"),
    ],
)
def test_upload_rejects_other_types(
    client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage, name: str, content: bytes  # type: ignore[type-arg]
) -> None:
    response = upload(client, ada, topic, name, content)
    assert response.status_code == 415, response.text
    assert response.json()["message"].startswith("Unsupported file type")
    assert stored_files(storage) == []


def test_upload_kind_and_title(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    as_file = uploaded(client, ada, topic, "photo.png", PNG, kind="file", title="  The photo ")
    assert (as_file["kind"], as_file["title"]) == ("file", "The photo")
    assert field_errors(upload(client, ada, topic, "a.pdf", PDF, kind="image")) == ["file"]
    assert field_errors(upload(client, ada, topic, "a.pdf", PDF, kind="code")) == ["kind"]
    response = client.post(f"{TOPICS}/{topic['id']}/attachments/upload", data={"title": "x"}, headers=ada)
    assert field_errors(response) == ["file"]


def test_upload_file_name_is_sanitised(client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    body = uploaded(client, ada, topic, "../../etc/passwd.txt", b"root")
    assert body["file"]["name"] == "passwd.txt"
    [path] = stored_files(storage)
    assert path.is_relative_to(storage.root)
    response = client.get(body["file"]["download_url"], headers=ada)
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.headers["content-disposition"] == "attachment; filename=\"passwd.txt\"; filename*=UTF-8''passwd.txt"


def test_clean_file_name() -> None:
    assert clean_file_name(None) == "file"
    assert clean_file_name("C:\\Users\\me\\résumé.pdf") == "résumé.pdf"
    assert clean_file_name("..") == "file"
    assert clean_file_name("pass\x07wd\x00.txt\n") == "passwd.txt"
    long = clean_file_name("a" * 300 + ".pdf")
    assert len(long) == 255 and long.endswith(".pdf")


def test_value_of_upload_cannot_change(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    body = uploaded(client, ada, topic, "a.png", PNG)
    assert field_errors(client.patch(f"{ATTACHMENTS}/{body['id']}", json={"value": "https://x.io"}, headers=ada)) == ["value"]
    renamed = client.patch(f"{ATTACHMENTS}/{body['id']}", json={"title": "Renamed"}, headers=ada).json()
    assert renamed["title"] == "Renamed" and renamed["file"]["name"] == "a.png"


def test_download_of_non_upload_is_404(client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    link = add(client, ada, topic, kind="link", value="https://a.io")
    response = client.get(f"{ATTACHMENTS}/{link['id']}/download", headers=ada)
    assert (response.status_code, response.json()) == (404, {"message": "This attachment has no uploaded file"})


def test_missing_stored_file_is_404(client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    body = uploaded(client, ada, topic, "a.png", PNG)
    for path in stored_files(storage):
        path.unlink()
    response = client.get(body["file"]["download_url"], headers=ada)
    assert (response.status_code, response.json()) == (404, {"message": "File not found"})


# --- Size limits --------------------------------------------------------------------------------------------------


def test_file_over_limit_is_413(client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[type-arg]
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 100)
    assert upload(client, ada, topic, "ok.txt", b"x" * 100).status_code == 201
    response = upload(client, ada, topic, "big.txt", b"x" * 101)
    assert response.status_code == 413
    assert len(stored_files(storage)) == 1


@pytest.fixture
def small_client(db_session: Session, storage: LocalStorage) -> TestClient:
    """An app whose request body limit is 1 MB + 1000 bytes."""
    application = create_app(settings.model_copy(update={"MAX_UPLOAD_BYTES": 1000}))
    application.dependency_overrides[get_session] = lambda: db_session
    application.dependency_overrides[get_storage] = lambda: storage
    return TestClient(application, raise_server_exceptions=False)


def test_request_body_limit_by_content_length(small_client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    limit = settings.model_copy(update={"MAX_UPLOAD_BYTES": 1000}).max_request_bytes
    response = small_client.post(f"{TOPICS}/{topic['id']}/attachments/upload", files={"file": ("a.txt", b"x" * limit)}, headers=ada)
    assert response.status_code == 413
    assert response.json() == {"message": "Request body too large"}
    assert response.headers.get("x-request-id")


def test_request_body_limit_while_streaming(small_client: TestClient, ada: dict[str, str], topic: dict) -> None:  # type: ignore[type-arg]
    limit = settings.model_copy(update={"MAX_UPLOAD_BYTES": 1000}).max_request_bytes

    def chunks():  # type: ignore[no-untyped-def]  # no Content-Length: counted as it arrives
        for _ in range(limit // 65536 + 2):
            yield b"x" * 65536

    response = small_client.post(
        f"{TOPICS}/{topic['id']}/attachments",
        content=chunks(),
        headers={**ada, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {"message": "Request body too large"}


# --- Deleting removes stored files ---------------------------------------------------------------------------------


def test_delete_removes_file(client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    body = uploaded(client, ada, topic, "a.png", PNG)
    keep = uploaded(client, ada, topic, "b.png", PNG)
    assert client.delete(f"{ATTACHMENTS}/{body['id']}", headers=ada).status_code == 204
    assert len(stored_files(storage)) == 1
    assert client.get(keep["file"]["download_url"], headers=ada).content == PNG
    assert client.get(f"{ATTACHMENTS}/{body['id']}", headers=ada).status_code == 404


def test_topic_delete_removes_subtree_files(client: TestClient, ada: dict[str, str], ws: dict, topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    child = client.post(f"{WS}/{ws['id']}/topics", json={"parent_id": topic["id"]}, headers=ada).json()
    uploaded(client, ada, topic, "a.png", PNG)
    uploaded(client, ada, child, "b.pdf", PDF)
    survivor = uploaded(client, ada, {"id": ws["root_topic_id"]}, "c.png", PNG)
    assert len(stored_files(storage)) == 3
    assert client.delete(f"{TOPICS}/{topic['id']}", headers=ada).status_code == 204
    assert len(stored_files(storage)) == 1
    assert client.get(survivor["file"]["download_url"], headers=ada).content == PNG


def test_workspace_delete_removes_files(client: TestClient, ada: dict[str, str], ws: dict, topic: dict, storage: LocalStorage) -> None:  # type: ignore[type-arg]
    other = client.post(WS, json={"name": "Other"}, headers=ada).json()
    uploaded(client, ada, topic, "a.png", PNG)
    uploaded(client, ada, {"id": other["root_topic_id"]}, "b.png", PNG)
    assert client.delete(f"{WS}/{ws['id']}", headers=ada).status_code == 204
    assert len(stored_files(storage)) == 1


def test_failed_insert_removes_written_file(
    client: TestClient, ada: dict[str, str], topic: dict, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch  # type: ignore[type-arg]
) -> None:
    def boom(self, attachment):  # type: ignore[no-untyped-def]
        raise RuntimeError("database down")

    monkeypatch.setattr(AttachmentRepository, "add", boom)
    assert upload(client, ada, topic, "a.png", PNG).status_code == 500
    assert stored_files(storage) == []


# --- Isolation ------------------------------------------------------------------------------------------------------------


def test_other_user_cannot_reach_attachments(
    client: TestClient, ada: dict[str, str], grace: dict[str, str], topic: dict, storage: LocalStorage  # type: ignore[type-arg]
) -> None:
    body = uploaded(client, ada, topic, "private.png", PNG)
    url = f"{ATTACHMENTS}/{body['id']}"
    for response in (
        client.get(url, headers=grace),
        client.get(f"{url}/download", headers=grace),
        client.patch(url, json={"title": "pwned"}, headers=grace),
        client.delete(url, headers=grace),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Attachment not found"})
    for response in (
        client.get(f"{TOPICS}/{topic['id']}/attachments", headers=grace),
        client.post(f"{TOPICS}/{topic['id']}/attachments", json={"kind": "link", "value": "https://x.io"}, headers=grace),
        upload(client, grace, topic, "x.png", PNG),
    ):
        assert (response.status_code, response.json()) == (404, {"message": "Topic not found"})
    assert len(stored_files(storage)) == 1
    assert client.get(url, headers=ada).json() == body


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/api/v1/topics/{id}/attachments"), ("post", "/api/v1/topics/{id}/attachments/upload"),
     ("get", "/api/v1/topics/{id}/attachments"), ("get", "/api/v1/attachments/{id}"), ("patch", "/api/v1/attachments/{id}"),
     ("delete", "/api/v1/attachments/{id}"), ("get", "/api/v1/attachments/{id}/download")],
)
def test_all_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path.format(id=uuid.uuid4())).status_code == 401


# --- Database guarantees --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("columns", "constraint"),
    [
        ({"kind": "link", "value": None}, "ck_attachments_value_or_upload"),
        ({"kind": "code", "value": None, "storage_key": "k1", "file_name": "a", "content_type": "t", "size_bytes": 1}, "ck_attachments_upload_kind"),
        ({"kind": "file", "value": None, "storage_key": "k2", "file_name": "a"}, "ck_attachments_upload_fields_together"),
        ({"kind": "note", "value": "x"}, "ck_attachments_kind_valid"),
    ],
)
def test_db_constraints(topic: dict, db_session: Session, columns: dict, constraint: str) -> None:  # type: ignore[type-arg]
    row = {"id": uuid.uuid4(), "topic_id": topic["id"], "title": "", "value": None, "storage_key": None,
           "file_name": None, "content_type": None, "size_bytes": None, **columns}
    with pytest.raises(IntegrityError, match=constraint):
        with db_session.begin_nested():
            db_session.execute(
                text(
                    "INSERT INTO attachments (id, topic_id, kind, title, value, storage_key, file_name, content_type,"
                    " size_bytes, created_at, updated_at) VALUES (:id, :topic_id, :kind, :title, :value, :storage_key,"
                    " :file_name, :content_type, :size_bytes, now(), now())"
                ),
                row,
            )
