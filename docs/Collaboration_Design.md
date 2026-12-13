# Workspace collaboration: backend design

**Date:** 2026-12-11
**Status:** proposed, for review
**Scope:** the API (FastAPI + PostgreSQL). The web app's half is a separate
document in the web-UI repo (`docs/superpowers/specs/2026-12-11-collaboration-design.md`);
everything the two halves share (endpoints, error codes, the live protocol) is
defined **here**.

---

## 1. What we're building and why

Today every workspace has exactly one owner and nobody else can see it. We are
turning workspaces into **collaborative** spaces:

- The owner invites people **by email**. The invite email holds a link; the
  invitee signs in (or signs up) with that address and joins.
- Each member has a role: **owner**, **editor** (can change everything inside
  the workspace) or **viewer** (read only).
- **At most 3 members per workspace, the owner included.**
- Members who have the workspace open **see each other's changes live**
  (within about a second), see **who else is there**, and which card each
  person has selected.
- **Notes are edited by one person at a time.** While someone types in a note,
  it is locked for everyone else, who see "Priya is editing this note" and the
  text updating live. The lock frees itself when they stop.
- **Every account confirms its email at sign-up:** the account is created only
  once the 6-digit code sent to that address has been entered. This is what
  makes email-bound invites safe: nobody can register with someone else's
  address and accept their invite. See §7.3.
- **An invited person sees the workspace only after clicking the link in the
  invite email** and accepting. Signing in alone shows nothing of it; there is
  no in-app list of pending invites.

### Decisions already made (by the product owner)

| Decision                              | Value                                                                                                        |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Member limit                          | 3 per workspace, **including the owner**                                                                     |
| Roles                                 | owner, editor, viewer                                                                                        |
| Who invites / removes / changes roles | **owner only**                                                                                               |
| Invites                               | by email, bound to that address, expire after **7 days**, can be cancelled; capped per day                   |
| Live map changes                      | last save wins per field (same as today's field-level PATCHes)                                               |
| Notes                                 | one editor at a time (lock), others watch live; lock frees after ~30 s idle or on disconnect                 |
| Per-person state                      | star, archive, "last opened" and folding (§3.3a) become per person                                           |
| "Last edited by"                      | on topics and notes                                                                                          |
| Removing a member                     | takes effect immediately, also on their open screen                                                          |
| Transport                             | WebSocket to our own API; workers talk through PostgreSQL `LISTEN/NOTIFY` (no Redis, no third-party service) |
| Email                                 | plain SMTP, so any provider works (Resend, Postmark, SES, Gmail…)                                            |
| Email confirmation                    | required at sign-up (6-digit code, 15 min); the account is created only when the code is entered (§7.3)      |
| Joining                               | only by clicking the invite link and accepting; no in-app invite list                                        |

### Non-goals (not in this project)

- Typing in the same note at the same time (Google-Docs style / CRDT).
- Transferring ownership, comments, an activity history, letting viewers
  duplicate a workspace. All of these fit on top later without redesign.
- Public "anyone with the link can view" sharing.
- Password reset (the SMTP setup and confirmed emails make it easy later).

### Anti-goals (would make this a failure even if it "works")

- Someone outside a workspace can read or change anything in it (including by
  guessing IDs, forwarding an invite, or keeping an old socket open after being
  removed).
- A viewer can change anything through the API, even by calling it directly.
- One slow request or a dead database connection freezes live updates for
  everyone.
- Notes text silently lost when two people are in the same note.

### Approaches considered (transport)

- **A. WebSocket to our own API + PostgreSQL LISTEN/NOTIFY between workers**:
  **chosen**. Self-contained, no new service or cost, two-way (needed for
  selection, locks), and the standard base if we ever add typing-together.
- B. One-way Server-Sent Events + polling for presence/locks: simpler server,
  but clumsy for client→server messages and a dead end for future co-typing.
- C. Hosted realtime service (Ably/Pusher): least connection code, but a paid
  third party sees workspace activity; unnecessary at 3 people per workspace.

---

## 2. How it works: the big picture

```
 Browser tab (Priya)                API worker 2                PostgreSQL
 ───────────────────                ────────────                ──────────
 PATCH /v1/topics/T  ─────────────► TopicService.update
   X-Client-Id: tab-p               ├─ check: Priya is editor+
                                    ├─ UPDATE topics …
                                    ├─ INSERT live_events (kind=topic.upserted, data=TopicRead)
                                    └─ pg_notify('live', {w, e})  ──► (delivered on COMMIT)
                                                                          │
                     ┌──────────────── every worker is LISTENing ◄───────┘
                     ▼
 API worker 1 (holds Sam's socket)  ── reads new live_events rows for workspace w
                                    ── sends {"type":"event",…} to every socket open on w
                                       (the tab that made the change gets it too, marked "mine")
 Browser tab (Sam) ◄── WebSocket ──
   applies the TopicRead to its store → card moves on screen
```

Key ideas, each explained in its own section below:

1. **Saving does not change.** Every change still goes through the existing REST
   endpoints. The WebSocket only _tells_ the other people what changed.
2. **Every successful change writes a row to `live_events`** in the same
   transaction as the change itself, and calls `pg_notify`. PostgreSQL delivers
   the notification only if the transaction commits, so nobody hears about a
   change that was rolled back.
3. **Each API worker keeps one LISTEN connection** (4 workers → 4 extra DB
   connections in total, regardless of how many people are online). When it
   hears about workspace `w`, it reads the new event rows and forwards them to
   the sockets _it_ holds for `w`.
4. **Events are numbered** (a global sequence). A browser remembers the last
   number it saw; after a reconnect it asks for everything since then, so brief
   disconnects lose nothing.
5. **Presence, selection and note locks are short-lived** and travel the same
   way, but only presence and locks are stored (in small tables) so that a
   newly connected browser can be told the current state.

---

## 3. Data model (one Alembic migration per phase)

### 3.1 `workspace_members` (phase 1)

| Column           | Type                                                 | Notes                                                                                                            |
| ---------------- | ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `workspace_id`   | uuid, PK part, FK → workspaces ON DELETE CASCADE     |                                                                                                                  |
| `user_id`        | uuid, PK part, FK → users ON DELETE CASCADE, indexed |                                                                                                                  |
| `role`           | varchar(16), CHECK in (`owner`,`editor`,`viewer`)    |                                                                                                                  |
| `color`          | smallint, CHECK 0–2                                  | the person's colour slot in this workspace; lowest free slot on join; owner = 0. The web app maps slot → colour. |
| `is_starred`     | bool, default false                                  | **moved** from `workspaces`                                                                                      |
| `is_archived`    | bool, default false                                  | **moved** from `workspaces` (archive is now "hide from _my_ list")                                               |
| `last_opened_at` | timestamptz null                                     | **moved** from `workspaces`                                                                                      |
| `created_at`     | timestamptz                                          | = joined at                                                                                                      |

Constraints: partial unique index "one owner per workspace"
(`UNIQUE (workspace_id) WHERE role = 'owner'`), and unique `(workspace_id, color)`.

**Migration:** insert one `owner` row per existing workspace (`user_id =
owner_id`, `color = 0`), copying `is_starred`, `is_archived`, `last_opened_at`;
then drop those three columns from `workspaces`. `workspaces.owner_id` stays
(it is the owner; keeping it avoids touching cascades and sample data), and the
service keeps it in step with the owner row (they never diverge because
ownership transfer is out of scope).

`workspaces` has no index on `is_archived`/`is_starred` today (only
`ix_workspaces_owner_id`). Add `workspace_members (user_id, is_archived)` for the
list query and check it with `EXPLAIN`, as in Operations.md's index review.

**Sample workspaces:** `app/modules/template/samples.py` creates workspaces at
registration with `owner_id`; it must also insert their owner member rows.

### 3.2 `workspace_invites` (phase 1)

| Column                      | Type                                            | Notes                                                          |
| --------------------------- | ----------------------------------------------- | -------------------------------------------------------------- |
| `id`                        | uuid PK                                         |                                                                |
| `workspace_id`              | uuid FK → workspaces ON DELETE CASCADE, indexed |                                                                |
| `email`                     | varchar(320), lowercase CHECK                   | the only address that can accept it                            |
| `role`                      | `editor` or `viewer`                            |                                                                |
| `token_hash`                | char(64) unique                                 | SHA-256 of the secret token; **the raw token is never stored** |
| `invited_by`                | uuid FK → users ON DELETE CASCADE               |                                                                |
| `created_at`, `expires_at`  | timestamptz                                     | `expires_at = created_at + INVITE_EXPIRE_DAYS`                 |
| `accepted_at`, `revoked_at` | timestamptz null                                |                                                                |

"Pending" = not accepted, not revoked, not expired. Partial unique index: one
pending invite per `(workspace_id, email)` (enforce "not expired" in the
service, since `now()` can't be in an index predicate).

### 3.3 `email_outbox` (phase 1)

`id`, `to_address`, `subject`, `text_body`, `html_body`, `created_at`,
`next_attempt_at`, `attempts` (int), `sent_at` null, `failed_at` null,
`last_error` (text, truncated), `invite_id` (FK null, ON DELETE SET NULL; lets the
owner see "email sent / failed" for an invite). Index on `next_attempt_at`
where `sent_at IS NULL AND failed_at IS NULL`.

### 3.4 "Last edited by" (phase 1)

Add `updated_by uuid NULL FK → users ON DELETE SET NULL` to **`topics`** and
**`notes`**. Set by exactly the writes that bump that row's `updated_at`, so
"Edited by Sam · 5 min ago" always pairs the right name with the right time.
Layout-only changes (position saves, a PATCH of only position/direction) don't
bump `updated_at` today and don't set `updated_by` either; `move` does both.
Existing rows stay null (shown as no "edited by").

### 3.3a Folding is per person (phase 1): `topic_collapsed`

Decided by the product owner: folding/unfolding a branch is **personal**, like
the viewport. One person unfolding a branch must not change anyone else's map,
and viewers must be able to fold.

| Column     | Type                                                  | Notes |
| ---------- | ----------------------------------------------------- | ----- |
| `user_id`  | uuid, PK part, FK → users ON DELETE CASCADE           |       |
| `topic_id` | uuid, PK part, FK → topics ON DELETE CASCADE, indexed |       |

A row means "this person has this topic collapsed"; no row = expanded.

- **Migration:** for every topic with `is_collapsed = true`, insert a row for
  its workspace's owner; then drop `topics.is_collapsed`.
- **Reads:** `TopicRead.is_collapsed` stays, now meaning "collapsed **for the
  caller**" (an `EXISTS` on this table in the topic read query).
- **Writes:** `PATCH /topics/{id}` with **only** `is_collapsed` needs **viewer**
  and inserts/deletes the caller's row; it doesn't bump `updated_at`, set
  `updated_by` or emit a live event. A PATCH with any other field needs editor
  as usual (it may include `is_collapsed`, applied to the caller only).
- **Copies:** topic copy and workspace duplicate give the **copying user**
  the same collapse state on the new topics as they had on the originals
  (`copier.py` copies `is_collapsed` today). Templates and samples start expanded.
- **Live events:** `TopicRead` inside events is serialised for the actor, so its
  `is_collapsed` means nothing to others: receivers **ignore** `is_collapsed`
  in events.

### 3.4a Note versions (phase 1)

Add `version integer NOT NULL DEFAULT 1` to **`notes`**, incremented by every
content/title update. `NoteRead` gains `version`; `NoteUpdate` gains an optional
`base_version`. If `base_version` is sent and differs from the stored version →
**409 `note_conflict`** with the current `NoteRead` in `data.note`. (Optional so
older clients keep working; the web app always sends it.)

Why: a note PATCH replaces the whole content. Without this check, any save made
without the lock (phase 1 has no locks at all; a save queued offline; a client
whose socket is down) could silently wipe someone else's text, which is an
anti-goal. With it, the second writer is told and their text is kept on their
screen to merge by hand.

### 3.5 `live_events` (phase 2)

| Column          | Type                                   | Notes                                                         |
| --------------- | -------------------------------------- | ------------------------------------------------------------- |
| `id`            | bigserial PK                           | global, increasing; clients use it as "last seen"             |
| `workspace_id`  | uuid FK → workspaces ON DELETE CASCADE | index `(workspace_id, id)`                                    |
| `kind`          | varchar(40)                            | see §6.4                                                      |
| `data`          | jsonb                                  | the payload (same DTOs as the REST API)                       |
| `actor_user_id` | uuid null                              | who made the change                                           |
| `client_id`     | varchar(64) null                       | which browser tab (from `X-Client-Id`)                        |
| `created_at`    | timestamptz                            | purged after `LIVE_EVENT_RETENTION_HOURS` (24) by maintenance |

Why a table and not just the NOTIFY payload: NOTIFY payloads are limited to
8000 bytes and notes can be up to 1 MB; and the table is what makes "catch up
after reconnect" possible.

### 3.6 `live_connections` (phase 2): who is online

`id` (uuid, the connection id), `workspace_id` (FK CASCADE), `user_id` (FK
CASCADE), `client_id`, `selected_topic_id` (uuid null, no FK), `connected_at`,
`last_seen_at`. Index `(workspace_id)`.

Each worker refreshes `last_seen_at` for all of _its_ connections every 30 s
(one UPDATE). A row older than 90 s is treated as gone (worker crashed) and
ignored; maintenance deletes rows older than 1 hour. On clean shutdown a worker
deletes its rows.

### 3.7 `note_locks` (phase 2)

`note_id` (uuid PK, FK → notes ON DELETE CASCADE), `workspace_id`, `user_id`,
`connection_id`, `expires_at`. One row = one lock.

---

## 4. Permissions (phase 1)

### 4.1 One access check, used everywhere

Today each module has `get_owned(id, owner_id)` that joins up to
`Workspace.owner_id`. These become **`get_accessible(id, user_id)`** that joins
`workspace_members` instead and **returns the record together with the
caller's role**. Each service then demands the level the operation needs:

```python
class Role(str, Enum):  # StrEnum needs 3.11; the project supports 3.10
    viewer = "viewer"; editor = "editor"; owner = "owner"
RANK = {Role.viewer: 1, Role.editor: 2, Role.owner: 3}

def require(role: Role | None, needed: Role, what: str) -> None:
    if role is None:                 # not a member: don't reveal it exists
        raise NotFoundError(f"{what} not found")
    if RANK[role] < RANK[needed]:
        raise ForbiddenError("You don't have permission to do this",
                             data={"code": "role_required", "role": needed})
```

- **Not a member → 404** (same as today for someone else's workspace).
- **Member without enough rights → 403** with `data.code = "role_required"`.
- The private helpers that already exist in each service (`_get_workspace`,
  `_get_topic`, `_lock_topic`, …) get a `needed: Role` parameter, so every call
  site states its level explicitly. **Every write path must pass `editor` (or
  `owner`)**; the test suite proves it (§11).

Affected modules: workspace, topic, note, relationship, tag, attachment, search
and template (about 59 lines using `get_owned`/`owner_id` across 15 files
today).

### 4.2 What each role may do

| Operation                                                                                                                                                               | Viewer | Editor | Owner                      |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ | ------ | -------------------------- |
| Read workspace, topics, notes, relationships, tags, attachments, download files                                                                                         | ✓      | ✓      | ✓                          |
| Search and the global tag list cover every workspace I'm a member of; today's archived-workspace rules stay as they are, with "archived" now meaning archived **by me** | ✓      | ✓      | ✓                          |
| Own viewport, star, archive (for me), mark opened, fold/unfold branches (for me)                                                                                        | ✓      | ✓      | ✓                          |
| See the member list                                                                                                                                                     | ✓      | ✓      | ✓                          |
| Create/update/delete/move topics, positions, notes, relationships, tags, attachments                                                                                    |        | ✓      | ✓                          |
| Copy topics **into** this workspace                                                                                                                                     |        | ✓      | ✓                          |
| Use this workspace as the **source** of a topic copy                                                                                                                    |        | ✓      | ✓                          |
| Rename / description / icon / colour of the workspace                                                                                                                   |        | ✓      | ✓                          |
| Duplicate the workspace (copy becomes **mine**, I'm its owner)                                                                                                          |        | ✓      | ✓                          |
| Invite, cancel/resend invites, change roles, remove members, see pending invites                                                                                        |        |        | ✓                          |
| Delete the workspace                                                                                                                                                    |        |        | ✓                          |
| Leave the workspace                                                                                                                                                     | ✓      | ✓      | (not allowed; must delete) |

_Builder's call (marked):_ editors may rename the workspace and duplicate it;
viewers may not use a workspace as a copy source (that would be a back door to
"viewers duplicate").

### 4.3 Workspace read model changes

`WorkspaceRead` keeps every current field (star/archive/last-opened now come
from **my** member row) and adds:

```json
"role": "owner" | "editor" | "viewer",
"owner": { "id": "uuid", "full_name": "Aditya" },
"member_count": 2,
"my_color": 0,
"last_event_id": 81234      // phase 2: newest live event of this workspace when read (null if none)
```

The web app reads the workspace (with `last_event_id`) **before** loading its
contents, then connects the socket with `since = last_event_id`. Anything that
changed in between is replayed; replaying an upsert it already has is harmless.

`GET /v1/workspaces` gains `scope=all|owned|shared` (default `all`): `owned` =
I'm the owner, `shared` = I'm editor/viewer. Existing filters (starred,
archived, opened, query, sort) apply per person.

`TopicRead` and `NoteRead` gain `updated_by: uuid | null`.

---

## 5. Members and invites API (phase 1)

All under `/api/v1`. Error bodies use the existing uniform shape; the
`data.code` values below are what the web app switches on.

### 5.1 Members

**`GET /workspaces/{id}/members`**: viewer+

```json
{
  "members": [
    { "user_id": "…", "full_name": "Aditya", "email": "a@…", "role": "owner",
      "color": 0, "joined_at": "…" }
  ],
  "invites": [
    { "id": "…", "email": "priya@…", "role": "editor", "invited_by": "…",
      "created_at": "…", "expires_at": "…",
      "email_status": "queued" | "sent" | "failed" }
  ],
  "limit": 3
}
```

`invites` is only filled for the owner (empty list for others); only pending
invites are listed.

**`PATCH /workspaces/{id}/members/{user_id}`** `{ "role": "editor" | "viewer" }`: owner.
Can't change the owner's own role (409 `owner_role_fixed`). Emits
`member.updated`.

**`DELETE /workspaces/{id}/members/{user_id}`**: the owner removes someone,
or a member removes **themselves** (leave). The owner can't be removed (409
`owner_cannot_leave`). Effects in the same transaction: delete the member row,
free their note locks, emit `member.removed`. Their open sockets are closed
(§6.6).

### 5.2 Invites (owner)

**`POST /workspaces/{id}/invites`** `{ "email": "…", "role": "editor" | "viewer" }`
→ `201 { "invite": {…}, "invite_url": "https://app/invite/<token>" }`

Under a lock on the workspace row (`for_update=True`, as topic writes already do):

1. Normalise the email (reuse `normalise_email` from the user schemas).
2. 409 `already_member` if a member has that email; 422 on `email` if it is the owner's own.
3. If a pending invite for that email exists → it is **replaced** (old one
   revoked, new token), so "invite again" = resend.
4. **Cap:** `members + pending invites (excluding the one being replaced) < 3`,
   else 409 `workspace_full` (with `data.limit = 3`). Pending invites count, so
   the owner can't invite 5 people and let the first 2 win.
5. **Daily cap:** at most `INVITES_PER_DAY` (20) invites created by this user in
   the last 24 h, else 429 with `Retry-After`.
6. Generate the token: `secrets.token_urlsafe(32)`; store only its SHA-256.
7. Insert the invite and an `email_outbox` row (§7). Return the raw link
   **once**, so the owner can also copy it if email is slow or fails.

**`POST /workspaces/{id}/invites/{invite_id}/resend`**: owner. New token, new
7-day expiry, new email; old link stops working. Same response shape.

**`DELETE /workspaces/{id}/invites/{invite_id}`**: owner. Sets `revoked_at`. 204.

### 5.3 Accepting

**`GET /invites/{token}`**: **no auth required** (the invite page shows it
before sign-in). The token is 256 bits of randomness, so it can't be guessed.

```json
{ "status": "pending" | "expired" | "revoked" | "accepted" | "full",
  "email": "priya@example.com", "role": "editor",
  "workspace": { "id": "…", "name": "…", "icon": "…", "color": "…" },
  "invited_by": { "full_name": "Aditya" } }
```

Unknown token → 404. `full` = still pending but the workspace has meanwhile
reached 3 members.

**`POST /invites/{token}/accept`**: signed in.

- 404 unknown token; 410 `invite_expired` / `invite_revoked`;
- **403 `invite_email_mismatch`** if the signed-in user's email ≠ invite email
  (a forwarded link is useless to anyone else);
- already a member → 200 with the workspace (idempotent; e.g. double click);
- 409 `workspace_full` if 3 members already;
- otherwise, under the workspace lock: insert member (lowest free colour),
  set `accepted_at`, emit `member.added` → `200 WorkspaceRead`.

---

## 6. Live updates (phase 2)

### 6.1 Endpoint and connection lifecycle

`WS /api/v1/workspaces/{workspace_id}/live`: **one socket per open workspace
per browser tab**. It is an `async def` endpoint (the rest of the API is sync
`def` and stays so).

1. **Origin check:** reject the upgrade unless `Origin` is in `CORS_ORIGINS`
   (stops other sites opening sockets with a victim's browser).
2. Accept, then wait **≤ 10 s** for the first message, which must be
   `{"type":"auth","token":"<access token>","client_id":"…","since":<last event id or null>}`.
   The token is sent as a message, **not in the URL**, so it never lands in
   nginx logs. Validate it with the same service code `get_current_user` uses.
3. Check membership (viewer+). Not a member → close **4404**.
4. Register the connection: insert `live_connections`, add it to the worker's
   in-memory hub, notify `presence.join`.
5. Send `ready` (§6.3), then catch-up events if `since` was given (§6.5).
6. Loop: read client messages; the hub pushes events.
7. On close (any reason): delete the `live_connections` row, notify
   `presence.leave`. This connection's note locks are **not** deleted at once:
   their `expires_at` becomes `least(expires_at, now() + 10 s)`. That grace
   covers note saves still in flight (they trail typing by a few seconds) so a
   network blip doesn't hand the note to someone else and then refuse the
   holder's last save. If the holder reconnects within the grace, its next
   `lock` (same user) takes it back.

**Staying authorised.** The socket remembers the token's expiry. While a socket
is open, the web app refreshes its access token shortly before it expires (it
adds a timer for this; today it only refreshes on demand) and sends a fresh
`auth` message.
Every 60 s the worker re-checks its sockets: token expired and no fresh one →
close **4401**; session revoked (signed out elsewhere) → close **4401**;
membership gone → close **4403**.

**Limits.** Inbound messages ≤ 4 KB; more than 20 messages/s from one socket →
excess dropped; at most 5 sockets per user per workspace (oldest closed with
**4409**). Uvicorn's built-in WebSocket ping (20 s) detects dead peers.

**Close codes** (the web app reacts to these):

| Code | Meaning                       | Web app does                                         |
| ---- | ----------------------------- | ---------------------------------------------------- |
| 1000 | normal                        | nothing                                              |
| 1012 | server restarting             | reconnect (with jitter)                              |
| 4401 | auth missing/expired/revoked  | refresh token, reconnect once; else sign-in flow     |
| 4403 | removed from the workspace    | leave the workspace, toast "You were removed from …" |
| 4404 | no access / workspace deleted | leave, toast                                         |
| 4409 | too many tabs                 | don't reconnect automatically                        |

### 6.2 Client → server messages

| Message                                             | Who               | Effect                                                                                                 |
| --------------------------------------------------- | ----------------- | ------------------------------------------------------------------------------------------------------ |
| `{"type":"auth","token":…,"client_id":…,"since":…}` | all               | first message; later ones just refresh the token                                                       |
| `{"type":"select","topic_id":"…"\|null}`            | all (viewers too) | updates `live_connections.selected_topic_id`, broadcasts `presence.select`. Client throttles to ≤ 4/s. |
| `{"type":"lock","note_id":"…"}`                     | editor+           | try to take the note lock (§6.7) → `lock.result` to sender, `lock` broadcast                           |
| `{"type":"renew","note_id":"…"}`                    | lock holder       | push `expires_at` out by 30 s                                                                          |
| `{"type":"unlock","note_id":"…"}`                   | lock holder       | release                                                                                                |

Unknown or malformed messages are ignored (logged at debug).

### 6.3 Server → client messages

```jsonc
// once, after auth
{ "type": "ready",
  "connection_id": "…", "role": "editor", "color": 1,
  "last_event_id": 81234,            // newest event id for this workspace right now
  "resync": false,                   // true = too far behind, reload over REST (§6.5)
  "presence": [ { "connection_id": "…", "user_id": "…", "full_name": "Sam",
                  "color": 2, "selected_topic_id": null } ],
  "locks": [ { "note_id": "…", "topic_id": "…", "user_id": "…", "connection_id": "…",
               "expires_at": "…" } ] }

// a change someone saved (see §6.4 for kinds)
{ "type": "event", "id": 81235, "kind": "topic.upserted",
  "by": "<user id>", "mine": false,   // true when this socket's client_id made it
  "data": { … } }

{ "type": "presence", "action": "join" | "leave" | "select",
  "connection_id": "…", "user_id": "…", "full_name": "…", "color": 2,
  "selected_topic_id": "…" | null }

{ "type": "lock", "note_id": "…", "topic_id": "…",   // topic_id: which card gets the badge
  "holder": { "user_id": "…", "connection_id": "…", "expires_at": "…" } | null }

{ "type": "lock.result", "note_id": "…", "ok": true | false, "holder": { … } }

{ "type": "access", "role": "viewer" }   // my role changed
```

### 6.4 Event kinds

The rule: **whenever a REST write changes what a GET would return, it emits an
event carrying the new REST representation** (the same DTOs, serialised with
`model_dump(mode="json")`). The receiving app then needs no extra request.

| Kind                                                 | `data`                                                                        | Emitted by                                                                                                                                                                                    |
| ---------------------------------------------------- | ----------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workspace.updated`                                  | shared fields of `WorkspaceRead` (name, description, icon, color, updated_at) | workspace PATCH of shared fields (not star/archive/open: those are personal)                                                                                                                  |
| `workspace.deleted`                                  | `{id}`                                                                        | workspace DELETE: **sent as a plain NOTIFY, not a `live_events` row**, because the row would be cascade-deleted with the workspace                                                            |
| `topic.upserted`                                     | `{"items":[TopicRead…]}`                                                      | create, update, positions batch, move (includes every sibling whose `sort_order` changed), tag add/remove (tag_ids), note/attachment create/delete (counts)                                   |
| `topic.deleted`                                      | `{"ids":[…]}`: the topic **and its whole subtree**                            | topic DELETE. Receivers also drop those topics' notes, attachments and relationships.                                                                                                         |
| `note.upserted` / `note.deleted`                     | `NoteRead` / `{id, topic_id}`                                                 | note writes                                                                                                                                                                                   |
| `attachment.upserted` / `attachment.deleted`         | `AttachmentRead` / `{id, topic_id}`                                           | attachment writes                                                                                                                                                                             |
| `relationship.upserted` / `relationship.deleted`     | `RelationshipRead` / `{id}`                                                   | relationship writes                                                                                                                                                                           |
| `tag.upserted` / `tag.deleted`                       | `TagRead` / `{id}` (plus `topic.upserted` for topics that had it)             | tag writes                                                                                                                                                                                    |
| `member.added` / `member.updated` / `member.removed` | member item (§5.1) / `{user_id}`                                              | members API, accept                                                                                                                                                                           |
| `resync`                                             | `{}`                                                                          | bulk operations whose result is large: **copy topics into this workspace** and anything else the builder finds that touches more than ~200 records. Receivers reload the workspace over REST. |

### 6.5 Publishing an event (the outbox pattern)

A helper in a new `app/modules/live/` module:

```python
def publish(session, workspace_id, kind, data) -> None:
    """Records a change for live delivery. Call inside the request's transaction,
    after the change is flushed. Delivered only if the transaction commits."""
    # Serialise event-writing transactions per workspace until they commit, so
    # ids within a workspace are handed out in commit order (see "Ordering").
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:w, 0))"),
                    {"w": f"live:{workspace_id}"})
    row = LiveEvent(workspace_id=workspace_id, kind=kind, data=data,
                    actor_user_id=current_actor.get(), client_id=current_client_id.get())
    session.add(row); session.flush()          # gets row.id
    session.execute(text("SELECT pg_notify('live', :p)"),
                    {"p": json.dumps({"w": str(workspace_id), "e": row.id})})
```

- `current_client_id` is a `ContextVar` set by a tiny pure-ASGI middleware from
  the `X-Client-Id` request header (≤ 64 chars of `[A-Za-z0-9_-]`, otherwise
  ignored). `current_actor` is set where `get_current_user` resolves the user.
  This avoids changing every service signature.
- Several changes in one request may publish several events; they get
  increasing ids and are delivered in that order.

**Ordering (why the advisory lock).** A `bigserial` id is assigned at insert,
not at commit. Without the lock, transaction T1 could take id 100, T2 id 101,
T2 commit first, a worker send 101 and move `last_sent` past 100, and event 100
would never be delivered (nor found by `since` catch-up). Topic, note, tag and
relationship PATCHes don't take the workspace row lock, so two members saving at
the same moment would hit this. The transaction-level advisory lock, taken in
`publish` and held until commit, makes event-writing transactions in **one
workspace** take turns from that point on, so ids per workspace follow commit
order. Different workspaces don't wait on each other. `publish` must therefore be
called **at the end** of the service method (after the change is flushed), and the
request should commit promptly after it (it already does).

**Catch-up.** In `ready`, if the client sent `since` and
`(events in this workspace with id > since) ≤ 500` and the event right after
`since` is younger than `LIVE_EVENT_RETENTION_HOURS` (checked by `created_at`,
so it doesn't depend on when maintenance last ran) and still present, the server
sends them right after `ready`, in order. Otherwise `ready.resync = true` and
the app reloads over REST. The daily maintenance run deletes older rows, so rows
may physically linger up to ~48 h; they're never _used_ past 24 h.

### 6.6 The hub: one per worker process

Started in the FastAPI **lifespan** (new; `main.py` has none today):

- **Registry:** `workspace_id → set[Connection]` (socket, user_id, role,
  client_id, token expiry, connection_id).
- **Listener task:** an `psycopg.AsyncConnection` in autocommit mode,
  `LISTEN live`, `async for n in conn.notifies()`. Payload kinds:
  - `{"w","e"}` (an event row): if this worker has sockets on `w`, read rows
    `id > last_sent[w]` for `w` in order (one query; batches of notifications
    collapse into one read), send them, update `last_sent[w]`. Reading "all
    rows after the last one sent" rather than "row e" makes delivery immune to
    out-of-order or coalesced notifications.
  - `{"w","x":"presence"|"lock"|"access"|"close"…}`: ephemeral, forwarded
    as-is (small, < 8000 bytes).
- **Own changes are echoed back, marked `mine: true`.** Every socket receives
  every event of its workspace, in id order. This is deliberate: the stream is
  then a complete, ordered history of the server's state, and applying it in
  order always ends on what the server holds. If a tab skipped its own events,
  a teammate's _older_ event arriving just after the tab's own save had
  returned would overwrite the newer value on that screen with nothing ever
  correcting it (this happens after offline catch-up, when a workspace is
  opening, or by plain timing). The cost is one extra small message per save.
- **Removal / role change:** on `member.removed` for user U, close U's sockets
  on `w` with 4403 (after sending them the event). On `member.updated`, update
  their in-memory role and send `access`. On `workspace.deleted`, close all
  sockets on `w` with 4404.
- **Never block the event loop:** every database call from async code runs via
  `anyio.to_thread.run_sync` (the sync session/engine as everywhere else) or
  the async listener connection. Sending to a slow socket must not hold up the
  others: each connection gets a bounded outgoing queue (e.g. 1000 messages)
  drained by its own task; overflow → close 1013 and the client reconnects with
  catch-up.
- **Listener failure:** if the LISTEN connection drops, reconnect with backoff
  (1, 2, 5, 10, 30 s); after reconnecting, re-read events after `last_sent[w]`
  for every workspace with sockets, so nothing is missed. (Ids per workspace follow
  commit order thanks to the advisory lock in §6.5, which is what makes "everything
  after the last one sent" correct.)
- **Heartbeat task:** every 30 s update `last_seen_at` for this worker's
  connections; every 60 s run the auth/membership re-check (§6.1).
- **Shutdown:** close every socket with **1012** (clients reconnect with
  jitter), delete this worker's `live_connections` rows and their locks.

### 6.7 Note locks

- **Take:** one statement, race-free:

  ```sql
  INSERT INTO note_locks (note_id, workspace_id, user_id, connection_id, expires_at)
  VALUES (:n, :w, :u, :c, now() + interval '30 seconds')
  ON CONFLICT (note_id) DO UPDATE
     SET user_id = EXCLUDED.user_id, connection_id = EXCLUDED.connection_id,
         expires_at = EXCLUDED.expires_at
     WHERE note_locks.expires_at < now() OR note_locks.user_id = EXCLUDED.user_id
  RETURNING note_id;
  ```

  A row returned → granted (`lock.result ok`), broadcast `lock`. No row → the
  holder is someone else (`ok:false`, with the holder). The same person in
  another tab may take it over.

- **Renew:** the holder renews every ~10 s while typing; each renew pushes
  `expires_at` to now + 30 s and broadcasts `lock` with the new expiry
  (receivers treat a lock as released once `expires_at` passes, so a crashed
  holder's lock disappears by itself).
- **Release:** `unlock` message, socket close, member removal, or note/topic
  deletion (cascade).
- **Enforced on REST too:** `PATCH`/`DELETE /notes/{id}` while another
  **user** holds an unexpired lock → **409 `note_locked`** with the holder's
  name in `data`. If nobody holds a lock (e.g. the writer has no socket), the
  write is allowed. Deleting the **topic** is allowed (editor rights win; the
  lock cascades away and the note editor shows the deletion).

---

## 7. Email (phase 1)

### 7.1 Settings (in `app/core/config.py` and `deploy/api.env.example`)

| Setting                          | Default                 | Notes                                               |
| -------------------------------- | ----------------------- | --------------------------------------------------- |
| `EMAIL_BACKEND`                  | `console`               | `console` = log the email (dev/test); `smtp` = send |
| `SMTP_HOST`, `SMTP_PORT`         | `""`, `587`             |                                                     |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | `""`                    | password is a `SecretStr`                           |
| `SMTP_SECURITY`                  | `starttls`              | `starttls` \| `ssl` \| `none`                       |
| `EMAIL_FROM`                     | `""`                    | e.g. `Lattice <invites@yourdomain.com>`             |
| `FRONTEND_URL`                   | `http://localhost:5173` | used to build `…/invite/<token>`                    |
| `INVITE_EXPIRE_DAYS`             | `7`                     |                                                     |
| `INVITES_PER_DAY`                | `20`                    | per inviting user                                   |
| `LIVE_EVENT_RETENTION_HOURS`     | `24`                    |                                                     |

Production checks (the existing `problems` list): `EMAIL_BACKEND` must be `smtp`
with host and from set; `FRONTEND_URL` must be `https://`.

### 7.2 Sending

- Uses the standard library (`smtplib`, `email.message.EmailMessage`): **no new
  dependency**. Plain-text and simple HTML bodies; the HTML has no images or
  tracking.
- **Outbox:** the invite and its `email_outbox` row are written in the same
  transaction, so an invite never exists without its email (and vice versa).
- **Send soon:** the invite endpoint adds a FastAPI `BackgroundTasks` job that
  sends that outbox row right after the response.
- **Retry:** a task in each worker's lifespan claims due rows every 60 s with
  `SELECT … FOR UPDATE SKIP LOCKED` (so 4 workers never send the same email),
  retries with backoff (1, 5, 15, 60 min), and after 5 failed attempts sets
  `failed_at`. The member list shows the owner `email_status` (`failed` →
  "Couldn't send. Resend or copy the link").
- **Email content (invite):** subject "Aditya invited you to "Product roadmap"";
  body: who invited, the workspace name, the role in plain words ("can edit" /
  "can view"), the button/link, "This invite expires on 18 Dec 2026", and "If
  you weren't expecting this, you can ignore it."

### 7.3 Confirming email at sign-up (phase 1, built first)

**Why:** the invite check compares the signed-in account's email with the
invited email, but without confirmation anyone could register with any address.
Someone who saw a forwarded invite link could register as `priya@…` before
Priya does and join in her place. Decided by the product owner: **an account
exists only once its email has been confirmed with a 6-digit code.** This also
stops anyone claiming an address that isn't theirs, and makes password reset
possible later.

*History:* the first version created the account at sign-up, unconfirmed, and
let it reach only the code screen (`403 email_unverified` everywhere else, a
`POST /auth/verify-email` endpoint, a purge of accounts never confirmed). That
left unused accounts behind for abandoned sign-ups. It was replaced by the
pending sign-up below (design:
`web-UI/docs/superpowers/specs/2026-12-11-signup-after-confirmation-design.md`);
`email_unverified`, the verify-email endpoints and `UNVERIFIED_ACCOUNT_DAYS` no
longer exist, and migration `2b7e91c4d0a5` deleted any account that never
confirmed and dropped the old codes table.

**Data:**

- `pending_signups`: `id` (UUID), `email` (normalised, **unique**: one pending
  sign-up per email), `full_name`, `password_hash` (hashed as accounts are),
  `ticket_hash` (SHA-256 of the sign-up ticket; the ticket itself is never
  stored), `code_hash` (HMAC-SHA256 of the code keyed with the pending `id`, so
  a database leak doesn't reveal codes), `code_expires_at` (15 min),
  `attempts` (wrong tries on the current code), `code_sent_at`, `expires_at`
  (`PENDING_SIGNUP_HOURS`, 24 h, after the last sign-up or resend),
  `created_at`.
- `users.email_verified_at` is set when the account is created; `UserRead`'s
  `email_verified` is therefore always `true`.

**Flow** (all endpoints without a bearer token):

1. **`POST /auth/register`** `{email, password, full_name}` → **202**
   `{signup_ticket, email, resend_in}`. **No account is created:** it saves a
   pending sign-up and queues the code email (outbox, §7.2) in the same
   transaction. The ticket is 32 random bytes, URL-safe base64; only the
   browser that signed up holds it. A confirmed account with that email →
   409 as before; the per-IP sign-up limit applies first (every attempt counts).
2. **Signing up again** with the same email updates the pending sign-up in
   place: new name, password and ticket (the old ticket stops working) and a
   new code, unless the address already got **5 codes this hour**; then no new
   code goes out and the last code sent stays valid. `resend_in` (seconds) says
   when "Resend" is allowed: up to 60 s after a code went out, or until the
   hour's budget frees up.
3. **`POST /auth/register/confirm`** `{signup_ticket, code}` → **201** with the
   usual `TokenResponse` (signed in). In one transaction it creates the user
   with `email_verified_at = now`, the sample workspaces (when
   `SAMPLE_DATA_ON_REGISTER`) and the login session, and deletes the pending
   sign-up. Wrong code (or not 6 digits) → 422 on `code`; after **5** wrong
   tries the code is spent (400 `code_spent`, ask for a new one); expired →
   400 `code_expired`; unknown, replaced or expired ticket → 400
   `signup_expired`; an account with that email appeared meanwhile → 409. Two
   confirms of one ticket at once create one account (the second gets
   `signup_expired`).
4. **`POST /auth/register/resend`** `{signup_ticket}` → 204. Replaces the
   code. At most one per **60 s** and **5 per hour** per email (429 +
   `Retry-After`); unknown or expired ticket → 400 `signup_expired`. Keeps the
   pending sign-up for another `PENDING_SIGNUP_HOURS`.
5. **Closed tab:** `POST /auth/login` for an email with no account but a live
   pending sign-up whose password matches → **403** `data.code =
   "signup_pending"` with a **new** ticket (the old one stops working),
   `email` and `resend_in`; the app continues on the code screen. No code is
   sent by this. A wrong password is an ordinary failed login (401, counted),
   so this reveals nothing to someone without the password.
6. **Clean-up:** maintenance deletes pending sign-ups past `expires_at`. An
   abandoned sign-up leaves no account, workspace or session behind.

Because every account is confirmed when it is created, `CurrentUser` and the
live socket need no confirmation check, and `GET /users/me` is an ordinary
authenticated route.

**Accepted risk (decided by the owner of the project):** anyone can sign up
with someone else's address. They can never confirm it (the code goes to the
owner), but each attempt replaces the pending sign-up (the owner's open code
screen stops working), emails the owner a code and uses one of the address's
5 codes for the hour. After 5 codes in an hour no new code goes out, but the
last one sent still works. Repeated, the owner may get no new code for up to an
hour. This is bounded to an hour and slowed by the per-IP sign-up limit; the
alternatives are worse ("first sign-up wins" lets a stranger hold the address
for a day; keeping the owner's ticket alive would let the stranger's password
become the account's).

**Invites then:** accept keeps the email-match check (403
`invite_email_mismatch`), and since every account's email is confirmed, a
match proves the person reads that mailbox. No code step at accept time. A new
invitee signs up from the invite link, enters the code and lands back on the
invite (the `next` link survives).

**Email content (code):** subject "Your Lattice code: 123456"; body: the code,
"It expires in 15 minutes", "If you didn't create an account, ignore this email."

**Settings:** `EMAIL_CODE_EXPIRE_MINUTES` (15), `PENDING_SIGNUP_HOURS` (24).

### 7.4 Operations (for Operations.md)

- Pick any SMTP provider; set SPF and DKIM DNS records for the `EMAIL_FROM`
  domain so invites don't land in spam.
- No other new services.

---

## 8. nginx and deployment (phase 2)

In `deploy/nginx.conf`, the API `location /` gets WebSocket support:

```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }   # http {} level

location / {
    # …existing proxy settings…
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
}
location ~ ^/api/v1/workspaces/[^/]+/live$ {
    # same proxy settings as /, plus:
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_read_timeout 1h;   # the 20 s pings keep it alive; this is just the ceiling
    proxy_send_timeout 1h;
}
```

- `fastapi[standard]` already brings `uvicorn[standard]` with the `websockets`
  library: **no new dependency**.
- CORS already allows any request header (`allow_headers=["*"]` in
  `app/middlewares/__init__.py`), so `X-Client-Id` needs no CORS change.
  **Deploy order:** backend before the web app for each phase.
- The existing pure-ASGI middlewares already pass non-HTTP scopes through
  (`if scope["type"] != "http"`); the new `X-Client-Id` middleware does the same.
- `--timeout-graceful-shutdown 30` stays; the lifespan shutdown closes sockets
  with 1012 first, so restarts don't wait on them.
- Database connections: +1 per worker (the listener) → at most 64 with today's
  pool settings, under PostgreSQL's default 100.

---

## 9. Load and cost (for the record)

- No new paid service; email provider free tiers cover invite volume.
- An idle socket costs tens of KB of memory and a ping every 20 s; 300 online
  people ≈ 10–20 MB across workers.
- Each save adds one small row insert + one NOTIFY.
- Events go only to the (at most 2) other members who have the workspace open.
- It starts to matter at several thousand simultaneous users; the answer then
  is more/bigger servers (they all share the one PostgreSQL), not a redesign.

---

## 10. Maintenance additions (`python -m app.maintenance`, runs daily at 03:30)

Purge: `live_events` older than `LIVE_EVENT_RETENTION_HOURS`; `live_connections`
with `last_seen_at` older than 1 h; expired `note_locks` (both are already
ignored by the live code once stale, so the daily cycle is only housekeeping); invites expired or
revoked more than 30 days ago; `email_outbox` rows sent or failed more than 30
days ago.

---

## 11. Testing (pytest, real PostgreSQL as today)

**Permissions (phase 1), the most important tests:**

- A parametrised test that walks **every route in the app** (from
  `app.routes`) and, for each write method, calls it as a **viewer** → must get
  403, and as a **non-member** → 404. New routes are covered automatically; a
  route that is deliberately open (e.g. `GET /invites/{token}`) is listed in an
  explicit allow-list in the test.
- Reads as viewer succeed; writes as editor succeed; owner-only operations
  (invites, roles, remove, delete) are 403 for editors.
- Star/archive/open by one member don't change another member's view.
- Search and the global tag list include shared workspaces; archived handling
  matches today's behaviour, using my own archive flag.

**Folding:** a viewer can fold with a PATCH of only `{is_collapsed}`, and it
changes only their own view; another member's `is_collapsed` is unaffected; a
viewer's PATCH with `is_collapsed` plus another field → 403; copies carry the
copier's state.

**Note versions:** stale `base_version` → 409 `note_conflict` with the current
note; matching version → saved and version + 1; no `base_version` → saved.

**Sign-up confirmation** (`tests/test_signup.py`): register creates no user,
only a pending sign-up, and queues a code email; the right code creates the
confirmed user, its sample workspace and a session; wrong code, 5 wrong tries
(spent), expired code, expired sign-up (`signup_expired`); resend limits
(60 s / 5 per hour); re-registering replaces the pending sign-up and kills the
old ticket; the accepted risk (a sixth re-registration in an hour sends no
code, the code already sent still confirms, `resend_in` gives the wait);
register over a confirmed account → 409; login with a pending sign-up (right
password → `signup_pending` with a new ticket, wrong → 401); maintenance
purges expired pending sign-ups; the migration drops the old codes table and
removes accounts that never confirmed.

**Invites:** cap counts pending invites; re-invite replaces; accept with wrong
email → 403; expired/revoked → 410; accept twice → 200 once member; accept
when full → 409; daily cap → 429; raw token never stored (only hash);
removing a member frees a slot.

**Email:** console backend captures messages in tests; outbox retry/backoff;
two concurrent claimers never send the same row (SKIP LOCKED).

**Live (phase 2)** with Starlette's `TestClient.websocket_connect`:

- auth as first message; bad/missing token → 4401; non-member → 4404; bad Origin rejected.
- Two clients on one workspace: a REST change by A arrives at B as the right
  event kind with the REST DTO; A's own tab (same `X-Client-Id`) doesn't get it.
- Rolled-back change → no event.
- Reconnect with `since` gets exactly the missed events; too far behind → `resync`.
- Remove member while connected → event then close 4403; role change → `access`.
- Note lock: second user denied; holder renews; expiry frees it; REST PATCH by
  non-holder → 409 `note_locked`; disconnect releases.
- Cross-worker delivery: a test that publishes through a _second_ hub instance
  (separate LISTEN connection) proves NOTIFY fan-out.

---

## 12. Phases

**Phase 1: sharing without live updates** (useful on its own). Build order
inside it: email sending (§7.1–7.2) → **email confirmation at sign-up (§7.3)**
→ members, roles and permissions → invites.
§3.1–3.4, §4, §5, §7, §10 (invite/outbox purge), tests. After it, people can be
invited, roles are enforced, and changes show up for others on reload.

**Phase 2: live collaboration:** §3.5–3.7, §6, §8, §10 (live purges), tests.

Each phase ends with `Frontend_API_Integration.md` updated with the new
endpoints, fields, error codes and (phase 2) the live protocol, as the existing
guide does for everything else.

---

## 13. Left to the builder

- Module layout (suggested: `app/modules/member/` for members+invites,
  `app/modules/live/` for hub, endpoint, events, locks, `app/core/email.py`).
- Exact SQL of the list query and its indexes, checked with `EXPLAIN`.
- Event batching details, queue sizes, log messages.
- Email wording and HTML layout (plain, no images).
- Whether `publish` is called from services directly or via a small per-module
  helper, as long as **every** write path publishes (a test asserts that each
  write route produces at least one event or is on an explicit "no event"
  list, mirroring the permission test).

## 14. Builder's calls already made (review these)

1. Editors can rename/re-icon the workspace and duplicate it; viewers can't be a copy source.
2. Archive becomes per person ("hide from my list"); only the owner deletes.
3. The same person in another tab can take over their own note lock.
4. Pending invites count toward the 3-member limit.
5. `GET /invites/{token}` needs no sign-in (shows who invited you before you sign up).
6. Copy-topics-into-workspace sends a `resync` instead of individual events.
7. Notes get a version number; a save based on an older version is refused
   (409 `note_conflict`) instead of overwriting.
8. Moving cards around doesn't set "last edited by" (layout isn't an edit, same
   as it doesn't change `updated_at` today).
9. Every socket gets its own changes back (`mine: true`) so each screen
   converges on the server's state; see §6.6.
10. A dropped connection keeps its note locks for a 10 s grace.
11. No account exists until the sign-up code is entered: sign-up stores a
    pending sign-up reached only through a private ticket; signing up again
    with the same email replaces it (prevents squatting), and signing in with
    its password hands back a new ticket. Accepted risk: anyone can re-register
    an address, which replaces its pending sign-up; after 5 codes in an hour no
    new code goes out, but the last one sent still works (§7.3).
