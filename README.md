# Visual Knowledge Workspace — Backend

FastAPI modular monolith backed by PostgreSQL. Architecture and roadmap:
[`docs/Backend_Architecture_Blueprint.md`](docs/Backend_Architecture_Blueprint.md).

## Requirements

- Python 3.10 and [uv](https://docs.astral.sh/uv/)
- PostgreSQL 14+ with a role that has `CREATEDB` (needed for the test database)

## Setup

```bash
uv sync                      # create .venv and install locked dependencies
cp .env.example .env         # then fill in the database credentials
createdb note_master_db      # or: CREATE DATABASE note_master_db; as the app role
uv run alembic upgrade head  # apply migrations
```

## Run

```bash
uv run fastapi dev           # http://127.0.0.1:8000, auto-reload
```

- API base path: `/api/v1`
- Interactive docs (per version): http://127.0.0.1:8000/api/v1/docs (also `/api/v1/redoc`, `/api/v1/openapi.json`)
- Health check: `GET /api/v1/health`

## Test

```bash
uv run pytest
```

Tests recreate `<DATABASE_NAME>_test` on every run, apply the Alembic migrations to
it, and roll back each test's transaction.

## Migrations

```bash
uv run alembic revision --autogenerate -m "describe change"   # review the file before applying
uv run alembic upgrade head
```

New model modules must be imported in `alembic/env.py` so autogenerate sees them.

## Production

Deployment (systemd + nginx), upgrades, logs, backups/restore, maintenance, the security
review and the API deprecation policy are in [docs/Operations.md](docs/Operations.md); the
service, timer, nginx and backup files are in `deploy/`. Periodic cleanup:
`uv run python -m app.maintenance`.

## Conventions

- API versions are listed in `API_VERSIONS` (`app/main.py`); each `app/routers/vN.py` owns its
  `/api/vN` prefix and gets its own docs.
- Success responses return the resource DTO directly; errors return
  `{"message": str, "data"?: any, "errors"?: [{"field", "message"}]}`.
- List endpoints paginate with `limit`/`offset` and return `{items, total, limit, offset}`.
- A resource owned by another user returns `404` (its existence is not revealed).
- Business-rule violations tied to a field (e.g. a topic move that would create a cycle) return
  `422` with the same `errors: [{field, message}]` shape as schema validation.
- Every response carries an `X-Request-ID` header (an incoming one is reused if well-formed).
- Database sessions run in UTC; timestamps are stored as `TIMESTAMPTZ`.
- Uploaded files are stored under `UPLOAD_DIR` (default `upload/`, git-ignored); at most
  `MAX_UPLOAD_BYTES` (25 MB) each, type detected from the content. Downloads need the
  `Authorization` header (fetch them and use blob URLs in the browser).
- Failed logins are limited per email and per client address, registrations per address
  (`429` with `Retry-After`); see `.env.example` for the limits.
- Logs: readable text in development, JSON lines in production, one access line per request.
- Search uses the `pg_trgm` extension, which the migrations enable (the database owner can,
  on PostgreSQL 13+).
- Templates are JSON files in `app/modules/template/data/`, validated when the app starts.
  New accounts get sample workspaces (`SAMPLE_DATA_ON_REGISTER`, on by default; off in tests).

## Authentication

| Endpoint | Body | Result |
|---|---|---|
| `POST /api/v1/auth/register` | JSON `{email, password, full_name}` | `201` user |
| `POST /api/v1/auth/login` | form `username` (email), `password` | `{access_token, token_type, expires_in, refresh_token, refresh_token_expires_in}` |
| `POST /api/v1/auth/refresh` | JSON `{refresh_token}` | new token pair; the old refresh token is spent |
| `POST /api/v1/auth/logout` | JSON `{refresh_token}` | `204`; the session's access and refresh tokens stop working |
| `GET`/`PATCH /api/v1/users/me` | `Authorization: Bearer <access_token>` | current user's profile |

Refresh tokens are single-use. Presenting one that was already used revokes its whole
session (treated as a stolen token), so a client must never refresh twice in parallel
with the same token.

**Frontend requirement:** run at most one refresh at a time, across all tabs (for example with
`navigator.locks.request("auth-refresh", ...)`), and have the other requests wait for the new token.

