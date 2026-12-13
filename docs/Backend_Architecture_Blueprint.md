# Visual Knowledge Workspace — Backend Architecture Blueprint

**Status:** Planning document  
**Backend:** FastAPI  
**Initial architecture:** Modular monolith  
**Initial database direction:** PostgreSQL + SQLModel  
**API base path:** `/api/v1`

---

## 1. Purpose and scope

This document defines the backend foundation for the Visual Knowledge Workspace application: a visual-first note-taking and knowledge-management product.

The backend must support workspaces containing topics, hierarchical topic structures, independent relationships between topics, and content such as notes, tags, and attachments.

This is an architecture and implementation guide, not a mandate to implement every feature at once. Build incrementally, validate each phase, and revisit decisions when requirements become clearer.

### Product principles

- A workspace is a container for a knowledge collection.
- A topic is an independently identifiable knowledge item.
- Topic hierarchy and cross-topic relationships are separate concepts.
- A topic can contain multiple notes and other content.
- Visual Map and Outline are two views of the same underlying topic data.
- Canvas coordinates and viewport state are presentation data, not the knowledge hierarchy itself.
- Every operation must enforce access to the workspace and its resources.

### Current scope

Workspaces can be shared: each has one owner and up to two more members (editor or viewer), invited by email. Both phases of the collaboration design (`docs/Collaboration_Design.md`) are built: members, roles, invites, email confirmation at sign-up (the account is created only once the code is entered), per-person state and note versions (phase 1), and live updates over a WebSocket per open workspace: changes, presence and note locks (phase 2).

Do not introduce microservices, event sourcing, CQRS, or a graph database without a demonstrated need. A modular monolith backed by a relational database is the initial approach.

---

## 2. Technology direction

| Concern | Choice |
|---|---|
| Runtime | Python 3.10 |
| Dependency management | `uv` (`pyproject.toml`, `uv.lock`) |
| API framework | FastAPI (`fastapi[standard]`) |
| ORM / model layer | SQLModel (SQLAlchemy + Pydantic) |
| Database | PostgreSQL 14+ through `psycopg` (v3); local development runs PostgreSQL 14 |
| Migrations | Alembic (`alembic/`, `alembic.ini`) |
| Validation | Pydantic |
| Configuration | `pydantic-settings`, loaded from `.env` |
| Authentication | OAuth2-compatible bearer authentication with JWT (`pyjwt`, HS256, separate secrets for access and refresh tokens). Refresh tokens are single-use (rotated), stored only as SHA-256 hashes, and returned in the JSON body. Access tokens carry a login-session ID, so logout takes effect immediately. |
| Password hashing | `pwdlib` with Argon2 |
| Testing | Pytest |
| API documentation | FastAPI OpenAPI |
| File storage | Local disk under `upload/{private,public}/` behind a pluggable storage interface; cloud-ready |
| Rich-text content | Structured JSON document |

Pin supported dependency versions in `pyproject.toml` and `uv.lock`. Do not assume that a newer major version is compatible without checking it.

---

## 3. Architecture style

Use a **modular monolith**. The code is split into feature modules under `app/modules/`, and each module is split into layers: **Router → Service → Repository → Model**.

Each module owns its persistence (model and repository) and its versioned API layer (router, schemas, service and dependencies).

### Layer responsibilities

| Layer | Location | Responsibility |
|---|---|---|
| Router | `modules/<feature>/v1/router.py` | HTTP concerns only: parse the request, inject dependencies, return DTOs |
| Schema | `modules/<feature>/v1/schema.py` | Request validation and response serialization (DTOs) |
| Dependency | `modules/<feature>/v1/dependency.py` | FastAPI `Depends()` factories (service instances, current user) |
| Service | `modules/<feature>/v1/service.py` | Business rules, authorization checks, transaction boundary (`commit` / `rollback`), coordination across repositories |
| Repository | `modules/<feature>/repository.py` | Database access only: `select`, `add`, `flush`, `refresh`; never `commit` |
| Model | `modules/<feature>/model.py` | SQLModel tables and ORM relationships |
| Core | `app/core/` | Configuration, database engine and session, security (password hashing, JWT) |
| Exceptions | `app/exceptions/` | Custom exception classes and global handlers that produce the uniform error JSON |
| Middlewares | `app/middlewares/` | Request-level cross-cutting concerns (for example, request IDs and CORS) |

Rules:

1. Routers must not contain business logic or direct database query logic.
2. Repositories must not make business decisions and must never call `commit()`. They may call `flush()` and `refresh()`.
3. Services own the transaction for a business use case. They call `commit()` on success and `rollback()` on failure, so one service call can perform several writes atomically.
4. Each request gets one SQLModel `Session`, created by `get_session()` and shared by every repository used in that request.
5. Request/response schemas (`schema.py`) are distinct from database models (`model.py`).
6. Models and repositories are version-independent and shared across API versions. Everything under `v1/` belongs to that API version.
7. A service may coordinate repositories from other modules, but must not reach into another module's private implementation details.
8. `app/core/` must not depend on feature modules.
9. Avoid generic abstractions until at least two real use cases demonstrate the need.

---

## 4. API versioning strategy

API versioning is part of the initial architecture, not something to retrofit later.

### URL-based versioning

Use a version prefix in the URL:

- `/api/v1/...`
- Future incompatible version: `/api/v2/...`

Each version owns its prefix: `app/routers/v1.py` builds `APIRouter(prefix="/api/v1")` and aggregates the module routers into it. `app/main.py` lists every public version in `API_VERSIONS` and includes each router. The prefix is code, not configuration, because clients depend on it.

Documentation is served per version (`app/routers/docs.py`): `/api/<version>/openapi.json`, `/api/<version>/docs` and `/api/<version>/redoc`, each built only from that version's routes. There is no unversioned documentation.

To add a version: create `app/routers/v2.py` with `APIRouter(prefix="/api/v2")`, include the affected modules' `v2/` routers in it, and add `"v2": v2.api_router` to `API_VERSIONS`.

Example conceptual structure:

```text
/api
  /v1
    /auth
    /users
    /attachments
    /search
    /workspaces
    /topics
    /relationships
    /notes
```

### Versioning rules

- All initial public endpoints belong to `v1`.
- Do not expose unversioned business endpoints.
- Keep version-specific routers, schemas, services and dependencies under the module's `v1/` directory.
- Models and repositories are shared across versions and are not duplicated.
- A new API version should be introduced for breaking contract changes, not every small feature addition.
- Additive, backward-compatible changes may generally be made within the current version, subject to documented compatibility rules.
- Do not silently change the meaning, type, or required status of an existing response/request field.
- Keep OpenAPI documentation clearly grouped by API version.
- When `v2` is introduced, add a `v2/` directory beside `v1/` in the affected modules only. Where business semantics are compatible, `v2` services should reuse `v1` service logic (by delegating to it or extracting common functions within the module) rather than copying it. Use version-specific schemas when contracts differ.
- Define a deprecation and sunset policy before operating multiple public versions.

### Project structure

```text
project-root/
├── pyproject.toml              # Dependencies, managed with uv
├── uv.lock
├── alembic.ini
├── .env                        # Local settings (not committed)
├── alembic/
│   ├── env.py                  # Wires SQLModel.metadata + the app engine; must import every model
│   └── versions/
├── upload/                     # Local file storage root (development)
│   ├── private/
│   └── public/
├── tests/
└── app/
    ├── main.py                 # Creates the app, includes every version in API_VERSIONS, registers exception handlers
    ├── core/
    │   ├── config.py           # Settings (DB, JWT, uploads) loaded from .env
    │   ├── database.py         # Engine + get_session() dependency
    │   └── security.py         # Password hashing, JWT create/decode, refresh-token hashing
    ├── exceptions/
    │   ├── custom.py           # Application exception classes
    │   └── handler.py          # Global handlers → uniform {"message", "data", "errors"} JSON
    ├── middlewares/            # Request-level middleware (request IDs, CORS)
    ├── routers/
    │   ├── v1.py               # Aggregates module routers under /api/v1
    │   ├── docs.py             # Per-version OpenAPI / Swagger UI / ReDoc
    │   └── health.py           # GET /api/v1/health
    └── modules/
        ├── auth/               # Phase 2
        ├── user/               # Phase 2
        ├── workspace/          # Phase 3
        ├── topic/              # Phase 4–5
        ├── relationship/       # Phase 6
        ├── note/               # Phase 7
        ├── tag/                # Phase 7
        ├── attachment/         # Phase 8 (links, code, uploads)
        ├── search/             # Phase 8 (no tables; indexes live on topics/notes)
        ├── member/             # Sharing: members, roles, invites
        ├── email/              # Email outbox and messages
        └── live/               # Live updates: events, hub, WebSocket endpoint, note locks
```

Create each new module when its phase starts, not up front. Module directories use singular names; endpoint paths stay plural (for example, the `workspace` module serves `/workspaces`).

### Module layout

Every module follows the same template:

```text
modules/<feature>/
├── model.py          # SQLModel table(s) (persistence)
├── repository.py     # DB access only (select/add/flush/refresh; no commit)
└── v1/
    ├── router.py     # HTTP endpoints (thin)
    ├── schema.py     # Request/response DTOs
    ├── service.py    # Business logic + transaction boundary (commit/rollback)
    └── dependency.py # FastAPI Depends() factories (service, current user)
```

The model and repository are shared across API versions; everything under `v1/` is specific to that API version. Exceptions are defined centrally in `app/exceptions/` rather than per module.

### Request lifecycle

```text
Client
  │  HTTP
  ▼
FastAPI app (main.py)
  │  /api/v1 prefix
  ▼
routers/v1.py ──► module router (modules/<feature>/v1/router.py)
                      │ Depends()
                      ├─► get_session()        → per-request Session
                      ├─► get_current_user()   → JWT decode → UserRepository
                      └─► get_<x>_service()    → Service(db)
                              │
                              ├─► Repository(s) → SQLModel → PostgreSQL
                              └─► Storage → storage provider (attachment uploads only)
  │
  ▼
Response DTO (schema.py)   ──or──   exception → exceptions/handler.py → JSON error
```

### API versioning is not data versioning

Do not confuse API versioning with revision history for user content.

- **API versioning** protects client/server contract compatibility and is required in the initial structure.
- **Content revision history** would let users inspect or restore earlier versions of notes or topics. It is a separate product feature and should be designed when its requirements are known.

Do not add a generic `version` column to every table as a substitute for either feature. Optimistic concurrency control, if needed, should be designed for specific update workflows.

---

## 5. Suggested domain boundaries

These are the initial domains. Implement only the domains required by the current phase. Each domain maps to one module under `app/modules/`.

### Auth (`auth/`)

Responsibilities:
- Registration and login.
- Access-token creation and validation.
- Refresh-token persistence and rotation.
- Logout and token revocation.
- Sign-up with email confirmation: no account exists until the emailed code is entered. `POST /auth/register` saves a pending sign-up (`pending_signups`, one per email; only hashes of the private sign-up ticket and of the code are stored) and emails a 6-digit code (stored as an HMAC), 5 tries, 15 minutes, resend at most once a minute and 5 times an hour per email. `POST /auth/register/confirm` creates the account (confirmed), its sample workspace and a session, and deletes the pending sign-up, in one transaction. Signing up again with the same email updates the pending sign-up in place (new ticket); signing in with its password answers `403 signup_pending` with a new ticket. Pending sign-ups expire `PENDING_SIGNUP_HOURS` (24) after the last sign-up or resend. Accepted risk: anyone can re-register an address, which replaces its pending sign-up; after 5 codes in an hour no new code goes out, but the last one sent still works (`docs/Collaboration_Design.md` §7.3).
- Current authenticated-user resolution (`CurrentUser`, reused by other modules). Every account is confirmed at creation, so there is no confirmation check (the former `UnverifiedUser` allow-list and `403 email_unverified` no longer exist).

### Users (`user/`)

Responsibilities:
- User profile.
- Account status.
- User-owned preferences where appropriate.

### File storage (`app/core/storage.py`)

Phase 8 decided against a separate `media` module: uploads belong to attachments. The storage abstraction lives in `core` so other features (for example avatars) can reuse it:
- `Storage` interface (`write`, `open`, `delete`, `delete_quietly`) and `LocalStorage` (writes to `UPLOAD_DIR` through a temporary `.part` file, then renames, so readers never see half-written files).
- Keys are generated by the server (`attachments/<32 hex chars>`) and validated, never derived from user file names.
- `get_storage()` is a FastAPI dependency; tests override it with a temporary directory. A cloud provider is a new `Storage` subclass.

### Workspaces (`workspace/`)

Responsibilities:
- Create, list (`scope` = all/owned/shared), retrieve, update, and delete workspaces.
- Per-person state on the member row: starred, archived, last opened.
- Workspace-level settings.

### Members and invites (`member/`)

Responsibilities:
- `access.py`: `Role` (viewer < editor < owner) and `require(found, needed, what)`: every module's `get_accessible(id, user_id)` returns the record with the caller's role; not a member → 404, not enough rights → 403 `role_required`.
- Members: list, change role, remove, leave (at most 3 people per workspace, the owner included; each has a colour slot 0–2).
- Invites: one email address each, secret link (SHA-256 stored), 7-day expiry, pending invites count toward the limit, 20 a day per user; preview without sign-in; accept.

### Live updates (`live/`)

Responsibilities:
- `events.py`: `publish(session, workspace_id, kind, data, actor=…)` writes a `live_events` row and a `NOTIFY live` in the caller's transaction, so an event exists exactly when its change commits. Services call it last, just before commit; it takes a per-workspace advisory lock so event ids follow commit order. Every write route publishes or is on the test's "no event" list (`tests/test_permissions.py`).
- `hub.py`: one hub per worker process. It holds the worker's sockets, keeps one `LISTEN live` connection (psycopg, reconnecting with backoff), reads each workspace's new events by id and sends them to that workspace's sockets through bounded per-socket queues. Presence and lock messages are plain NOTIFYs. It also refreshes connection rows (heartbeat) and re-checks sessions and memberships every minute.
- `v1/router.py`: `WS /workspaces/{id}/live` (origin check, auth message, `ready` with catch-up, client messages `select`, `lock`, `renew`, `unlock`).
- `locks.py`: note locks (30 s, renewed; 10 s grace after a socket drops). Note `PATCH`/`DELETE` refuse with 409 `note_locked` while another user holds one.
- `app/middlewares/client_id.py`: the `X-Client-Id` header, so each event can tell the tab that caused it (`mine`).

### Email (`app/core/email.py`, `email/`)

Responsibilities:
- `send_email` (SMTP via the standard library, or the console backend in development and tests).
- `email_outbox`: messages are queued in the caller's transaction, sent right after the response, and retried by a per-process worker (1/5/15/60 min, then given up); claimed with `FOR UPDATE SKIP LOCKED`.
- Message wording (`email/messages.py`): plain text plus simple HTML, no images or tracking.

### Topics (`topic/`)

Responsibilities:
- Topic creation and updates.
- Parent-child hierarchy.
- Topic movement and ordering.
- Canvas node metadata and position.
- Expand/collapse preference where persistence is required.
- Topic deletion policy.

### Relationships (`relationship/`)

Responsibilities:
- Independent links between topics.
- Relationship type and label.
- Direction and visual edge metadata.
- Validation that both endpoints belong to the same workspace.

### Notes (`note/`)

Responsibilities:
- Multiple notes per topic.
- Structured rich-text document storage.
- Note creation, editing, retrieval, and deletion.

### Tags (`tag/`)

Responsibilities:
- Tag management.
- Topic-tag association.
- Filtering support.

### Attachments (`attachment/`)

Responsibilities:
- Links, images and files by URL, and code snippets (stored as text).
- File uploads: size limit, type detection from content, storage, metadata.
- Owner-only downloads; deleting stored files with their attachment, topic subtree or workspace.

### Search (`search/`)

Responsibilities:
- `GET /search` over the user's workspaces, topics, tags and notes, ranked like the web-UI.

Potential future domains include workspace membership, collaboration, comments, notifications, templates, audit history, and content revision history. Do not implement them until their requirements are defined.

---

## 6. Core domain concepts and data-model guidance

This section describes conceptual entities. It is not yet a final SQL schema. Confirm field types, constraints, deletion rules, indexes, and cardinalities before creating migrations.

### User

A user account. Use a stable UUID identifier. Store a password hash, never a plaintext password. Created only when the sign-up code is confirmed (`email_verified_at` set then); until that, the sign-up is a `pending_signups` row, which is not an account.

### Workspace

A knowledge collection owned by a user and shared with up to two others (`workspace_members`: `role`, `color`, and the person's own `is_starred`, `is_archived`, `last_opened_at`).

Potential attributes:
- `id`
- `owner_id` (also the `owner` member row; ownership never changes hands)
- `name`
- `description`
- `icon`
- `color` (a web-UI palette token: slate, blue, violet, emerald, amber, rose, cyan)
- timestamps (`updated_at` changes only when details or content change; starring, archiving and opening do not)

Starring, archiving ("hide from my list") and opening (`POST /workspaces/{id}/open`, which drives the Recent view) are per person, on the member row. Folding a topic is per person too (`topic_collapsed`).

Deleting a workspace deletes everything in it (child tables use `ON DELETE CASCADE`); archiving is the reversible alternative.

### Topic

An independently identifiable item within a workspace.

Potential attributes:
- `id`
- `workspace_id`
- `parent_id` (nullable self-reference)
- `title`
- `description`
- `icon`
- `color`
- `sort_order` (gap-free 0..n-1 among siblings)
- `position_x`, `position_y` (canvas coordinates; added in Phase 4 so every topic has a position from creation)
- `is_collapsed` (per person, in `topic_collapsed`; persisted so the Outline/Map look the same after a reload)
- `direction` (nullable: `left`/`right`/`up`/`down`, CHECK `ck_topics_direction`; which side of its parent the topic sits on in the mind map; NULL means "right" on the client; layout data, copied with the topic)
- optional dimensions (not yet)
- timestamps (`updated_at` changes for content and hierarchy changes, not for position, direction or collapse)

Implemented guarantees:
- Same-workspace parent is enforced by the database (composite FK `(parent_id, workspace_id)` → `(id, workspace_id)`); self-parenting by a CHECK constraint; cycles by the service (recursive CTE over ancestors).
- Every hierarchy change locks the workspace row, so concurrent creates/moves/deletes keep sibling order gap-free (verified under concurrent load).
- Deleting a topic deletes its subtree (deliberate `ON DELETE CASCADE` on the parent FK); later siblings move up.
- `POST /workspaces` creates a root topic in the same transaction; any number of top-level topics is allowed.

Hierarchy rules:
- A topic may have zero or one parent.
- A topic may have many children.
- A parent and child must belong to the same workspace.
- A topic cannot be its own parent.
- Cycles must be prevented.
- Moving a topic must not silently destroy its notes or independent relationships.

### Independent topic relationship

This is separate from `Topic.parent_id`.

Potential attributes:
- `id`
- `workspace_id`
- `source_topic_id`
- `target_topic_id`
- `relationship_type`
- optional label
- direction
- optional visual style metadata
- timestamps

Rules (implemented in Phase 6; each is enforced by the database as well as the service):
- Both endpoint topics must belong to the link's workspace (composite FKs `(topic_id, workspace_id)` → `topics (id, workspace_id)`).
- A topic cannot connect to itself (CHECK constraint).
- Duplicates: the same two topics, in either direction, with the same type (unique index on `LEAST`/`GREATEST` of the endpoints plus type). Rejected with `409` and `data.existing_relationship_id`. Verified under concurrent requests.
- Deleting either endpoint topic (or a subtree containing it) deletes the link (`ON DELETE CASCADE`); moving a topic keeps its links.
- Fields: `relationship_type` (related, depends-on, uses, references, prerequisite, implements, custom), `label`, `direction` (forward, backward, both, none), `line_style` (dashed, dotted, solid), `color`.

### Note

A topic may have multiple notes.

Potential attributes:
- `id`
- `topic_id`
- `title`
- structured `content`
- `content_format`
- `version` (+1 on every title/content change; a save with an older `base_version` is refused with 409 `note_conflict`)
- timestamps, and `updated_by` (also on topics: who made the last edit)

Implemented (Phase 7): `content` is the TipTap document (`editor.getJSON()`) in a `JSONB` column; `content_format` is `"tiptap"`; `content_text` is a plain-text copy the server derives on every save, for search. Content is validated structurally (object with `type: "doc"`, string node types and text, list `content`), limited to 1 MB and 100 levels of nesting. Nothing executable is stored, so no HTML sanitising is needed. Notes are listed oldest first, deleted with their topic, and any note change bumps the topic's and workspace's `updated_at`.

**Integration note:** the web-UI currently saves HTML (`getHTML()`); it must switch to `getJSON()` / `setContent(json)`, and convert any HTML notes already in localStorage once.

### Tag and topic-tag association

Implemented (Phase 7): tags are workspace-scoped (`tags`), with names unique per workspace ignoring case (unique index on `(workspace_id, lower(name))`), normalised (trimmed, inner whitespace collapsed, 1–32 characters). `POST` is find-or-create (`201` new, `200` existing). New tags without a color rotate through the web-UI palette. `topic_tags` links keep the order tags were added (`position`), and composite FKs make cross-workspace links impossible. Deleting a tag removes it from all topics; tag create/rename/delete do not change `updated_at`, but changing a topic's tags bumps the topic and workspace. `TopicRead` includes `tag_ids`, and `GET /workspaces/{id}/topics?tag_id=…` filters topics carrying any of the given tags.

### Attachment

Implemented (Phase 8): `attachments` (`id`, `topic_id`, `kind`, `title`, `value`, `file_name`, `content_type`, `size_bytes`, `storage_key`, timestamps). `value` is the URL (link, or image/file by URL) or the code text, as in the web-UI; an upload has no `value` and instead has the file columns. CHECK constraints keep each row in one shape (`value_or_upload`, `upload_fields_together`, `upload_kind` = image/file only, `kind_valid`). Responses never expose `storage_key`; they carry `file: {name, content_type, size_bytes, download_url}`.

- URLs must be `http(s)://` (no `javascript:`/`data:`); code is stored exactly (up to 100,000 characters).
- Uploads: at most `MAX_UPLOAD_BYTES` (25 MB). A middleware refuses larger request bodies with `413`, by `Content-Length` or while streaming. The type comes from the file's bytes (`filetype`): PDF, Word/Excel/PowerPoint (old and OOXML), ZIP, PNG, JPEG, GIF, WebP; text (`.txt`, `.csv`, `.md`) only if valid UTF-8 without control characters. Anything else, including SVG and HTML, is `415`. File names are reduced to a printable base name (≤255 characters).
- Downloads (`GET /attachments/{id}/download`) are for members only and send `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`; images are `inline`, everything else `attachment`.
- File consistency: the file is written before the row is inserted and removed again if the insert fails. Uploads insert under the workspace row lock that topic and workspace deletes also take, and deletes remove stored files only after commit, so neither a failed upload nor a racing delete leaves orphaned files.
- Attachment changes bump the topic's and workspace's `updated_at`.

**Integration notes:** downloads need the `Authorization` header, so the web-UI must fetch files and show them through blob URLs (a plain `<img src>` cannot send it). Link values without a scheme (`example.com`) must be prefixed with `https://` before sending.

### Search

Implemented (Phase 8): no tables; `pg_trgm` GIN indexes on `topics.title`, `topics.description`, `notes.title` and `notes.content_text`. A term matches where it starts a word (start of text, or after whitespace, `-`, `_`, `/`, `.` or `(`), ignoring case, as in the web-UI; terms are regex-escaped. Every term must match. Per term: title start 100, title word 80, tag 60, description 40, note 25; plus up to 5 for recent edits. Workspaces: name 2, description 1 per term. Ranking and limiting happen in SQL; snippets are built only for returned results. Without `workspace_id`, topics of archived workspaces are left out.

### Canvas viewport

The canvas viewport (pan offset and zoom) is distinct from topic hierarchy. It is stored **per user, per workspace** (`workspace_viewports`, primary key `(workspace_id, user_id)`), so collaborators will each keep their own view. Saving it never changes the workspace's `updated_at`.

---

## 7. Authorization and data isolation

Every resource operation enforces workspace access through membership and role (`app/modules/member/access.py`).

Examples:
- A user cannot retrieve another user's workspace by guessing its UUID.
- A topic must belong to an accessible workspace.
- A topic's parent must belong to the same workspace.
- A relationship's source and target must belong to the same workspace.
- A note or attachment must be reachable only through an authorized topic/workspace.

Do not rely on frontend filtering for security.

Centralize reusable access checks, but ensure each service operation applies the correct authorization rule.

Roles: a viewer reads everything and keeps their own view (star, archive, open, viewport, folding); an editor also changes content, renames and duplicates the workspace, and may use it as a copy source; only the owner deletes it and manages members and invites. `tests/test_permissions.py` walks every route as an outsider (404) and a viewer (403 on writes).

---

## 8. Transaction and integrity guidelines

Use database constraints wherever possible, together with service-level validation.

Use transactions for multi-step operations such as:
- Creating or moving a topic when multiple records must change.
- Deleting a topic and handling descendants, notes, attachments, and relationships.
- Replacing a topic's tag associations.
- Rotating refresh tokens.
- Batch-updating canvas positions.

Define foreign-key delete behavior deliberately. Do not rely on accidental database cascades for complex product behavior.

Repositories perform the required persistence operations and only `flush()`; services own the transaction, decide what the operation means, and `commit()` or `rollback()`. When an operation also writes files, the service must clean up any files already written if the transaction rolls back.

---

## 9. Initial API surface

All endpoints below are planned under `/api/v1`. This is an initial resource map, not a final contract.

### Authentication
- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/refresh`
- `POST /auth/logout`
- `POST /auth/register/confirm`, `POST /auth/register/resend` (`/auth/register` starts a sign-up; the account is created by `confirm`)

### Users
- `GET /users/me`
- `PATCH /users/me` (profile fields; currently `full_name`)

### Workspaces
- `POST /workspaces` (also creates the root topic; response includes `root_topic_id`)
- `GET /workspaces` (filters `archived`, `starred`, `opened`, `q`; `sort` = updated/created/name/opened; `limit`/`offset`; returns `{items, total, limit, offset}`)
- `GET /workspaces/{workspace_id}`
- `PATCH /workspaces/{workspace_id}`
- `DELETE /workspaces/{workspace_id}`
- `POST /workspaces/{workspace_id}/open`

### Members and invites
- `GET /workspaces/{workspace_id}/members` (pending invites for the owner)
- `PATCH /workspaces/{workspace_id}/members/{user_id}`, `DELETE /workspaces/{workspace_id}/members/{user_id}`
- `POST /workspaces/{workspace_id}/invites`, `POST .../invites/{invite_id}/resend`, `DELETE .../invites/{invite_id}`
- `GET /invites/{token}` (no sign-in), `POST /invites/{token}/accept`

### Topics
- `POST /workspaces/{workspace_id}/topics` (optional `parent_id`, optional `index` among siblings; default append)
- `GET /workspaces/{workspace_id}/topics` (flat list of all topics with `parent_id`, `{items, total}`; not paginated)
- `GET /topics/{topic_id}`
- `PATCH /topics/{topic_id}`
- `DELETE /topics/{topic_id}`
- `GET /topics/{topic_id}/children`
- `PATCH /topics/{topic_id}/move` (`{parent_id, index?}`; `parent_id: null` makes it top-level)

### Canvas
- `PATCH /workspaces/{workspace_id}/canvas/positions` (`{positions: [{topic_id, position_x, position_y}]}`, 1–5000 items, all-or-nothing, `204`)
- `GET /workspaces/{workspace_id}/canvas/viewport` (current user's view, or `null`)
- `PUT /workspaces/{workspace_id}/canvas/viewport` (`{x, y, zoom}`; upsert)

### Independent relationships
- `POST /workspaces/{workspace_id}/relationships`
- `GET /workspaces/{workspace_id}/relationships` (all links; the canvas needs the whole set)
- `GET /topics/{topic_id}/relationships` (links where the topic is source or target)
- `GET /relationships/{relationship_id}`
- `PATCH /relationships/{relationship_id}` (may re-point endpoints; all checks re-run)
- `DELETE /relationships/{relationship_id}`

### Notes
- `POST /topics/{topic_id}/notes`
- `GET /topics/{topic_id}/notes`
- `GET /notes/{note_id}`
- `PATCH /notes/{note_id}`
- `DELETE /notes/{note_id}`

### Tags
- `POST /workspaces/{workspace_id}/tags` (find-or-create), `GET /workspaces/{workspace_id}/tags`
- `GET /tags/{tag_id}`, `PATCH /tags/{tag_id}` (rename onto another tag's name: `409`), `DELETE /tags/{tag_id}`
- `GET /topics/{topic_id}/tags`, `PUT /topics/{topic_id}/tags` (replace, ordered, all-or-nothing)
- `POST /topics/{topic_id}/tags/{tag_id}` (append; idempotent), `DELETE /topics/{topic_id}/tags/{tag_id}` (idempotent)

### Attachments
- `POST /topics/{topic_id}/attachments` (JSON: link, image/file by URL, code), `POST /topics/{topic_id}/attachments/upload` (multipart: `file`, optional `title`, `kind`)
- `GET /topics/{topic_id}/attachments` (oldest first)
- `GET /attachments/{attachment_id}`, `PATCH /attachments/{attachment_id}` (title, value), `DELETE /attachments/{attachment_id}`
- `GET /attachments/{attachment_id}/download`

### Search
- `GET /search?q=&workspace_id=&starred=&has_notes=&has_subtopics=&recent=&tag=&limit=` returns `{terms, workspaces: [{workspace, score}], topics: [{topic, workspace, field, score, snippet, note_title}]}`

Define request and response DTOs, pagination, filtering, error formats, and status codes before treating these routes as stable public contracts.

---

## 10. Important workflows to design and test

### Create topic
1. Authenticate the user.
2. Verify access to the workspace.
3. If a parent is supplied, verify that it belongs to the same workspace.
4. Validate that the new hierarchy will not create a cycle.
5. Create the topic.
6. Commit and return the response DTO.

### Move topic
1. Verify access to the topic's workspace.
2. Verify the destination parent belongs to the same workspace.
3. Prevent self-parenting and moving a topic under its own descendant.
4. Update parent and sibling ordering transactionally.
5. Preserve notes and independent relationships.

### Delete topic
The product must explicitly choose how descendants are handled:
- Delete the entire subtree, or
- Promote children to the deleted topic's parent, or
- Ask the user to choose.

The backend contract should make the chosen policy explicit. Also define what happens to notes, attachments, tags, and independent relationships.

### Save canvas positions
Provide a batch operation rather than requiring one request per node movement. Validate that every submitted topic belongs to the specified workspace. The frontend should debounce updates and save after a drag operation or short idle period.

### Visual Map and Outline
Both views use the same topic records and hierarchy. The Visual Map additionally uses positions and independent relationships. The Outline primarily uses parent-child structure and ordering. Do not maintain separate copies of topic data for each view.

---

## 11. Error handling and API conventions

Establish these conventions during the foundation phase:

- Consistent success and error response shapes.
- Error responses go through the central handlers in `app/exceptions/handler.py` and use the shape `{message, data?, errors?}`. Validation errors are flattened to `[{field, message}]`.
- Appropriate HTTP status codes. Expected failures (for example, invalid credentials or duplicates) must return their own status codes, not be re-raised as 500s.
- Centralized exception handling.
- Validation errors that are useful to frontend developers.
- No leaking SQL, stack traces, secrets, or internal paths in production responses. Unhandled exceptions become a generic 500.
- Consistent pagination metadata.
- UTC timestamps in API responses. Store datetimes in `TIMESTAMPTZ` columns so comparisons never mix naive and aware values.
- Explicit nullability and optional-field semantics in schemas.
- Request IDs or correlation IDs for tracing errors (implemented in `app/middlewares/`).

Do not create a custom response wrapper that obscures normal HTTP semantics or makes OpenAPI schemas inaccurate. Choose a response convention and document it.

---

## 12. Performance and future growth

Start simple, but avoid design choices that make foreseeable growth unnecessarily difficult.

- Use indexes for ownership, workspace lookups, parent-child queries, and relationship endpoints.
- Avoid N+1 queries; use appropriate eager loading.
- Return flat topic collections with parent IDs when that is more efficient than deeply nested serialization.
- Support pagination and selective subtree retrieval as workspaces grow.
- Batch canvas position updates.
- Keep file storage behind the storage interface.
- Start with PostgreSQL full-text search (`tsvector` with GIN indexes, and `pg_trgm` for fuzzy matching if needed); evaluate a dedicated search engine only if measured needs justify it.
- Use optimistic concurrency controls for specific resources if concurrent editing becomes a real requirement.
- Add background processing only when there are genuine long-running tasks.

A relational database is sufficient for the initial knowledge graph. Do not add a graph database just because the UI displays connected nodes.

---

## 13. Testing strategy

Use Pytest, with tests under `tests/`, and test each layer at the appropriate level.

### Unit tests
- Service business rules.
- Hierarchy validation.
- Cycle prevention.
- Relationship validation.
- Deletion policy.
- Authorization decisions.

### Repository/integration tests
- Database constraints.
- Foreign keys.
- Query behavior.
- Transactions and rollback.
- Batch position updates.

### API tests
- Request validation.
- Response serialization.
- Authentication.
- Workspace ownership and isolation.
- Correct HTTP status codes.
- API version routing.

Prioritize negative tests: cross-workspace parent assignment, cross-workspace relationships, unauthorized access, self-parenting, cycles, and invalid moves.

---

## 14. Implementation roadmap

Do not implement the entire backend in one pass. Complete one phase, review it, and then proceed.

**Current state:** The project started from an empty `uv` scaffold; no earlier `auth`, `user`, `media` code or MySQL migrations existed. Phases 1–9 have been built: foundation, `auth`, `user`, `workspace`, `topic` (hierarchy), canvas persistence, `relationship`, `note`, `tag`, `attachment`, `search`, and production readiness (logging, brute-force protection, maintenance, deployment, backups; `docs/Operations.md`). There is no `media` module; file storage lives in `app/core/storage.py`.

### Phase 1 — Foundation
- FastAPI project with the structure in Section 4.
- Settings and environment variables (`app/core/config.py`).
- SQLModel engine and per-request sessions (`app/core/database.py`).
- Alembic wired to the app engine and `SQLModel.metadata`.
- PostgreSQL configuration (sessions forced to UTC) and a separate, auto-recreated test database.
- Common exceptions and response conventions (`app/exceptions/`).
- Modular architecture following the module template.
- `/api/v1` routing via `app/routers/v1.py` and OpenAPI grouping.
- CORS and request-ID middleware.
- Health-check endpoint (`GET /api/v1/health`, reports database status).
- Initial test setup.

**Exit criteria:** Application starts, connects to the development database, runs migrations, exposes versioned API documentation, and passes foundation tests.

### Phase 2 — Authentication and users
- User model and migrations.
- Password hashing.
- Registration and login.
- Access and refresh token lifecycle.
- Refresh-token persistence and rotation.
- Logout and token revocation.
- Current-user dependency.
- Authentication tests.

**Exit criteria:** Protected endpoints can reliably identify the current user and revoked/expired tokens are rejected.

### Phase 3 — Workspaces
- Workspace model and migration.
- Repository and service.
- Versioned routes and DTOs.
- CRUD operations.
- Ownership enforcement.
- Tests.

**Exit criteria:** An authenticated user can manage only their own workspaces.

### Phase 4 — Topics and hierarchy
- Topic model and migration.
- Self-referencing parent relationship.
- CRUD operations.
- Child retrieval.
- Move and reorder operations.
- Cycle and workspace validation.
- Tests.

**Exit criteria:** Valid hierarchies can be created and rearranged; invalid and cyclic hierarchies are rejected.

### Phase 5 — Canvas persistence
- Position fields and persistence (columns already added in Phase 4; single-topic updates via `PATCH /topics/{id}`).
- Batch position update endpoint.
- Viewport persistence after its ownership decision.
- Tests for workspace isolation and batch atomicity.

**Exit criteria:** Canvas layout survives reloads without coupling the API to a particular frontend canvas library.

### Phase 6 — Independent relationships
- Relationship model and migration.
- Relationship types and schemas.
- CRUD operations.
- Endpoint validation.
- Tests.

**Exit criteria:** Topics can be connected independently of their hierarchy, with cross-workspace and invalid connections rejected.

### Phase 7 — Notes and tags
- Note model and structured content.
- Note CRUD.
- Tag model and association.
- Filtering support.
- Tests.

**Exit criteria:** Topics support multiple notes and reusable tags.

### Phase 8 — Attachments and search
- Attachments with a storage abstraction in `core` (no separate `media` module).
- Upload and deletion workflows.
- Attachment authorization.
- Initial search across relevant entities.
- Tests.

**Exit criteria:** Files are stored outside the relational database and search respects user access.

### Phase 9 — Production readiness

Implemented: see `docs/Operations.md` (deployment, upgrades, logging, backups, maintenance, security, index and migration review, deprecation policy) and `deploy/`.
- Logging and monitoring.
- Security review.
- Database index review.
- Migration review.
- Automated test coverage.
- Deployment configuration.
- Cloud storage provider implementation.
- Backup and restore procedure.
- API deprecation policy.

### Phase 10 — Templates, sample data and copying

Implemented:
- Template catalogue as validated JSON files in `app/modules/template/data/` (ported from the
  web-UI; notes converted to TipTap JSON), served by `GET /templates` with preview positions.
- `POST /workspaces` accepts `template_id`; the server lays out the topics with the web-UI's
  tidy-tree algorithm (`app/modules/topic/layout.py`, positions identical to the web-UI's).
- A sample workspace (the "Getting started" guide) created in the transaction that creates the
  account, when the sign-up code is confirmed (`SAMPLE_DATA_ON_REGISTER`). The other templates, "Programming Knowledge Base" included, are
  only created when chosen.
- `POST /workspaces/{id}/duplicate` and `POST /workspaces/{id}/topics/copy` (paste and
  duplicate topic), sharing `app/modules/topic/copier.py`: one transaction, uploaded files
  copied (and removed again if the transaction fails), at most 5000 topics.

**Exit criteria:** The web-UI's templates, demo content, duplicate and copy/paste work through
the API in one request each, without client-side orchestration.

---

## 15. Decisions still requiring product confirmation

Do not silently assume these decisions during implementation.

| Decision | Initial recommendation | Status |
|---|---|---|
| Workspace access | Owner plus up to two editors/viewers, invited by email (Collaboration_Design.md phase 1) | Adopt |
| Notes per topic | Multiple independent notes | Proposed |
| Parent deletion | Delete the whole subtree, with the notes, attachments, tag links and relationships of every deleted topic, in one transaction | Adopt |
| Root topic on workspace creation | Created by `POST /workspaces` in the same transaction (title, icon, colour copied from the workspace; position 0,0) | Adopt |
| Top-level topics | Any number of parentless topics per workspace; none is special or protected | Adopt |
| Sibling order | Gap-free integers 0..n-1 per parent; the server renumbers siblings in the same transaction | Adopt |
| Canvas layouts | One layout initially | Proposed |
| Canvas autosave | Debounced batch autosave | Proposed |
| File storage | Local disk behind the `Storage` interface (`app/core/storage.py`), cloud-ready | Adopt |
| Tag scope | Per workspace (deleted with the workspace) | Adopt |
| Tag creation | Find-or-create: a name matching an existing tag case-insensitively returns that tag (`200`) instead of creating one (`201`) | Adopt |
| Topic tag order | Kept in the order tags were added to the topic | Adopt |
| Note content format | TipTap JSON in a JSONB column, plus a server-derived plain-text copy for search; the web-UI switches from HTML to `getJSON()` | Adopt |
| Viewport ownership | Per user, per workspace | Adopt |
| Relationship duplicates | Same two topics (either direction) + same type is a duplicate (`409`); different types between the same pair are allowed | Adopt |
| Relationship types | The web-UI's 7 fixed types (related, depends-on, uses, references, prerequisite, implements, custom); `custom` is named by its label | Adopt |
| Relationship visual style | Columns `line_style` (dashed/dotted/solid, default dashed) and `color` (palette token or null) | Adopt |
| Re-pointing relationships | `PATCH` may change source/target; all creation checks re-run | Adopt |
| Attachments module | One `attachment` module (no separate `media` module): link/image/code stored as text; files uploaded by multipart to `POST /topics/{id}/attachments/upload` (a sub-path, because one endpoint cannot document both JSON and multipart bodies), through a storage interface (local disk now, cloud later) | Adopt |
| Attachment images | URL (as today) or uploaded PNG/JPEG/GIF/WebP; SVG uploads refused | Adopt |
| Upload limits | 25 MB per file; type detected from content; PDF, Office, CSV, TXT, Markdown, PNG, JPEG, GIF, WebP, ZIP; others `415`; downloads only for workspace members | Adopt |
| Search | Server-side search with `pg_trgm` indexes (word-start matching like the web-UI, rather than stemmed `tsvector` search), workspace names and topic title/tags/description/note text, ranked title > tag > description > note, prefix matching, snippets, the web-UI's filters | Adopt |
| Content revision history | Separate future feature | Deferred |
| Refresh-token transport | JSON response body (frontend stores it) | Adopt |
| Logout effect on access tokens | Immediate (session checked on every request) | Adopt |
| Current-user endpoint | `GET`/`PATCH /users/me` only; no `/auth/me` | Adopt |
| Concurrent refresh | Strict single-use refresh tokens; the web-UI must single-flight refreshes across tabs (e.g. Web Locks API) | Adopt |
| Deployment target | Linux VM: systemd units + nginx (TLS, limits, headers); no Docker | Adopt |
| Cloud storage | Not yet: local disk, included in backups; S3-compatible provider later via the `Storage` interface | Deferred |
| Observability | JSON logs to stdout (journald) with request id, access log per request; no Sentry/Prometheus for now | Adopt |
| Brute-force protection | PostgreSQL-backed counters: failed logins per email and per IP, registrations per IP; `429` + `Retry-After` | Adopt |
| CORS credentials | Disabled (bearer tokens, no cookies) | Adopt |
| API deprecation | `Deprecation`/`Sunset`/`Link` headers for retired versions; sunset ≥ 6 months after deprecation | Adopt |
| Prototype localStorage data | Not imported: the app has no users yet; the web-UI's demo seed and "Reset demo data" are removed | Adopt |
| Sample data for new accounts | Seeded by the backend inside the registration transaction (exactly once): a "Getting started" guide (starred) | Adopt |
| Templates, duplicate, paste | Backend bulk endpoints (create from template, duplicate workspace, copy topic subtrees for paste and duplicate), one transaction each | Adopt |
| Template storage | Versioned JSON files in the repository, validated at startup; changing a template needs a deploy | Adopt |
| Tags when pasting into another workspace | Matched by name (ignoring case) in the target workspace; missing tags created with the source colour | Adopt |
| Workspace card data | Every workspace response carries `topic_count`; `GET /workspaces?preview=true` adds up to 300 topic positions per workspace for the card's mini map (computed, no columns) | Adopt |
| Topic content counts | Every topic response carries `note_count` and `attachment_count` (computed in one query per list); note and attachment bodies load per topic | Adopt |
| Global tag list | `GET /tags` lists the user's tags across active workspaces, for the command palette's tag filter | Adopt |
| Topic direction | New nullable column `topics.direction` (`left`/`right`/`up`/`down`; approved column addition): the side of its parent a topic sits on in the mind map; NULL = "right"; no backfill; set by `PATCH /topics/{id}`, not by the positions batch; bumps only the workspace's `updated_at` | Adopt |
| Uploaded files in copies | Each copy gets its own stored file (deleting either never breaks the other) | Adopt |
| Frontend state | Optimistic Zustand: apply locally, send in the background, roll back on failure | Adopt |
| Frontend IDs | Server-assigned UUIDs; the web-UI maps temporary IDs to server IDs when creates return | Adopt |
| Undo/redo | Edits undone by sending the inverse change; deletes sent after the ~6 s undo toast expires, then final | Adopt |
| Save timing | By change type: discrete actions at once (coalesced), note typing ~1–2 s after a pause (max 5 s), drags on drag end (positions batch), viewport ~2 s, deletes after the undo window; queue persisted per user; "Saving…/Saved" indicator | Adopt |
| Frontend local storage | Content in memory only; localStorage keeps the refresh token, the user-tagged queue of unsent changes and UI preferences. Logout flushes the queue, revokes the session, clears everything and signs out other tabs | Adopt |
| Media module | Not built: storage abstraction in `app/core/storage.py`, uploads in `attachment` | Adopt |
| Workspace extra fields | `is_archived`, `last_opened_at` now; `template_id` when templates exist | Adopt |
| Access to another user's resource | `404 Not Found` (existence is not revealed), not `403` | Adopt |
| List pagination | `limit`/`offset`, response `{items, total, limit, offset}` | Adopt |
| Database | PostgreSQL | Adopt |
| API versioning | URL-based `/api/v1` | Adopt |
| Project structure | Modular monolith; module template in Section 4 | Adopt |

Before finalizing the database schema, confirm the open decisions and review the proposed deletion behavior.

---

## 16. Development instructions for the AI coding assistant

Act as a senior Python and FastAPI backend architect.

Follow these instructions throughout development:

1. Work incrementally, one phase at a time.
2. Do not generate the entire backend in one response.
3. Do not assume requirements that have not been confirmed.
4. Before implementing a phase, explain its purpose, design, and affected files.
5. If a critical product or architectural decision is missing, ask one focused question before coding.
6. Prefer SQLModel and Pydantic patterns that are compatible with the selected dependency versions.
7. Keep database models (`model.py`) separate from request and response DTOs (`schema.py`).
8. Use the Repository Pattern and Service Layer consistently, following the module template in Section 4.
9. Keep routers thin.
10. Put business validation in services and persistence logic in repositories.
11. Services own transactions (`commit`/`rollback`); repositories only `flush`. Handle integrity errors explicitly.
12. Never install additional packages without asking first. Use `uv` for dependency changes.
13. Do not rename fields, add database columns, or restructure modules without explaining why and obtaining approval.
14. Prefer surgical changes over unnecessary rewrites.
15. Include relevant tests for every implemented business rule.
16. Document API contract changes and preserve `/api/v1` compatibility.
17. Do not introduce premature abstractions or microservices.
18. Explain trade-offs when multiple viable approaches exist.
19. At the end of each phase, summarize completed work, changed files, tests, and remaining work.
20. Wait for approval before moving to the next major phase.

**Starting instruction:** Begin with Phase 1 only. Review the existing foundation against this blueprint: project structure, dependency choices, API versioning arrangement, database configuration, and migration strategy. Report any gaps, propose fixes, and wait for approval. Do not start new business modules until the foundation and the existing `auth`, `user`, and `media` modules have been reviewed and approved.