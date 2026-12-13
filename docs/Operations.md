# Operations Guide

How to deploy, run, back up and upgrade the API on a Linux VM (systemd + nginx, no
Docker), plus the Phase 9 reviews: security, indexes, migrations and API deprecation.
Files referenced here live in `deploy/`.

## 1. Server layout

| What | Where |
|---|---|
| Code and virtualenv | `/opt/note-maker/backend` (`.venv` created by `uv sync`) |
| Settings | `/etc/note-maker/api.env` (from `deploy/api.env.example`; `root:notemaker`, mode `640`) |
| Uploaded files | `/var/lib/note-maker/upload` (`notemaker`, mode `750`) |
| Backups | `/var/backups/note-maker` (`notemaker`, mode `700`) |
| Service user | `notemaker` (no login shell) |

Requirements: PostgreSQL 13+ (for the trusted `pg_trgm` extension; the database
owner enables it during migrations), Python 3.10+, `uv`, nginx, `pg_dump`/`pg_restore`
of the same major version as the server.

## 2. First installation

```bash
sudo useradd --system --home /opt/note-maker --shell /usr/sbin/nologin notemaker
sudo mkdir -p /opt/note-maker /etc/note-maker /var/lib/note-maker/upload /var/backups/note-maker
sudo chown -R notemaker:notemaker /opt/note-maker /var/lib/note-maker /var/backups/note-maker
sudo chmod 750 /var/lib/note-maker/upload && sudo chmod 700 /var/backups/note-maker

# Database and role (the role owns the database, so it can enable pg_trgm)
sudo -u postgres createuser --pwprompt note_master
sudo -u postgres createdb --owner note_master note_master_db

# Code
sudo -u notemaker git clone <repository> /opt/note-maker/backend
cd /opt/note-maker/backend
sudo -u notemaker uv sync --frozen --no-dev

# Settings: copy, fill in, protect
sudo cp deploy/api.env.example /etc/note-maker/api.env
sudo chown root:notemaker /etc/note-maker/api.env && sudo chmod 640 /etc/note-maker/api.env
sudoedit /etc/note-maker/api.env

# Schema
sudo -u notemaker sh -c 'set -a; . /etc/note-maker/api.env; set +a; exec .venv/bin/alembic upgrade head'

# Services
sudo cp deploy/note-maker-*.service deploy/note-maker-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now note-maker-api note-maker-maintenance.timer note-maker-backup.timer

# nginx (after obtaining a certificate, e.g. certbot certonly --nginx -d api.example.com)
sudo cp deploy/nginx.conf /etc/nginx/sites-available/note-maker-api
sudo ln -s ../sites-available/note-maker-api /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

curl -fsS https://api.example.com/api/v1/health
```

The app refuses to start in production with unsafe settings (relative `UPLOAD_DIR`,
`*` in `CORS_ORIGINS`, `DATABASE_ECHO` on). API docs are off in production unless
`EXPOSE_DOCS=true`.

## 3. Upgrades and rollback

```bash
cd /opt/note-maker/backend
sudo systemctl start note-maker-backup          # fresh backup first
sudo -u notemaker git fetch && sudo -u notemaker git checkout <release tag>
sudo -u notemaker uv sync --frozen --no-dev
sudo -u notemaker sh -c 'set -a; . /etc/note-maker/api.env; set +a; exec .venv/bin/alembic upgrade head'
sudo systemctl restart note-maker-api           # workers finish in-flight requests (30 s)
curl -fsS https://api.example.com/api/v1/health
```

Migrations run before the restart, so they must work with the code still running:
add columns/tables first and remove old ones in a later release (expand, then
contract). Every migration has a tested downgrade (`tests/test_migrations.py`).

Rollback: check out the previous tag, `uv sync`, then
`alembic downgrade <previous revision>` **only if** the new migration must be undone
(downgrades that drop tables lose the data written since), and restart. When in
doubt, restore the backup taken before the upgrade (section 5).

## 4. Logs and monitoring

- Logs go to stdout → journald: `journalctl -u note-maker-api -f`. In production
  each line is JSON: `time`, `level`, `logger`, `message`, `request_id`, plus fields
  such as `method`, `path`, `status`, `duration_ms`, `client`, `user_id` on access lines
  (`logger: app.access`). Ship them to a log platform from journald if needed.
- Every response has `X-Request-ID` (nginx generates one per request); search the
  logs for it to follow one request, including its error traceback.
- Never logged: request bodies, tokens, the `Authorization` header, query strings,
  and invite tokens (paths under `/api/v1/invites/` are logged as `/api/v1/invites/***`).
- Health: `GET /api/v1/health` returns `200 {"status":"ok"}` or `503` when the
  database is unreachable. Point an uptime monitor at it.
- Worth alerting on: health failures, `level: ERROR` lines (unhandled errors), many
  `status: 429` (attacks), disk use of the upload and backup directories, failed
  `note-maker-backup.service` runs (`systemctl --failed`), and `Gave up sending email`
  errors (logger `app.email`: SMTP is down or refusing).

## 5. Backups and restore

`note-maker-backup.timer` runs `deploy/backup.sh` nightly: a `pg_dump` (custom format)
and a `tar.gz` of the upload directory, with SHA-256 checksums, kept 14 days
(`RETENTION_DAYS`). **Copy `/var/backups/note-maker` off the server** (rsync to another
machine, or object storage): a backup on the same disk does not survive that disk.

Restore (tested: row counts, note content, uploaded files and search all come back):

```bash
sudo systemctl stop note-maker-api
sudo -u notemaker ENV_FILE=/etc/note-maker/api.env /opt/note-maker/backend/deploy/restore.sh /var/backups/note-maker/<timestamp>
sudo -u notemaker sh -c 'set -a; . /etc/note-maker/api.env; set +a; exec .venv/bin/alembic upgrade head'   # if the code is newer
sudo systemctl start note-maker-api
```

`restore.sh` verifies the checksums first, replaces the database objects, and moves
the current upload directory aside instead of deleting it. Practise a restore into a
scratch database regularly; an untested backup is not a backup.

## 6. Maintenance

`note-maker-maintenance.timer` runs `python -m app.maintenance` daily. It deletes
refresh tokens expired over a day ago and sessions left without tokens, brute-force
counters older than a day, pending sign-ups past their expiry (`PENDING_SIGNUP_HOURS`,
24, after the last sign-up or code resend; summary key `pending_signups`), invites
expired or cancelled over 30 days ago, outbox emails sent or given up on over 30 days
ago, live events older than `LIVE_EVENT_RETENTION_HOURS` (24), live connection rows not
seen for an hour (left by a worker that crashed), lapsed note locks, and stored files no
attachment references (older than an hour, so uploads still committing are safe). It
prints a JSON summary. In development, run it with `uv run python -m app.maintenance`.

A pending sign-up is not an account: `POST /auth/register` only stores it and emails a
code, and the account (with its sample workspace) is created when the code is entered.
An abandoned sign-up therefore leaves nothing but its `pending_signups` row. (Before
migration `2b7e91c4d0a5`, accounts were created unconfirmed at sign-up and purged after
`UNVERIFIED_ACCOUNT_DAYS`; that migration deleted any account that never confirmed, with
its data, and dropped the old codes table. The setting no longer exists.)

## 6a. Email

Sign-up codes (6 digits, valid for `EMAIL_CODE_EXPIRE_MINUTES`, 15) and workspace
invites are sent by email over SMTP (standard library, no extra service). Settings: `EMAIL_BACKEND=smtp`, `SMTP_HOST`,
`SMTP_PORT`, `SMTP_SECURITY` (`starttls`, `ssl` or `none`), `SMTP_USERNAME`,
`SMTP_PASSWORD`, `EMAIL_FROM`, and `FRONTEND_URL` (invite links point there). The API
refuses to start in production without them.

- Pick any SMTP provider, and set **SPF and DKIM** DNS records for the `EMAIL_FROM`
  domain, or invites and codes land in spam.
- Every message goes through the `email_outbox` table, written in the same
  transaction as the code or invite. It is sent right after the response; each API
  worker also checks the outbox every minute and retries failures after 1, 5, 15 and
  60 minutes, giving up after 5 attempts (`failed_at`; the owner sees "failed" on the
  invite and can resend or share the link). Rows are claimed with `FOR UPDATE SKIP
  LOCKED`, so the workers never send one message twice.
- What is stuck: `SELECT to_address, subject, attempts, last_error FROM email_outbox
  WHERE sent_at IS NULL ORDER BY created_at;`
- Development uses `EMAIL_BACKEND=console`: messages (including sign-up codes) are
  written to the API's log instead of being sent.

## 6b. Live updates (WebSockets)

An open workspace keeps a WebSocket to `/api/v1/workspaces/{id}/live` (one per browser
tab). Changes are still saved over REST; each change also writes a `live_events` row
and a PostgreSQL `NOTIFY live`, in the same transaction.

- **Each API worker holds one extra database connection** that does `LISTEN live`,
  so 4 workers use 4 more connections than before. If it drops, the worker logs
  "LISTEN connection lost" and reconnects (after 1, 2, 5, 10, then every 30 s); open
  sockets miss nothing, because events are read from the table by id.
- **nginx** must pass the upgrade through: `deploy/nginx.conf` has a `location` for
  `…/live` with `Upgrade`/`Connection` headers and 1-hour timeouts (uvicorn pings every
  20 s). Without it, the web app still works but shows others' changes only on reload.
- **Restarts:** sockets close with code 1012 and the web app reconnects and catches up.
  A restart needs no extra steps.
- **Who is connected:** `SELECT w.name, u.email, c.connected_at, c.last_seen_at FROM
  live_connections c JOIN workspaces w ON w.id = c.workspace_id JOIN users u ON u.id =
  c.user_id ORDER BY c.connected_at;` (`last_seen_at` is refreshed every 30 s; rows older
  than 90 s are ignored and purged by maintenance.)
- **Event volume:** `SELECT count(*), min(created_at) FROM live_events;`. Events are kept
  for `LIVE_EVENT_RETENTION_HOURS` (24); a socket further behind than that reloads the
  workspace.
- Logs: logger `app.live` ("can't keep up; closing it" means a client was too slow and was
  closed with 1013; it reconnects).

## 7. File storage

Files stay on local disk (`UPLOAD_DIR`) for now, by decision; they are included in
the backups. The `Storage` interface (`app/core/storage.py`) allows adding a cloud
provider (for example S3-compatible) later without touching the attachment code. With
more than one API server, the upload directory must be shared or moved to a cloud
provider first.

## 8. Security review (Phase 9)

Checked, with tests:

| Area | State |
|---|---|
| Authentication | Every endpoint except register (with its confirm and resend)/login/refresh/logout/health and the invite preview requires a bearer token (tested per module). No account exists until the emailed sign-up code is entered: register stores a pending sign-up reachable only through a private ticket (stored as SHA-256), the code is stored as an HMAC (5 wrong tries, 15 min, at most 1 a minute and 5 an hour per email), and confirming creates the confirmed account atomically. Access tokens 15 min; the login session is checked on every request, so logout and token-reuse revocation take effect immediately. |
| Authorisation | A workspace's resources are reachable only by its members (`404` for anyone else); every lookup joins to `workspace_members` and returns the caller's role, and each operation demands viewer, editor or owner (`403 role_required`). A test walks every route as an outsider (404) and as a viewer (403 on every write). |
| Invites | 256-bit random link tokens, stored only as SHA-256 and kept out of the logs; bound to one email address; expire after 7 days; at most 20 a day per user and 3 people per workspace (pending invites count). |
| Tokens | HS256 with the algorithm pinned and required claims; separate access/refresh secrets (≥32 characters, must differ); refresh tokens single-use, stored hashed, reuse revokes the session. |
| Passwords | Argon2 (pwdlib), 8–128 characters; unknown emails cost the same time as wrong passwords. |
| Brute force | Failed logins limited per email (5 / 15 min) and per client address (20 / 15 min), registrations per address (10 / hour); `429` with `Retry-After`. Counted in PostgreSQL, so all workers share the counts; per-email attempts are serialised (advisory lock). |
| Input | Schemas forbid unknown fields and bound every string, list and document; request bodies capped at 26 MB (middleware and nginx). |
| Injection | Only bound parameters; search terms are regex-escaped and bound. |
| Files | Type detected from content (no SVG/HTML), random storage keys, sanitised names, owner-only downloads with `nosniff` and a sandboxing CSP. |
| Errors | Uniform bodies; unhandled errors return a generic 500 and log the traceback with the request id. |
| Transport and headers | TLS, HSTS, `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy` in nginx; `X-Forwarded-For` is set (not appended) by nginx and only trusted from 127.0.0.1. |
| CORS | Explicit origins only; credentials disabled (bearer tokens need no cookies). |
| Configuration | Unsafe production settings refused; docs off in production; secrets only in `api.env` (mode 640) and `.env` (git-ignored). |

Accepted trade-offs and open items:
- `POST /auth/register` answers `409` for a registered email (the web-UI needs it);
  the per-address limit slows down probing.
- Anyone can sign up with someone else's address. They can't confirm it (the code goes
  to the owner), but each attempt replaces the pending sign-up (the owner's open code
  screen stops working) and uses one of the address's 5 codes for the hour; after 5 codes
  in an hour no new code goes out, but the last one sent still works. Accepted by the
  owner of the project: bounded to an hour and slowed by the per-address limit
  (`docs/Collaboration_Design.md` §7.3).
- `POST /auth/login` with the right password for an email that has only a pending
  sign-up answers `403 signup_pending` with a new ticket; a wrong password gets the
  normal `401`, so this reveals nothing without the password.
- The per-email limit lets someone who knows an email delay that user's logins for up
  to 15 minutes. Lower the window or rely on the per-address limit if that matters.
- Not built yet (product features): password reset, MFA.
- `GET /invites/{token}` needs no sign-in, so a leaked link shows who invited whom to
  which workspace (not its contents). Joining still needs that exact email address.
- Dependency audit: run `uvx pip-audit` (or GitHub Dependabot) regularly; not part of
  the project's dependencies.
- Test coverage is not measured (`pytest-cov` was not adopted); every module has
  API, validation, isolation and database-constraint tests.

## 9. Index and migration review (Phase 9)

- Every foreign key has an index on its leading column (PostgreSQL does not create
  them); `tests/test_operations.py` fails if a new one is missing.
- Query paths are indexed: membership (`workspace_members (user_id, is_archived)`,
  checked with `EXPLAIN`), owner lookups, topic hierarchy and order, relationships per
  topic, tags per topic and per tag, notes/attachments per topic, throttle counters
  (`kind, email|ip, created_at`), and search (`pg_trgm` GIN on topic and note text).
- `tests/test_migrations.py`: models and migrations in sync, a single head, every
  revision has a downgrade, and the whole chain downgrades to an empty database and
  upgrades again.

## 10. API versioning and deprecation policy

- The path carries the major version (`/api/v1`). Within a version only backward-
  compatible changes ship: new endpoints, new optional request fields, new response
  fields, new enum values clients are told to tolerate. Clients must ignore unknown
  response fields.
- Breaking changes (removed or renamed fields, changed meaning or types, stricter
  validation, removed endpoints) go into a new version (`app/routers/v2.py`, added to
  `API_VERSIONS`), served alongside the old one.
- Retiring a version: add it to `DEPRECATED_VERSIONS` in `app/main.py`. Every response
  of that version then carries `Deprecation` (RFC 9745), `Sunset` (RFC 8594) and a
  `Link` to the migration guide. Announce it in the changelog the same day.
- The sunset date is at least **6 months** after deprecation. Watch the access log for
  remaining traffic to the old version before removing it; after the sunset date its
  router is removed and its paths return `404`.
