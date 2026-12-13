# Frontend Integration, Part 2: Workspaces and Content

How the web-UI (`../web-UI`) moves its data from `localStorage` to this API: workspaces,
templates, topics, the canvas, relationships, notes, tags, attachments and search.

Read **Part 1 (`Frontend_Auth_Integration.md`) first**. This part uses its `request()` client,
`ApiError`, `isAbort()`, the `beforeSignOut` / `onSignOut` hooks and the signed-in user's ID.

> Request and response examples were captured from the running API. If the API changes,
> update this document in the same commit.

---

## Contents

1. [Decisions this document implements](#1-decisions-this-document-implements)
2. [How the pieces fit](#2-how-the-pieces-fit)
3. [Wire types and mapping](#3-wire-types-and-mapping)
4. [Local IDs and server IDs](#4-local-ids-and-server-ids)
5. [The change queue](#5-the-change-queue)
6. [Loading data](#6-loading-data)
7. [Undo and redo](#7-undo-and-redo)
8. [Workspaces and templates](#8-workspaces-and-templates)
9. [Topics and the canvas](#9-topics-and-the-canvas)
10. [Copy, paste and duplicate](#10-copy-paste-and-duplicate)
11. [Relationships](#11-relationships)
12. [Notes](#12-notes)
13. [Tags](#13-tags)
14. [Attachments](#14-attachments)
15. [Search and the command palette](#15-search-and-the-command-palette)
16. [Several tabs and devices](#16-several-tabs-and-devices)
17. [Error handling reference](#17-error-handling-reference)
18. [What to delete from the prototype](#18-what-to-delete-from-the-prototype)
19. [Implementation order and test checklist](#19-implementation-order-and-test-checklist)
20. [Endpoint reference](#20-endpoint-reference)
21. [Sharing: members, invites and roles](#21-sharing-members-invites-and-roles)
22. [Live updates: one socket per open workspace](#22-live-updates-one-socket-per-open-workspace)

---

## 1. Decisions this document implements

All recorded in section 15 of `Backend_Architecture_Blueprint.md`.

| Topic | Decision |
|---|---|
| State | **Optimistic Zustand.** `knowledge-store` stays the in-memory cache the UI reads. Every action changes it at once; the change queue sends the API call in the background; a change the server rejects is rolled back by reloading the workspace. No new dependency. |
| IDs | **The server assigns IDs.** New records get a temporary local ID (`tmp_…`). The queue maps it to the server's ID when the create returns. Store keys never change (section 4). |
| Saving | **By kind of change**: discrete actions after 250 ms (merged if repeated), note text 1.5 s after typing stops (at most every 5 s), drags once at drag end, the viewport 2 s after it stops, deletes when the 6 s undo window closes. |
| Unsent changes | Kept in a queue saved to `localStorage` under the user's ID, so a reload or crash sends them later instead of losing them. A "Saving… / Saved" indicator shows the state. |
| Undo | Edits are undone by sending the opposite change. Deletes wait 6 s; Undo (toast or Ctrl+Z) cancels the waiting delete. After that a delete is final and leaves the undo stack. |
| Content in the browser | Memory only. `lattice:knowledge` is no longer persisted. |
| Workspace data | Loaded when a workspace opens: topics, relationships, tags, viewport. Notes and attachments load per topic, when its details panel opens. Topics carry `note_count` and `attachment_count` for the badges. |
| Workspace cards | `topic_count` on every workspace; `GET /workspaces?preview=true` adds up to 300 topic positions per workspace for the mini map. |
| Templates, duplicate, paste | Server endpoints, one request each (`template_id`, `/duplicate`, `/topics/copy`). |
| Search | Server-side (`GET /search`); the palette's tag filter uses `GET /tags`. |
| Sample data | Created by the server at registration. "Reset demo data" is removed (Part 1). |
| Sharing | A workspace has an owner and up to two editors or viewers, invited by email (section 21). Star, archive, "last opened", folding and the viewport are **per person**. Others' changes appear on reload; live updates come later. |
| Note conflicts | Every note has a `version`; saves send `base_version`, and a save based on an older version is refused (`409 note_conflict`) instead of overwriting someone else's text (section 12). |

---

## 2. How the pieces fit

```text
 components ──read──► knowledge-store (Zustand, memory)  ◄──apply── loaders (GET on open)
     │                        ▲
     └──actions──► store action: 1. update the store at once
                                  2. sync.enqueue(op)  ─► change queue ─► request() ─► API
                                  3. history.push(command)        │
                                                                    ├─ create returned: ids.map(tmp → server)
                                                                    ├─ rejected: reload workspace + toast
                                                                    └─ offline: wait, retry, keep in localStorage
```

New files (suggested names):

```text
src/
├── lib/api/types.ts        # + the wire types in section 3 (Part 1 created this file)
├── lib/api/endpoints.ts    # typed GET helpers (section 6) and uploads (section 14)
├── data/mappers.ts         # API ⇄ domain conversion (section 3)
├── data/loaders.ts         # loadWorkspaceList, loadWorkspace, loadTopicContent (section 6)
├── sync/ids.ts             # local ⇄ server ID map (section 4)
├── sync/queue.ts           # the change queue (section 5)
├── sync/status.ts          # "Saving… / Saved" state (section 5)
└── components/app/save-indicator.tsx
```

The store's actions keep their names and signatures, so most components don't change. Each
action gains step 2 (enqueue) and step 3 (history command). The pure functions in `domain/`
(`ops.*`, `rel.*`, `content.*`) keep computing the next local state.

---

## 3. Wire types and mapping

### Wire types (exactly what the API sends)

Add these to `src/lib/api/types.ts`. All IDs are UUID strings and all timestamps are ISO 8601
UTC strings.

```ts
export type ColorToken = "slate" | "blue" | "violet" | "emerald" | "amber" | "rose" | "cyan"

export type Role = "owner" | "editor" | "viewer"

export interface WorkspaceRead {
  id: string
  name: string
  description: string
  icon: string
  color: ColorToken
  is_starred: boolean // yours (every member has their own)
  is_archived: boolean // yours: "hidden from my list"
  last_opened_at: string | null // yours
  created_at: string
  updated_at: string
  topic_count: number
  role: Role // yours in this workspace
  owner: { id: string; full_name: string }
  member_count: number // 1-3, the owner included
  my_color: number // your colour slot 0-2 (owner 0); map it to a colour in the UI
  last_event_id: number | null // newest live event when read; connect the socket with since = this (section 22)
}
export interface WorkspaceCreated extends WorkspaceRead { root_topic_id: string }
export interface PreviewTopic { id: string; parent_id: string | null; x: number; y: number }
export interface WorkspaceListItem extends WorkspaceRead { preview: PreviewTopic[] | null }
export interface WorkspacePage { items: WorkspaceListItem[]; total: number; limit: number; offset: number }
export interface ViewportRead { x: number; y: number; zoom: number; updated_at: string }

export interface TopicRead {
  id: string
  workspace_id: string
  parent_id: string | null
  title: string
  description: string
  icon: string | null
  color: ColorToken | null
  sort_order: number
  position_x: number
  position_y: number
  is_collapsed: boolean // folded for you (each person folds their own map)
  /** Side of its parent in the mind map; null = not set, treated as "right". */
  direction: "left" | "right" | "up" | "down" | null
  tag_ids: string[]
  note_count: number
  attachment_count: number
  created_at: string
  updated_at: string
  updated_by: string | null // user id of the last editor (null: unknown, e.g. older data)
}

export interface RelationshipRead {
  id: string
  workspace_id: string
  source_topic_id: string
  target_topic_id: string
  relationship_type: "related" | "depends-on" | "uses" | "references" | "prerequisite" | "implements" | "custom"
  label: string
  direction: "forward" | "backward" | "both" | "none"
  line_style: "dashed" | "dotted" | "solid"
  color: ColorToken | null
  created_at: string
  updated_at: string
}

export interface NoteRead {
  id: string
  topic_id: string
  title: string
  content: JSONContent // from "@tiptap/core"
  content_format: "tiptap"
  content_text: string // plain text, read-only (the server derives it)
  version: number // +1 on every title/content change; send it back as base_version
  created_at: string
  updated_at: string
  updated_by: string | null
}

export interface TagRead {
  id: string
  workspace_id: string
  name: string
  color: ColorToken
  created_at: string
  updated_at: string
}

export interface AttachmentRead {
  id: string
  topic_id: string
  kind: "link" | "image" | "file" | "code"
  title: string
  value: string | null // URL or code; null for an uploaded file
  file: { name: string; content_type: string; size_bytes: number; download_url: string } | null
  created_at: string
  updated_at: string
}

export interface ListOf<T> { items: T[]; total: number }

export interface TemplateSummary {
  id: string
  name: string
  description: string
  icon: string
  color: ColorToken
  category: string
  topic_count: number
  relationship_count: number
  preview: { key: number; parent_key: number | null; x: number; y: number }[]
}

export interface TopicCopyResult {
  root_topic_ids: string[]
  topics: TopicRead[]
  relationships: RelationshipRead[]
  notes: NoteRead[]
  attachments: AttachmentRead[]
  tags_created: TagRead[]
  id_map: Record<string, string> // source id → new id (and source tag → target tag)
  skipped_attachment_ids: string[]
}

export interface SearchResults {
  terms: string[]
  workspaces: { workspace: WorkspaceRead; score: number }[]
  topics: {
    topic: TopicRead
    workspace: WorkspaceRead
    field: "title" | "tag" | "description" | "note" | "filter"
    score: number
    snippet: string | null
    note_title: string | null
  }[]
}
```

### Domain type changes (`src/domain/types.ts`)

| Type | Change | Why |
|---|---|---|
| `Workspace` | remove `templateId`; add `topicCount: number` and `preview: Point & { id: ID; parentId: ID \| null }[] \| null`; add `role`, `owner: {id, fullName}`, `memberCount`, `myColor` | The server doesn't store the template; cards need the count and mini map without loading topics. Sharing (section 21). |
| `Topic` | add `noteCount: number`, `attachmentCount: number`, `updatedBy: string \| null` | Badges on canvas cards and outline rows; "edited by". |
| `Note` | `content: JSONContent` instead of an HTML `string`; add `version: number`, `updatedBy: string \| null` | The API stores TipTap JSON; versions prevent overwriting (section 12). |
| `Attachment` | `value: string \| null`; add `file: AttachmentRead["file"]` and `updatedAt` | Uploaded files have metadata and no value (section 14). |

### Mappers (`src/data/mappers.ts`)

Every ID that comes **from** the server passes through `toLocal()` (section 4). A record this
browser created keeps its local `tmp_…` key even after the server has given it a real ID.

```ts
import { toLocal } from "@/sync/ids"
import type * as W from "@/lib/api/types"
import type { Attachment, Note, Relationship, Tag, Topic, Workspace } from "@/domain/types"

const time = (iso: string) => Date.parse(iso)

export const fromApi = {
  workspace: (w: W.WorkspaceRead & { preview?: W.PreviewTopic[] | null }): Workspace => ({
    id: toLocal(w.id),
    name: w.name,
    description: w.description,
    icon: w.icon,
    color: w.color,
    starred: w.is_starred,
    archived: w.is_archived,
    createdAt: time(w.created_at),
    updatedAt: time(w.updated_at),
    lastOpenedAt: w.last_opened_at ? time(w.last_opened_at) : null,
    topicCount: w.topic_count,
    role: w.role,
    owner: { id: w.owner.id, fullName: w.owner.full_name },
    memberCount: w.member_count,
    myColor: w.my_color,
    preview: w.preview
      ? w.preview.map((p) => ({ id: toLocal(p.id), parentId: p.parent_id && toLocal(p.parent_id), x: p.x, y: p.y }))
      : null,
  }),
  topic: (t: W.TopicRead): Topic => ({
    id: toLocal(t.id),
    workspaceId: toLocal(t.workspace_id),
    parentId: t.parent_id && toLocal(t.parent_id),
    order: t.sort_order,
    title: t.title,
    description: t.description,
    icon: t.icon,
    color: t.color,
    tagIds: t.tag_ids.map(toLocal),
    position: { x: t.position_x, y: t.position_y },
    collapsed: t.is_collapsed,
    direction: t.direction,
    noteCount: t.note_count,
    attachmentCount: t.attachment_count,
    createdAt: time(t.created_at),
    updatedAt: time(t.updated_at),
    updatedBy: t.updated_by, // a user id: not mapped through toLocal()
  }),
  relationship: (r: W.RelationshipRead): Relationship => ({
    id: toLocal(r.id),
    workspaceId: toLocal(r.workspace_id),
    sourceId: toLocal(r.source_topic_id),
    targetId: toLocal(r.target_topic_id),
    type: r.relationship_type,
    label: r.label,
    direction: r.direction,
    lineStyle: r.line_style,
    color: r.color,
    createdAt: time(r.created_at),
    updatedAt: time(r.updated_at),
  }),
  note: (n: W.NoteRead): Note => ({
    id: toLocal(n.id),
    topicId: toLocal(n.topic_id),
    title: n.title,
    content: n.content,
    version: n.version,
    createdAt: time(n.created_at),
    updatedAt: time(n.updated_at),
    updatedBy: n.updated_by,
  }),
  tag: (t: W.TagRead): Tag => ({ id: toLocal(t.id), workspaceId: toLocal(t.workspace_id), name: t.name, color: t.color }),
  attachment: (a: W.AttachmentRead): Attachment => ({
    id: toLocal(a.id),
    topicId: toLocal(a.topic_id),
    kind: a.kind,
    title: a.title,
    value: a.value,
    file: a.file,
    createdAt: time(a.created_at),
    updatedAt: time(a.updated_at),
  }),
}

/** Domain patch → API body. Only the fields present in the patch are sent. */
export const toApi = {
  topicPatch: (p: Partial<Topic>) =>
    compact({
      title: p.title,
      description: p.description,
      icon: p.icon,       // null clears it
      color: p.color,     // null clears it
      is_collapsed: p.collapsed,
      direction: p.direction, // null clears it
      position_x: p.position?.x,
      position_y: p.position?.y,
    }),
  workspacePatch: (p: Partial<Workspace>) =>
    compact({
      name: p.name,
      description: p.description,
      icon: p.icon,
      color: p.color,
      is_starred: p.starred,
      is_archived: p.archived,
    }),
  relationshipPatch: (p: Partial<Relationship>) =>
    compact({
      source_topic_id: p.sourceId,
      target_topic_id: p.targetId,
      relationship_type: p.type,
      label: p.label,
      direction: p.direction,
      line_style: p.lineStyle,
      color: p.color,
    }),
}

/** Drops undefined keys (but keeps null, which means "clear"). */
function compact<T extends Record<string, unknown>>(o: T) {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined)) as Partial<T>
}
```

Field rules the server enforces. Validate in the UI first so users see your wording:

| Field | Rule |
|---|---|
| Workspace `name` | 1–100 characters after trimming; never `null` |
| Workspace `description` | at most 1000 |
| `icon` | 1–32 characters (an emoji is fine); topics and relationships accept `null` |
| Topic `title` | at most 200 (empty allowed); `description` at most 5000 |
| Positions | finite numbers within ±1,000,000,000 |
| Topic `direction` | `"left"`, `"right"`, `"up"`, `"down"` or `null` (not set: treat as `"right"`) |
| Relationship `label` | at most 100 |
| Note `title` | at most 200; content at most 1 MB, 100 levels deep |
| Tag `name` | 1–32 after trimming and collapsing spaces; unique per workspace, ignoring case |
| Attachment `title` | at most 200; link/image/file URL: `http(s)://`, at most 2048; code: not blank, at most 100,000 |
| Uploads | at most 25 MB; PDF, Word, Excel, PowerPoint, CSV, TXT, Markdown, PNG, JPEG, GIF, WebP, ZIP |

---

## 4. Local IDs and server IDs

**Rule: a record's key in the store never changes.**
- Records loaded from the server use the server ID as their key.
- Records created in this browser get `tmp_` + `nanoid(16)` and keep that key for as long as
  the workspace is open.
- The mapping is applied only at the API boundary:
  - outgoing requests replace `tmp_…` with the server ID;
  - incoming data replaces known server IDs with their local key.

Because the key is stable, the canvas selection, the open details panel, React keys and undo
commands all keep working when a create returns. Nothing in the store has to be rewritten.

```ts
// src/sync/ids.ts
import { nanoid } from "nanoid"

export const TMP = /tmp_[A-Za-z0-9_-]{16}/g
const toServerMap = new Map<string, string>()
const toLocalMap = new Map<string, string>()

export const newLocalId = () => `tmp_${nanoid(16)}`
export const isLocal = (id: string) => id.startsWith("tmp_")

/** Called by the queue when a create returns. */
export function mapId(local: string, server: string) {
  toServerMap.set(local, server)
  toLocalMap.set(server, local)
}

/** The server ID, or undefined while the create hasn't returned yet. */
export function toServer(id: string): string | undefined {
  return isLocal(id) ? toServerMap.get(id) : id
}

/** The store key for a server ID (itself unless this browser created the record). */
export const toLocal = (serverId: string) => toLocalMap.get(serverId) ?? serverId

/** For persisting with the queue, and for clearing on sign-out. */
export const idSnapshot = () => Object.fromEntries(toServerMap)
export function restoreIds(entries: Record<string, string>) {
  for (const [local, server] of Object.entries(entries)) mapId(local, server)
}
export function clearIds() {
  toServerMap.clear()
  toLocalMap.clear()
}
```

Where the ID leaves the app, use the **server** ID:

| Place | What to do |
|---|---|
| URL `/w/:workspaceId` | Workspace creation waits for the server (section 8), so workspace IDs in URLs are always server IDs. |
| Copy/paste clipboard | Stores local IDs. The copy request is queued, and the queue resolves them before sending. |
| Search results, links from other tabs | Server IDs: convert with `toLocal()` before looking anything up in the store. |

Replace `newId(prefix)` in `domain/factory.ts` with `newLocalId()` for every record the UI
creates.

---

## 5. The change queue

One queue for the whole app. It sends one request at a time, in order. It is saved to
`localStorage` after every change and survives reloads and crashes.

### Operations

```ts
// src/sync/queue.ts (types)
export interface Op {
  id: string
  workspaceId: string | null // local ID: reloaded if the op fails for good
  method: "POST" | "PATCH" | "PUT" | "DELETE"
  path: string               // may contain tmp_ IDs: resolved when sent
  body?: unknown             // JSON; may contain tmp_ IDs anywhere
  key?: string               // same key → merged (see "Merging")
  creates?: string           // local ID that the response's `id` belongs to
  copyMap?: Record<string, string> // copy: source local ID → copy's local ID (section 10)
  notBefore: number          // epoch ms: not sent before (debounce, undo window)
  firstAt: number            // when the first merged change was made (note text max wait)
  attempts: number
  label: string              // for messages: "Rename topic"
}
```

### Timing

| Change | `notBefore` | `key` (merging) |
|---|---|---|
| Create anything, rename, recolour, star, archive, collapse, tag on/off, move, reorder, relationship edits, attachment edits | now + 250 ms | `PATCH <path>` for updates; creates have none |
| Note title | now + 250 ms | `PATCH /notes/<id>` |
| Note content | now + 1500 ms, but at most `firstAt` + 5000 ms | `PATCH /notes/<id>` |
| Drag end, tidy layout, re-stacking | now + 250 ms | `positions:<workspaceId>` |
| Viewport pan/zoom end | now + 2000 ms | `viewport:<workspaceId>` |
| Delete topic / relationship / note / attachment | now + 6000 ms (the undo window) | none |
| Create workspace, duplicate workspace, delete workspace, uploads | **not queued**: awaited directly (sections 8 and 14) | none |

### Merging

When an op with a `key` is enqueued and a pending (not yet sent) op has the same key:

- **PATCH**: the bodies are merged (later fields win), with `notBefore` from the new op and
  `firstAt` from the old one.
- **Positions**: the `positions` arrays are merged by `topic_id`.
- **Viewport**: the new body replaces the old one.

Also: a PATCH for a record whose **create is still pending** is folded into the create's body,
for the fields the create endpoint accepts. Creates are **not** cancelled by a later delete:
both are sent. That keeps Undo of the delete simple (the record still exists on the server).

### Sending

```ts
// src/sync/queue.ts (core)
import { request } from "@/lib/api/client"
import { ApiError, isAbort } from "@/lib/api/errors"
import { useAuthStore } from "@/features/auth/auth-store"
import { TMP, idSnapshot, mapId, restoreIds, toServer } from "./ids"
import { setSyncStatus } from "./status"

const RETRY_DELAYS = [1_000, 2_000, 5_000, 10_000, 30_000]
let ops: Op[] = []
let running = false
let wakeTimer: number | undefined

export function enqueue(op: Omit<Op, "id" | "attempts" | "firstAt"> & { firstAt?: number }) {
  const full: Op = { ...op, id: crypto.randomUUID(), attempts: 0, firstAt: op.firstAt ?? Date.now() }
  if (!merge(full)) ops.push(full)
  save()
  schedule()
  return full.id
}

/** Undo of a delete: removes the op if it hasn't been sent. True if cancelled. */
export function cancel(opId: string) {
  const before = ops.length
  ops = ops.filter((op) => op.id !== opId || op.attempts > 0)
  save()
  return ops.length < before
}
export const isPending = (opId: string) => ops.some((op) => op.id === opId && op.attempts === 0)
export const hasPending = (workspaceId?: string) =>
  ops.some((op) => workspaceId === undefined || op.workspaceId === workspaceId)

/** Unresolved tmp IDs keep an op waiting (its create hasn't returned yet). */
function resolve(op: Op): { path: string; body?: unknown } | null {
  let missing = false
  const swap = (s: string) =>
    s.replace(TMP, (local) => toServer(local) ?? ((missing = true), local))
  const path = swap(op.path)
  const body = op.body === undefined ? undefined : JSON.parse(swap(JSON.stringify(op.body)))
  return missing ? null : { path, body }
}

async function pump() {
  if (running) return
  running = true
  try {
    for (;;) {
      const now = Date.now()
      const op = ops.find((o) => o.notBefore <= now && resolve(o) !== null)
      if (!op) break
      const resolved = resolve(op)!
      op.attempts++
      setSyncStatus({ state: "saving", pending: ops.length })
      try {
        const result = await request<any>(resolved.path, {
          method: op.method,
          json: resolved.body,
          signal: undefined,
        })
        onSuccess(op, result)
      } catch (error) {
        if (isAbort(error)) return // signed out: the queue was cleared
        if (!(await onFailure(op, error))) break // transient: stop and retry later
      }
      ops = ops.filter((o) => o !== op)
      save()
    }
  } finally {
    running = false
    setSyncStatus({ state: ops.length ? "pending" : "saved", pending: ops.length })
    schedule()
  }
}

function onSuccess(op: Op, result: any) {
  if (op.creates && result?.id) mapId(op.creates, result.id)
  if (op.copyMap) applyCopyResult(op, result) // section 10
}

/** Returns true if the op is finished with (dropped), false to retry later. */
async function onFailure(op: Op, error: unknown): Promise<boolean> {
  const status = error instanceof ApiError ? error.status : 0
  if (status === 0 || status === 408 || status === 429 || status >= 500) {
    const wait = (error as ApiError).retryAfterSeconds
      ? (error as ApiError).retryAfterSeconds! * 1000
      : RETRY_DELAYS[Math.min(op.attempts - 1, RETRY_DELAYS.length - 1)]
    op.notBefore = Date.now() + wait
    op.attempts-- // a retry is not a new attempt to merge into
    setSyncStatus({ state: status === 0 ? "offline" : "pending", pending: ops.length })
    return false
  }
  if (status === 404 && op.method === "DELETE") return true // already gone: fine
  // 4xx: the server rejected the change. Drop it (and anything waiting on its create),
  // then reload the workspace so the screen shows what was really saved.
  dropDependants(op)
  if (op.workspaceId) void reloadWorkspace(op.workspaceId) // section 6
  if (status !== 404) {
    toast.error(`Couldn't save: ${op.label}`, { description: (error as ApiError).message })
  }
  return true
}

function dropDependants(op: Op) {
  if (!op.creates) return
  ops = ops.filter((o) => o === op || !(o.path.includes(op.creates!) || JSON.stringify(o.body ?? "").includes(op.creates!)))
}

function schedule() {
  window.clearTimeout(wakeTimer)
  if (!ops.length) return
  const next = Math.min(...ops.map((o) => o.notBefore))
  wakeTimer = window.setTimeout(() => void pump(), Math.max(0, next - Date.now()))
}

// Persistence: per user, together with the ID map.
const storageKey = () => `lattice:sync-queue:${useAuthStore.getState().user!.id}`
function save() {
  localStorage.setItem(storageKey(), JSON.stringify({ ops, ids: idSnapshot() }))
}
export function startQueue() {
  const saved = localStorage.getItem(storageKey())
  if (saved) {
    const { ops: savedOps, ids } = JSON.parse(saved)
    restoreIds(ids)
    ops = savedOps.map((o: Op) => ({ ...o, attempts: 0 }))
  }
  schedule()
}

window.addEventListener("online", () => void pump())
```

`merge(full)` implements the merging rules above, and `reloadWorkspace` is in section 6.
Start the queue right after sign-in (`completeSignIn`) and after `bootstrapSession`
succeeds, once the user's ID is known.

> **Why one request at a time?** Order matters: a topic's create must reach the server
> before its rename, and a tag's create before linking it. A serial queue guarantees that
> with no dependency tracking beyond "are this op's tmp IDs resolved yet?". The changes
> are small and merged, so throughput is not a concern.

### Leaving the page and signing out

```ts
// Send pending changes early when the tab is hidden (switching apps, closing the laptop).
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") releaseDebounced() // notBefore = now, except deletes
})

// Warn on close or reload while changes are unsent. (They are kept in localStorage anyway.)
window.addEventListener("beforeunload", (event) => {
  if (hasPending()) event.preventDefault()
})

// Part 1 hooks
beforeSignOut(async () => {
  releaseAll() // including waiting deletes: the user is leaving
  await waitUntilEmpty({ timeoutMs: 10_000 }) // throws on timeout → "Sign out anyway?"
})
onSignOut((reason) => {
  ops = []
  clearIds()
  window.clearTimeout(wakeTimer)
  // An expired session keeps lattice:sync-queue:<userId> for the next sign-in of the
  // same user. A sign-out (here or in another tab) has already emptied it.
  if (reason !== "expired") localStorage.removeItem(storageKey())
})
```

At start-up, `startQueue()` loads only the queue of the user who signs in. Another user's
queue is never read: it is keyed by user ID.

### The save indicator

```ts
// src/sync/status.ts
export type SyncState = "saved" | "pending" | "saving" | "offline" | "error"
export const useSyncStatus = create<{ state: SyncState; pending: number }>()(() => ({ state: "saved", pending: 0 }))
export const setSyncStatus = (s: { state: SyncState; pending: number }) => useSyncStatus.setState(s)
```

Show it in the workspace header, next to the share button:

| State | Text |
|---|---|
| `saved` | "Saved" (fades after 2 s) |
| `pending` / `saving` | "Saving…" |
| `offline` | "Offline: N changes will be saved when you reconnect" |

---

## 6. Loading data

| When | Requests | Into the store |
|---|---|---|
| After sign-in / start-up | `GET /workspaces?archived=false&preview=true&limit=100` and `…archived=true…`, following `offset` until `total` | `workspaces` (with `topicCount`, `preview`) |
| Templates page, create dialog | `GET /templates` once per session (cache in a module variable) | template list |
| Dashboard "Recent topics" | `GET /search?limit=6` (no `q`: newest first, active workspaces) | component state, not the store |
| Opening `/w/:id` | `POST /workspaces/{id}/open` plus, in parallel: `GET /workspaces/{id}/topics`, `/relationships`, `/tags`, `/canvas/viewport` | that workspace's topics, relationships and tags; the viewport goes to the canvas |
| Opening a topic's details panel | `GET /topics/{id}/notes`, `GET /topics/{id}/attachments` (once per topic per load) | `notes`, `attachments` |

```ts
// src/data/loaders.ts
export async function loadWorkspace(workspaceId: string, signal?: AbortSignal) {
  // Unsent local changes win: send them first, so the reload doesn't show older data.
  await waitUntilIdle(workspaceId)
  const id = toServer(workspaceId)!
  const [topics, relationships, tags, viewport] = await Promise.all([
    request<ListOf<TopicRead>>(`/workspaces/${id}/topics`, { signal }),
    request<ListOf<RelationshipRead>>(`/workspaces/${id}/relationships`, { signal }),
    request<ListOf<TagRead>>(`/workspaces/${id}/tags`, { signal }),
    request<ViewportRead | null>(`/workspaces/${id}/canvas/viewport`, { signal }),
  ])
  useKnowledgeStore.getState().replaceWorkspaceContent(workspaceId, {
    topics: topics.items.map(fromApi.topic),
    relationships: relationships.items.map(fromApi.relationship),
    tags: tags.items.map(fromApi.tag),
  })
  return { viewport }
}

export const reloadWorkspace = (workspaceId: string) => loadWorkspace(workspaceId).catch(() => undefined)
```

Add `replaceWorkspaceContent(workspaceId, data)` to the store. It replaces that workspace's
topics, relationships and tags, and drops its notes and attachments, which reload with the
details panel.

**Memory:** keep only the **open** workspace's content in the store. When the user opens
another workspace, drop the previous one's topics, relationships, tags, notes and attachments.
If they still have unsent changes, keep them until the queue is idle. The workspace list
(names, counts, previews) stays loaded.

**Workspace page states:** keep a per-workspace status in the UI store:
- `loading`: a spinner over the canvas area;
- `ready`;
- `error`: a 404 shows the existing not-found page; other errors show "Couldn't load this
  workspace" with Retry.

**Counts on cards and badges:**
- Canvas cards and outline rows show `topic.noteCount`.
- When a topic's notes are loaded, use the loaded list's length instead (it includes
  unsaved local notes).
- Adding or deleting a note or attachment locally changes the count at once.
- `useTopicCounts` (details panel) counts connections from the store, as today.

**Workspace cards** (`workspace-card.tsx`): use `workspace.topicCount` and draw
`workspace.preview`. That replaces `useWorkspaceTopics`, because a card's topics are not
loaded.

```tsx
<WorkspacePreview
  topics={(workspace.preview ?? []).map((p) => ({ id: p.id, parentId: p.parentId, position: { x: p.x, y: p.y } }))}
  color={workspace.color}
/>
```

`WorkspacePreview` reads only `id`, `parentId` and `position`. Narrow its prop type to that
shape.

---

## 7. Undo and redo

Today `store/history.ts` restores whole-store snapshots. With a server that can't work:
restoring a snapshot changes data the queue doesn't know about. Replace it with **commands**.
Each undoable action pushes a pair of functions, and both call ordinary store actions, which
enqueue their own API calls:

```ts
// src/store/history.ts (replacement)
export interface Command {
  label: string
  undo: () => void
  redo: () => void
  /** Same key within 2 s → merged (note typing), keeping the first undo. */
  mergeKey?: string
  at: number
  /** False once undo is no longer possible (a delete that was sent). */
  canUndo?: () => boolean
}

const past: Command[] = []
const future: Command[] = []
let applying = false // actions run by undo/redo don't record new commands

export function record(cmd: Omit<Command, "at">) {
  if (applying) return
  const last = past[past.length - 1]
  const now = Date.now()
  if (cmd.mergeKey && last?.mergeKey === cmd.mergeKey && now - last.at < 2_000) {
    last.redo = cmd.redo
    last.at = now
  } else {
    past.push({ ...cmd, at: now })
    if (past.length > 100) past.shift()
  }
  future.length = 0
}

export function undo(): boolean {
  while (past.length && past[past.length - 1].canUndo?.() === false) past.pop() // final deletes
  const cmd = past.pop()
  if (!cmd) return false
  applying = true
  try { cmd.undo() } finally { applying = false }
  future.push(cmd)
  return true
}

export function redo(): boolean {
  const cmd = future.pop()
  if (!cmd) return false
  applying = true
  try { cmd.redo() } finally { applying = false }
  past.push({ ...cmd, at: Date.now() })
  return true
}

export function clearHistory() {
  past.length = 0
  future.length = 0
}
```

Examples:

```ts
// Rename (also covers description, icon, colour, collapse)
updateTopics: (ids, patch) => {
  const before = Object.fromEntries(ids.map((id) => [id, pick(get().topics[id], Object.keys(patch))]))
  applyTopicPatch(ids, patch) // store + enqueue PATCH per topic
  record({
    label: "Edit topic",
    undo: () => ids.forEach((id) => applyTopicPatch([id], before[id])),
    redo: () => applyTopicPatch(ids, patch),
  })
}

// Delete with the 6-second window
deleteTopics: (ids) => {
  const { removed, count, roots } = ops.collectSubtrees(get(), ids) // top-most ids only
  set((s) => ops.removeRecords(s, removed))
  const opIds = roots.map((id) =>
    enqueue({ method: "DELETE", path: `/topics/${id}`, workspaceId: removed.workspaceId,
              notBefore: Date.now() + DELETE_UNDO_MS, label: "Delete topic" }),
  )
  const restore = () => {
    if (opIds.every(cancel)) set((s) => ops.restoreRecords(s, removed))
  }
  record({
    label: "Delete topic",
    undo: restore,
    redo: () => get().deleteTopics(ids),
    canUndo: () => opIds.every(isPending),
  })
  return { removed, count, restore }
}
```

| Action | Undo sends |
|---|---|
| Edit fields (topic, workspace, relationship, note, attachment, tag) | `PATCH` with the old values |
| Drag, tidy layout | `PATCH …/canvas/positions` with the old positions |
| Move or reorder | `PATCH /topics/{id}/move` back to the old parent and index (plus old positions) |
| Tag on/off | the opposite `POST`/`DELETE /topics/{id}/tags/{tagId}` |
| Create (topic, relationship, note, link) | a `DELETE` of the created record (waiting 6 s like any delete) |
| Paste, duplicate topic | a `DELETE` of each copied root |
| Delete, within 6 s | cancels the waiting `DELETE`; nothing is sent |
| Delete, after 6 s | not possible: the entry is skipped |
| Archive (toast "Undo") | `PATCH is_archived: false` |
| Create/duplicate/delete workspace | not undoable (they are awaited and confirmed) |

Set `duration: DELETE_UNDO_MS` (6000) on every toast that offers "Undo" for a delete. Its
`onClick` calls the `restore` returned by the action. Clear the history when the user
switches workspace (commands refer to that workspace's records) and on sign-out.

Typing inside a note uses TipTap's own undo (Ctrl+Z inside the editor). The global
`GlobalShortcuts` handler must ignore Ctrl+Z while an editable element has focus; it
already does for inputs.

---

## 8. Workspaces and templates

### Endpoints

| Action | Request | Response |
|---|---|---|
| List | `GET /workspaces?scope=all\|owned\|shared&archived=false&starred=&opened=&q=&sort=updated\|created\|name\|opened&limit=50&offset=0&preview=true` | `{items, total, limit, offset}` |
| Create | `POST /workspaces` `{name, description?, icon?, color?, template_id?}` | `201` workspace + `root_topic_id` |
| Get | `GET /workspaces/{id}` | workspace |
| Update | `PATCH /workspaces/{id}` any of `{name, description, icon, color, is_starred, is_archived}` (name…colour: editor; star/archive are yours: any member) | workspace |
| Opened | `POST /workspaces/{id}/open` | workspace (`last_opened_at` set) |
| Duplicate | `POST /workspaces/{id}/duplicate` optional `{name}` (editor; the copy is yours alone) | `201` workspace |
| Delete | `DELETE /workspaces/{id}` (owner) | `204` |
| Templates | `GET /templates` | `{items: TemplateSummary[]}` |

Example (`POST /workspaces`, captured):

```json
{
  "id": "082eed6f-86ce-4d7e-9da5-2a8902de2d3b", "name": "Rust", "description": "Systems language",
  "icon": "🦀", "color": "rose", "is_starred": false, "is_archived": false, "last_opened_at": null,
  "created_at": "2026-12-10T07:19:20.587309Z", "updated_at": "2026-12-10T07:19:20.587309Z",
  "topic_count": 1, "root_topic_id": "c2597428-b97e-4624-b230-c3fd7db53d25"
}
```

### Store actions

| Action | Behaviour |
|---|---|
| `createWorkspace(input)` | **Awaited**, not optimistic: `POST /workspaces` (with `template_id` when a template was picked), then add `fromApi.workspace(res)` to the list and navigate to `/w/${res.id}`. Make the action `async` and return the ID; disable the dialog's button while waiting. The workspace page loads its content as usual. |
| `updateWorkspace`, `toggleStar`, `setArchived` | Optimistic: store, then enqueue `PATCH /workspaces/{id}` (key `PATCH /workspaces/{id}`). Undo sends the old values. |
| `markOpened(id)` | Set `lastOpenedAt` locally; `POST /workspaces/{id}/open` without waiting (ignore failures). |
| `duplicateWorkspace(id)` | **Awaited**: `POST /workspaces/{id}/duplicate`; add the result to the list; toast "Duplicated" with "Open". Send pending changes first (`await waitUntilIdle(id)`) so the copy includes them. |
| `deleteWorkspace(id)` | Already behind a confirm dialog. **Awaited**: `DELETE /workspaces/{id}`, then remove locally and drop its queued ops. On failure, toast and keep it. |
| `resetDemoData` | Removed. |

Errors: `422` with `errors[].field` for invalid fields (for example `template_id: "Template not
found"`), `404` for a workspace that is gone (remove it from the list). Duplicating a workspace
with more than 5000 topics gives `422` `"This workspace is too large to duplicate (at most 5000 topics)"`.

`updated_at` changes for content edits (name, description, icon, colour, and any topic change
inside), but **not** for starring, archiving or opening, matching the web-UI's "recently
modified" sorting.

### Templates

- Replace the `TEMPLATES` import (`templates-page.tsx`, `dashboard-page.tsx`,
  `create-workspace-dialog.tsx`) with a `useTemplates()` hook that fetches `GET /templates` once.
- `TemplateCard` counts come from `topic_count` and `relationship_count`.
- The preview comes from `preview` (`key`/`parent_key` are indexes, so turn them into string IDs):

```ts
const topics = template.preview.map((p) => ({
  id: String(p.key),
  parentId: p.parent_key === null ? null : String(p.parent_key),
  position: { x: p.x, y: p.y },
}))
```

`instantiateTemplate`, `TEMPLATES`, `getTemplate` and the client layout of templates are no
longer needed. The server builds the content with the same layout algorithm; positions are
identical to the web-UI's.

---

## 9. Topics and the canvas

### Endpoints

| Action | Request | Response |
|---|---|---|
| List all of a workspace | `GET /workspaces/{id}/topics` (`?tag_id=…` repeatable to filter) | `{items, total}`; parents and their order via `parent_id`/`sort_order` |
| Create | `POST /workspaces/{id}/topics` `{parent_id?, index?, title?, description?, icon?, color?, position_x?, position_y?, is_collapsed?, direction?}` | `201` topic |
| Get / children | `GET /topics/{id}`, `GET /topics/{id}/children` | topic / `{items, total}` |
| Edit | `PATCH /topics/{id}` any of `{title, description, icon, color, position_x, position_y, is_collapsed, direction}` (`icon`/`color`/`direction` accept `null`) | topic |
| Move / reorder | `PATCH /topics/{id}/move` `{parent_id, index?}` (`parent_id: null` = top level; omit `index` to append) | topic |
| Positions | `PATCH /workspaces/{id}/canvas/positions` `{positions: [{topic_id, position_x, position_y}]}` (1–5000, all or nothing) | `204` |
| Delete | `DELETE /topics/{id}` (the whole subtree, with its notes, attachments, tag links and relationships; files removed) | `204` |
| Viewport | `GET`/`PUT /workspaces/{id}/canvas/viewport` `{x, y, zoom}` (`zoom` > 0, ≤ 10) | viewport or `null` |

Sibling order is **gap-free** (`sort_order` 0..n-1 per parent). The server renumbers siblings
after create, move and delete, exactly as `domain/topic-ops.ts` does locally, so local and
server order agree without sending every sibling.

### Store actions

| Action | Requests |
|---|---|
| `addTopic(input)` | `POST /workspaces/{ws}/topics` with `parent_id`, `index` (the local insertion index), title, position…; `creates: <local id>`. |
| `updateTopics(ids, patch)` | One `PATCH /topics/{id}` per topic with `toApi.topicPatch(patch)` (merged by key). Multi-select recolour sends one per topic. |
| `setCollapsed`, `toggleCollapsed` | `PATCH /topics/{id}` `{is_collapsed}` per topic, **on its own** (own queue key, never merged with other topic fields): folding is per person and allowed for viewers only when sent alone (section 21). |
| Changing a topic's side (`direction`) | `PATCH /topics/{id}` `{direction}` (`null` clears it), merged with that topic's other pending edits. If its subtree is re-laid out, the new positions go in the positions batch. |
| `moveTopics(positions)` (drag end) | **One** `PATCH /workspaces/{ws}/canvas/positions` with all moved topics (key `positions:<ws>`). |
| `tidyLayout(ws)` | One positions batch with every topic whose position changed. |
| `reparentTopic(id, parentId, opts)` | `PATCH /topics/{id}/move` `{parent_id}`, then the positions batch for the subtree it moved. |
| `reorderTopic(id, parentId, index)`, `shiftTopicOrder(id, ±1)` | `PATCH /topics/{id}/move` `{parent_id, index}` (the index among the **new** siblings, without the moved topic), plus the positions batch if siblings were re-stacked. |
| `deleteTopics(ids)` | `DELETE /topics/{id}` for each **top-most** selected topic, after 6 s (section 7). |
| `duplicateTopic`, `pasteTopics` | `POST /workspaces/{ws}/topics/copy` (section 10). |

A topic's `updated_at` changes for content and hierarchy changes only. Layout changes
(position, `direction`) update just the workspace's `updated_at`, and collapsing updates
neither (as in the web-UI).

**`direction`** is which side of its parent a topic sits on in the mind map: `"left"`,
`"right"`, `"up"`, `"down"`, or `null` (not set). Treat `null` as `"right"`: every topic
created before directions existed, and every topic from a template, is `null`. It is layout
data like `position_x`/`position_y`, but it is not part of the positions batch: send it with
`PATCH /topics/{id}`. Moving a topic (`/move`) keeps its direction, and copy, paste and
workspace duplicate keep each topic's direction.

Validation errors to expect (they show up as rollback toasts):

```json
{ "message": "Validation failed",
  "errors": [{ "field": "parent_id", "message": "A topic cannot be moved under itself or one of its descendants" }] }
```

```json
{ "message": "Validation failed",
  "errors": [{ "field": "positions.1.topic_id", "message": "Topic not found in this workspace" }] }
```

The web-UI already prevents both (`canReparent`, drags of loaded topics), so they only happen
after concurrent edits elsewhere. The rollback reload then fixes the screen.

### The viewport

- Remove `viewports` from the persisted `lattice:ui` store.
- On open, `loadWorkspace` returns the saved viewport: use it as the canvas's
  `defaultViewport`, or `fitView` when it is `null`.
- `onMoveEnd` enqueues `PUT /workspaces/{ws}/canvas/viewport` `{x, y, zoom}` with
  `notBefore: now + 2000` and key `viewport:<ws>`.
- The viewport is per user and doesn't change the workspace's `updated_at`.
- It isn't undoable.

---

## 10. Copy, paste and duplicate

`POST /workspaces/{targetId}/topics/copy` copies topics with their subtopics, tags, notes,
attachments (uploaded files included) and the relationships between copied topics, in one
transaction:

```json
{
  "source_topic_ids": ["<topic>", "..."],
  "parent_id": "<parent in the target workspace, or null>",
  "index": 2,
  "position": { "x": 300, "y": 400 },
  "title_suffix": " (copy)"
}
```

| Field | Meaning |
|---|---|
| `source_topic_ids` | 1–5000 IDs, unique, all from **one** of your workspaces (it may differ from the target). A topic whose ancestor is also listed comes along with it, once. |
| `parent_id` | Parent of the copies in the target; `null` or omitted = top level. |
| `index` | Position among the new siblings; omitted = at the end. |
| `position` | Where the first copied topic goes; the others keep their offsets. Omitted = original positions. |
| `title_suffix` | Appended to the top-most copies' titles (at most 50 characters; titles are cut at 200). |

Response `201` (captured, abridged):

```json
{
  "root_topic_ids": ["097871d6-a36d-4b31-bbda-cb466a219b50"],
  "topics": ["…TopicRead…"], "relationships": [], "notes": ["…"], "attachments": ["…", "…"],
  "tags_created": [],
  "id_map": {
    "dc9bda15-bc92-4d73-aae9-5e33955ed546": "097871d6-a36d-4b31-bbda-cb466a219b50",
    "d40148ef-29ef-4a0c-8f1b-58c6bdacb4ac": "341b0548-c598-4dee-93b2-64fac90b2571"
  },
  "skipped_attachment_ids": []
}
```

- **Tags:** pasting into another workspace matches tags by name, ignoring case, and creates
  missing ones with the original colour. Those appear in `tags_created`.
- **Files:** every copied upload gets its own stored file.
- **`skipped_attachment_ids`:** attachments whose stored file was missing on the server. Rare;
  show "N files couldn't be copied" if it isn't empty.

### Wiring it to the existing actions

`pasteTopics` and `duplicateTopic` keep building the optimistic copy locally (with
`newLocalId()` IDs), so the canvas updates at once. They also record which local copy belongs
to which source:

```ts
// in pasteTopics, while creating the local copies
const copyMap: Record<string, string> = {} // source local ID → copy local ID (topics, notes, attachments, relationships)
// … ops.pasteTopics fills it …
enqueue({
  method: "POST",
  path: `/workspaces/${opts.workspaceId}/topics/copy`,
  body: {
    source_topic_ids: clip.rootIds, // local IDs: resolved by the queue
    parent_id: opts.parentId,
    index: insertionIndex,
    position: opts.anchor,
    title_suffix: isDuplicate ? " (copy)" : "",
  },
  copyMap,
  workspaceId: opts.workspaceId,
  notBefore: Date.now() + 250,
  label: isDuplicate ? "Duplicate topic" : "Paste",
})
```

When the response arrives, map every local copy to its server copy:

```ts
function applyCopyResult(op: Op, result: TopicCopyResult) {
  for (const [sourceLocal, copyLocal] of Object.entries(op.copyMap!)) {
    const newServerId = result.id_map[toServer(sourceLocal)!]
    if (newServerId) mapId(copyLocal, newServerId)
  }
  // Tags created in the target workspace: add them to the store if that workspace is open.
  useKnowledgeStore.getState().mergeTags(result.tags_created.map(fromApi.tag))
  // The server copied its current version of the sources. If that differs from the
  // clipboard snapshot (edited in another tab meanwhile), the next reload shows it.
}
```

Notes:
- The clipboard stays a **snapshot** for the local preview. The server copies the sources
  **as they are when the request runs**.
- If a source was deleted in between, the response is `422` with
  `{"field": "source_topic_ids.0", "message": "Topic not found (all copied topics must come from one of your workspaces)"}`.
  The queue drops the op and reloads, which removes the optimistic copy. Toast: "The copied
  topics no longer exist".
- More than 5000 topics (subtopics included) → `422` on `source_topic_ids`. Check the count
  before copying and say so at once.
- Local tag handling in `pasteTopics` currently **drops** tags missing in the target. Change
  it to match by name (create the tag locally with a `tmp_` ID if missing), so the
  optimistic copy looks like the server's result.

`duplicateTopic(id)` is the same request with `source_topic_ids: [id]`,
`parent_id: <its parent>`, `index: <its index + 1>`, the position the web-UI already
computes, and `title_suffix: " (copy)"`.

---

## 11. Relationships

| Action | Request | Response |
|---|---|---|
| List | `GET /workspaces/{id}/relationships`, `GET /topics/{id}/relationships` | `{items, total}` |
| Create | `POST /workspaces/{id}/relationships` `{source_topic_id, target_topic_id, relationship_type?, label?, direction?, line_style?, color?}` | `201` |
| Edit, re-point, reverse | `PATCH /relationships/{id}` any field, including `source_topic_id`/`target_topic_id` | relationship |
| Delete | `DELETE /relationships/{id}` | `204` |

Defaults: `relationship_type: "related"`, `direction: "forward"`, `line_style: "dashed"`.

| Store action | Requests |
|---|---|
| `addRelationship(input)` | The local checks stay (same topic, duplicate, other workspace). Then `POST`, with `creates`. |
| `updateRelationships(ids, patch)` | `PATCH` per relationship with `toApi.relationshipPatch(patch)`. |
| `reverseRelationship(id)` | `PATCH {source_topic_id: <old target>, target_topic_id: <old source>}`. |
| `deleteRelationships(ids)` | `DELETE` per ID after 6 s. |

Server errors (captured):

```json
// 409: same two topics (either direction) with the same type
{ "message": "A relationship of this type already joins these two topics",
  "data": { "existing_relationship_id": "8c694094-a1c7-4fe9-b8e4-c890dc789e41" } }
// 422
{ "message": "Validation failed",
  "errors": [{ "field": "target_topic_id", "message": "A topic cannot be related to itself" }] }
```

A `409` here means another tab or device created the link meanwhile. The rollback reload
shows the existing one. The local `duplicate` check (`existingId`) already handles the
same-tab case.

---

## 12. Notes

| Action | Request | Response |
|---|---|---|
| List a topic's notes | `GET /topics/{id}/notes` (oldest first) | `{items, total}` |
| Create | `POST /topics/{id}/notes` `{title?, content?}` (content defaults to an empty document) | `201` note |
| Edit | `PATCH /notes/{id}` `{title?, content?, base_version?}` | note (`version` + 1 if title or content changed) |
| Delete | `DELETE /notes/{id}` | `204` |

`content` is a **TipTap JSON document**, not HTML. `content_text` is the server's plain-text
copy, used for search. Captured:

```json
{
  "id": "d40148ef-29ef-4a0c-8f1b-58c6bdacb4ac", "topic_id": "dc9bda15-bc92-4d73-aae9-5e33955ed546",
  "title": "Rules",
  "content": { "type": "doc", "content": [{ "type": "paragraph", "content": [{ "type": "text", "text": "Each value has one owner." }] }] },
  "content_format": "tiptap", "content_text": "Each value has one owner.",
  "created_at": "2026-12-10T07:19:20.890187Z", "updated_at": "2026-12-10T07:19:20.890187Z"
}
```

Invalid content gives `422` `{"field": "content", "message": "Value error, Content must be a
TipTap document: an object with type 'doc'"}`.

**Versions.** Send `base_version`: the `version` of the note your edit started from. If
someone else saved the note in between, the save is refused and nothing is overwritten
(captured):

```json
{
  "message": "This note was changed by someone else meanwhile",
  "data": {
    "code": "note_conflict",
    "note": { "id": "a4d168fe-…", "title": "Bob's plan", "version": 2, "updated_by": "4b267850-…", "…": "…" }
  }
}
```

`data.note` is the current note. Keep the user's text, and show "Someone else changed this
note" with **Use theirs** (replace the editor's content with `data.note`) and **Keep mine**
(send again with `base_version = data.note.version`, overwriting theirs). Without
`base_version` the save always goes through (older clients).

In the queue, read `base_version` from the store **when the op is sent**, not when it is
queued, and store the `version` of every note the server returns: then several queued saves of
one note never conflict with each other.

### Editor changes (`features/details/note-editor.tsx`)

```ts
import type { JSONContent } from "@tiptap/core"

export const EMPTY_DOC: JSONContent = { type: "doc", content: [] }

// props
content: JSONContent
onChange: (doc: JSONContent) => void

// onUpdate
pending.current = editor.isEmpty ? EMPTY_DOC : editor.getJSON()

// "content changed elsewhere": compare by value, not by HTML string
if (!editor || sameDoc(content, lastSaved.current) || editor.isFocused) return
editor.commands.setContent(content, { emitUpdate: false })
```

with `sameDoc = (a, b) => JSON.stringify(a) === JSON.stringify(b)`. Keep the editor's
extensions as they are (StarterKit, Highlight, TaskList, TaskItem). The server checks only the
document's shape and size, not node names, and the sample templates use exactly these nodes.

### Store actions

| Action | Requests |
|---|---|
| `addNote(topicId, input)` | `POST /topics/{topicId}/notes` `{title, content}` with `creates`. Optimistic; `noteCount + 1`. |
| `updateNote(id, {title})` | `PATCH /notes/{id}` `{title, base_version}`, 250 ms, key `PATCH /notes/{id}`. |
| `updateNote(id, {content})` | Same key, `notBefore: min(now + 1500, firstAt + 5000)`. The editor already debounces by 350 ms; the queue adds the rest. |
| `deleteNote(id)` | `DELETE /notes/{id}` after 6 s; `noteCount - 1`. |

Notes load when the details panel opens (section 6). Until then the Notes tab shows a small
skeleton; the badge already shows `noteCount`.

---

## 13. Tags

| Action | Request | Response |
|---|---|---|
| Workspace's tags | `GET /workspaces/{id}/tags` (by name) | `{items, total}` |
| All your tags | `GET /tags` (active workspaces, by name) | `{items, total}` |
| Find or create | `POST /workspaces/{id}/tags` `{name, color?}` | **`201`** new, or **`200`** the existing tag with that name (ignoring case) |
| Rename / recolour | `PATCH /tags/{id}` `{name?, color?}` | tag; `409` if the name is taken |
| Delete | `DELETE /tags/{id}` (removed from every topic) | `204` |
| Topic's tags | `GET /topics/{id}/tags` | `{items, total}` in the order they were added |
| Replace a topic's tags | `PUT /topics/{id}/tags` `{tag_ids: [...]}` (order kept; all or nothing) | `{items, total}` |
| Add / remove one | `POST` / `DELETE /topics/{id}/tags/{tagId}` (no change if already so) | `{items, total}` / `204` |

Names are trimmed and inner spaces collapsed (`"  core  concept "` → `"core concept"`). Without
a `color`, new tags rotate through the palette, as `TAG_COLORS` does. Topic responses carry
`tag_ids`, so you never need `GET /topics/{id}/tags` for display.

Rename collision (captured):

```json
{ "message": "A tag with this name already exists in the workspace",
  "data": { "existing_tag_id": "143a6666-cc93-41d8-99be-9a15f4442211" } }
```

| Store action | Requests |
|---|---|
| `addTagToTopic(topicId, name)` | If the workspace has a tag with that name locally, link it. Otherwise create it locally with a `tmp_` ID, then enqueue `POST /workspaces/{ws}/tags` `{name}` with `creates: <tmp id>`, then `POST /topics/{topicId}/tags/{tmp id}`. The queue sends them in order. A `200` answer (someone else created it meanwhile) still maps your `tmp_` ID to the existing tag's ID. |
| `setTopicTag(topicId, tagId, on)` | `POST` or `DELETE /topics/{topicId}/tags/{tagId}`, key `tag:<topic>:<tag>`: the later one replaces the earlier. |
| Tag rename / recolour (tag editor) | `PATCH /tags/{id}`. Check name collisions locally first; offer "Use existing tag" when they collide. |
| Delete tag | `DELETE /tags/{id}` after a confirm; remove it from every local topic's `tagIds`. |

---

## 14. Attachments

| Action | Request | Response |
|---|---|---|
| List a topic's | `GET /topics/{id}/attachments` (oldest first) | `{items, total}` |
| Link, image by URL, code | `POST /topics/{id}/attachments` `{kind, title?, value}` | `201` |
| Upload a file or image | `POST /topics/{id}/attachments/upload` multipart: `file`, `title?` (defaults to the file name), `kind?` (`image`/`file`; default by type) | `201` |
| Edit | `PATCH /attachments/{id}` `{title?, value?}` (the kind can't change; uploads have no value) | attachment |
| Delete | `DELETE /attachments/{id}` (the stored file too) | `204` |
| Download | `GET /attachments/{id}/download` with the `Authorization` header | the file |

Captured upload response:

```json
{
  "id": "5d556347-715a-4d3e-b6ca-e0b91d48a498", "topic_id": "dc9bda15-bc92-4d73-aae9-5e33955ed546",
  "kind": "image", "title": "Diagram", "value": null,
  "file": { "name": "diagram.png", "content_type": "image/png", "size_bytes": 72,
            "download_url": "/api/v1/attachments/5d556347-715a-4d3e-b6ca-e0b91d48a498/download" },
  "created_at": "2026-12-10T07:19:21.040212Z", "updated_at": "2026-12-10T07:19:21.040212Z"
}
```

Errors:

| Status | Body | Show |
|---|---|---|
| `422` | `{"field": "value", "message": "Value error, Must be an http:// or https:// URL"}` | beside the input. `guessAttachment` should add `https://` to bare domains before sending. |
| `413` | `{"message": …}` | "That file is larger than 25 MB." Check `file.size` before uploading. |
| `415` | `"Unsupported file type. Allowed: PDF, Word, Excel, PowerPoint, CSV, TXT, Markdown, PNG, JPEG, GIF, WebP or ZIP"` | that message. The server checks the content, not the extension. |

### Links and code

`addAttachment(topicId, {kind, title, value})` for link, image-by-URL and code goes through
the queue as usual (`creates`, optimistic, `attachmentCount + 1`). `updateAttachment` →
`PATCH`, `deleteAttachment` → `DELETE` after 6 s.

### Uploads (not queued)

Files can't be stored in the queue (localStorage holds text), and users expect to see upload
progress. Upload directly, after the topic's create has reached the server:

```ts
// src/lib/api/endpoints.ts
export async function uploadAttachment(
  topicLocalId: string,
  file: File,
  opts: { title?: string; onProgress?: (fraction: number) => void; signal?: AbortSignal },
): Promise<AttachmentRead> {
  if (file.size > 25 * 1024 * 1024) throw new ApiError({ status: 413, message: "That file is larger than 25 MB." })
  const topicId = await waitForServerId(topicLocalId) // resolves when the queue maps it
  const token = await getAccessToken()
  const form = new FormData()
  form.append("file", file)
  if (opts.title) form.append("title", opts.title)

  // XMLHttpRequest, because fetch() can't report upload progress.
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open("POST", `${API_BASE_URL}/topics/${topicId}/attachments/upload`)
    xhr.setRequestHeader("Authorization", `Bearer ${token}`)
    xhr.upload.onprogress = (e) => e.lengthComputable && opts.onProgress?.(e.loaded / e.total)
    xhr.onload = () => {
      const body = xhr.responseText ? JSON.parse(xhr.responseText) : {}
      if (xhr.status === 201) resolve(body)
      else reject(new ApiError({ status: xhr.status, message: body.message ?? "Upload failed",
                                 requestId: xhr.getResponseHeader("X-Request-ID") }))
    }
    xhr.onerror = () => reject(new ApiError({ status: 0, message: "Can't reach the server." }))
    opts.signal?.addEventListener("abort", () => xhr.abort())
    xhr.send(form)
  })
}
```

On a `401`, call `refreshAccessToken()` and retry once, as `request()` does.

In `resources-tab.tsx`, the "file" form currently stores only the name ("Prototype: only the
name is stored"). Replace it with a real upload:
1. Show a row with a progress bar.
2. On success, add `fromApi.attachment(result)` to the store and increase `attachmentCount`.
3. On failure, show the message in the row, with Retry.
4. Accept images in the same picker: the server answers with `kind: "image"` for PNG, JPEG,
   GIF and WebP.

### Showing and downloading uploaded files

`download_url` needs the `Authorization` header, so it can't be used as an `<img src>` or a
plain link. Fetch it as a blob:

```ts
export async function fileObjectUrl(attachment: Attachment): Promise<string> {
  const blob = await request<Blob>(attachment.file!.download_url.replace(/^\/api\/v1/, ""), { responseType: "blob" })
  return URL.createObjectURL(blob) // revoke it when the component unmounts
}

export async function downloadAttachment(attachment: Attachment) {
  const url = await fileObjectUrl(attachment)
  const a = Object.assign(document.createElement("a"), { href: url, download: attachment.file!.name })
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
```

- Images: cache object URLs per attachment ID while the panel is open; revoke them on close.
- The server sends images `inline` and everything else as an attachment, with
  `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`.
  Never put the blob into an `<iframe>`.

---

## 15. Search and the command palette

`GET /search` mirrors the web-UI's `domain/search.ts` (word-start matching, the same ranking,
snippets), on the server, across all workspaces.

| Parameter | Meaning |
|---|---|
| `q` | Terms separated by spaces (at most 10, 200 characters). Empty = no text filter (newest first). |
| `workspace_id` | Only this workspace (archived ones included then). Without it, archived workspaces are excluded. |
| `starred`, `has_notes`, `has_subtopics`, `recent` | The palette's filter chips (`recent` = edited in the last 7 days). |
| `tag` | Repeatable tag **name** (ignoring case); topics with any of them. |
| `limit` | 1–100, default 60. |

Response: `{terms, workspaces: [{workspace, score}], topics: [{topic, workspace, field, score, snippet, note_title}]}`.
`field` is the weakest field a term matched in (`title` > `tag` > `description` > `note`),
or `filter` without a query. `snippet` and `note_title` are set for description and note
matches.

In `command-palette.tsx`:
- Replace `searchTopics` / `searchWorkspaces` over the store with a request:
  - debounce 150 ms;
  - cancel the previous request with an `AbortController`;
  - ignore `isAbort()` errors.
- **Recent topics** (no query, no filters): `GET /search?limit=6`.
- The workspace results list is hidden when `has_notes`, `has_subtopics`, `recent` or a tag
  filter is active, as today.
- **Tag chips**: `GET /tags` once per palette open. Show distinct names (several workspaces can
  have the same name); with a workspace scope, only that workspace's tags.
- **Selecting a result**:
  1. navigate to `/w/${hit.workspace.id}`;
  2. after it loads, select `toLocal(hit.topic.id)`;
  3. open the details panel on the Notes tab when `field === "note"`.
- **Actions** (create workspace, theme…) stay local.

Search reads saved data. Changes still in the queue appear once they're sent, typically under
a second later.

---

## 16. Several tabs and devices

The server keeps whatever was saved last ("last write wins") per field, except note text,
which is protected by versions (section 12). In an open workspace, other people's changes
arrive over the live socket (section 22); the steps below cover the rest. To keep screens
fresh:

- **Tabs of one browser:** after the queue sends ops for a workspace, broadcast
  `{type: "changed", workspaceId}` on a `BroadcastChannel("lattice:data")`. Another tab with
  that workspace open reloads it (`loadWorkspace`) when its own queue for it is idle.
- **Other devices:** reload the open workspace when the tab becomes visible again after more
  than 60 seconds hidden, and refresh the workspace list when returning to the dashboard.
- **One queue per tab:** each tab sends its own changes. Tabs share the persisted queue key,
  so take a Web Lock (`navigator.locks.request("lattice:sync", …)`) around `pump()`: only one
  tab sends at a time. At start-up, a tab adopts ops persisted by a tab that was closed.

---

## 17. Error handling reference

| Status | Where | What the app does |
|---|---|---|
| `0` (network) | queue | Retry with backoff (1, 2, 5, 10, 30 s); indicator "Offline". Never drop changes. |
| `0` | loading, search | "Can't reach the server" with Retry. |
| `401` | anywhere | Handled by the client (refresh, retry once; or sign-out). |
| `404` | queued `DELETE` | Success (already gone). |
| `404` | queued `PATCH`/`POST` | Drop silently, reload the workspace (deleted elsewhere). |
| `404` | opening a workspace | The not-found page. |
| `403` `role_required` | queued op | Your role changed (e.g. made a viewer): drop the queue for that workspace, reload it, toast "You can no longer edit this workspace". `data.role` is the role needed. |
| `404` | anything in a shared workspace | You were removed (or it was deleted): leave it, back to the dashboard, refresh the list. |
| `409` `note_conflict` | note save | Section 12: keep the text, offer "Use theirs" / "Keep mine". |
| `409` `note_locked` | note save or delete | Someone else is typing in it (section 22): keep the text, show `data.holder.full_name`. |
| `409` | relationship, tag rename | Reload; or for tags offer "Use existing tag" (`data.existing_tag_id`). |
| `413` / `415` | upload | The message beside the file. |
| `422` | queued op | Drop it, reload, toast `Couldn't save: <label>` with the server's message. |
| `422` | awaited forms (create workspace…) | `error.fieldErrors[field]` beside the field. |
| `429` | anywhere | Wait `Retry-After` seconds, then retry. |
| `5xx` | queue | Retry with backoff. |
| `5xx` | awaited action | `toast.error("Something went wrong", { description: \`Reference: ${requestId}\` })`. |

There is no `403 email_unverified` any more: an account is created only once its sign-up
code is entered (Part 1, section 3), so every signed-in account is confirmed and the queue
needs no branch for it.

---

## 18. What to delete from the prototype

| File / code | Why |
|---|---|
| `persist(…)` around `knowledge-store` and the `lattice:knowledge` key | Content lives on the server. Remove the key once at start-up (Part 1, section 12). |
| `domain/seed.ts`, `resetDemoData`, "Reset demo data" | The server seeds new accounts. |
| `domain/templates.ts` data, `getTemplate`, `instantiateTemplate` (and `buildWorkspace`'s template branch) | `GET /templates` and `template_id`. |
| `cloneWorkspace` | `POST /workspaces/{id}/duplicate`. |
| `domain/search.ts` (`searchTopics`, `searchWorkspaces`, `tagNamesInScope`) | `GET /search`, `GET /tags`. |
| Snapshot history in `store/history.ts` | Commands (section 7). |
| `viewports` (and `viewModes`) in `lattice:ui` | The viewport is on the server; view modes referred to old IDs. |
| `newId(prefix)` | `newLocalId()` (section 4). |
| `useTopicCounts()` in `store/selectors.ts`, `useWorkspaceTopics` in `workspace-card.tsx` | `topicCount` and `preview` on the workspace. |
| "Prototype: only the name is stored" | Real uploads. |

Keep the pure topic, relationship and content operations in `domain/`. They still compute the
optimistic local state.

---

## 19. Implementation order and test checklist

### Order

1. Wire types, mappers, `sync/ids.ts`.
2. The change queue with persistence, status and sign-out hooks. Unit-test merging and tmp
   resolution with a fake `request`.
3. Loaders and the workspace list (dashboard, sidebar, My Workspaces, Starred, Archived) with
   cards from `topicCount`/`preview`. Remove the `persist` middleware.
4. Opening a workspace: topics, relationships, tags, viewport. Then topic actions through the
   queue: create, edit, collapse, drag, move, reorder, delete with the undo window.
5. Command-based history.
6. Relationships, then tags, then notes (JSON editor), then attachments (links/code, then
   uploads and blob display).
7. Copy, paste and duplicate; workspace create (with templates), duplicate and delete.
8. Search and the command palette.
9. Several tabs (BroadcastChannel, Web Lock around `pump`).

### Manual test checklist

| # | Scenario | Expected |
|---|---|---|
| 1 | New account | Dashboard shows "Getting started" (starred), with counts and a mini map |
| 2 | Create a workspace from a template | One `POST /workspaces`; the canvas looks like the template preview |
| 3 | Add a topic, rename it at once, add a child under it | Network: create, then the child's create with the real parent ID; the rename folded into the create or sent after it |
| 4 | Drag 5 cards | One positions `PATCH` at drag end |
| 5 | Type in a note for 10 s without pausing | About 2 `PATCH /notes/{id}` (every 5 s), then one more 1.5 s after stopping |
| 6 | Delete a topic, click Undo within 6 s | No `DELETE` sent; the topic is back with its notes |
| 7 | Delete a topic, wait 7 s, press Ctrl+Z | One `DELETE` sent; Ctrl+Z skips it |
| 8 | Rename, Ctrl+Z, Ctrl+Shift+Z | Three `PATCH`es; the final title wins after a reload |
| 9 | Go offline (DevTools), make 5 changes, reload, go online | Indicator "Offline: 5 changes…"; after reload and reconnect, all 5 are saved |
| 10 | Copy a subtree, paste into another workspace | One `POST …/topics/copy`; tags reused or created by name; files open in the copy |
| 11 | Duplicate a topic | Copy titled "… (copy)" right below, same index + 1 |
| 12 | Make the server reject a change (e.g. delete the parent in another tab, then add a child here) | Toast "Couldn't save"; the workspace reloads to the saved state |
| 13 | Upload a 30 MB file / an `.exe` | Rejected before sending / "Unsupported file type…" |
| 14 | Upload an image | Progress bar; the thumbnail shows (blob URL) |
| 15 | Search "own" in the palette | Results from every active workspace; choosing one opens it and selects the topic |
| 16 | Two tabs on the same workspace; rename in one | The other shows the new title within a moment |
| 17 | Sign out with a change pending | The change is sent first; then `/login`. Offline: "Sign out with unsaved changes?" |
| 18 | Sign in as another user in the same browser | No workspaces, queue or history from the first user |

---

## 20. Endpoint reference

All paths are under `/api/v1` and need `Authorization: Bearer <access token>`.

| Method | Path | Section |
|---|---|---|
| GET | `/templates` | 8 |
| GET, POST | `/workspaces` | 8 |
| GET, PATCH, DELETE | `/workspaces/{id}` | 8 |
| POST | `/workspaces/{id}/open` | 8 |
| POST | `/workspaces/{id}/duplicate` | 8 |
| GET, POST | `/workspaces/{id}/topics` | 9 |
| POST | `/workspaces/{id}/topics/copy` | 10 |
| PATCH | `/workspaces/{id}/canvas/positions` | 9 |
| GET, PUT | `/workspaces/{id}/canvas/viewport` | 9 |
| GET, PATCH, DELETE | `/topics/{id}` | 9 |
| GET | `/topics/{id}/children` | 9 |
| PATCH | `/topics/{id}/move` | 9 |
| GET, POST | `/workspaces/{id}/relationships` | 11 |
| GET | `/topics/{id}/relationships` | 11 |
| GET, PATCH, DELETE | `/relationships/{id}` | 11 |
| GET, POST | `/topics/{id}/notes` | 12 |
| GET, PATCH, DELETE | `/notes/{id}` | 12 |
| GET | `/tags` | 13 |
| GET, POST | `/workspaces/{id}/tags` | 13 |
| GET, PATCH, DELETE | `/tags/{id}` | 13 |
| GET, PUT | `/topics/{id}/tags` | 13 |
| POST, DELETE | `/topics/{id}/tags/{tagId}` | 13 |
| GET, POST | `/topics/{id}/attachments` | 14 |
| POST | `/topics/{id}/attachments/upload` | 14 |
| GET, PATCH, DELETE | `/attachments/{id}` | 14 |
| GET | `/attachments/{id}/download` | 14 |
| GET | `/search` | 15 |
| GET | `/workspaces/{id}/members` | 21 |
| PATCH, DELETE | `/workspaces/{id}/members/{userId}` | 21 |
| POST | `/workspaces/{id}/invites` | 21 |
| POST | `/workspaces/{id}/invites/{inviteId}/resend` | 21 |
| DELETE | `/workspaces/{id}/invites/{inviteId}` | 21 |
| GET | `/invites/{token}` (**no sign-in**) | 21 |
| POST | `/invites/{token}/accept` | 21 |
| WebSocket | `/workspaces/{id}/live` (token sent as the first message) | 22 |

The interactive reference with every schema is at `/api/v1/docs` in development
(`EXPOSE_DOCS`).

---

## 21. Sharing: members, invites and roles

A workspace has one **owner** and up to two more people, each an **editor** or a
**viewer** (3 people at most, the owner included). People join by accepting an emailed
invite. Every workspace response carries your `role`, the `owner`, `member_count` and
`my_color`.

### What each role may do (hide or disable the rest)

| | Viewer | Editor | Owner |
|---|---|---|---|
| See everything, search it, download files | ✓ | ✓ | ✓ |
| Star, archive (for themselves), open, pan/zoom, fold branches (for themselves) | ✓ | ✓ | ✓ |
| See the member list | ✓ | ✓ | ✓ |
| Change topics, positions, notes, relationships, tags, attachments | | ✓ | ✓ |
| Rename / re-icon / recolour the workspace, duplicate it, copy topics out of it | | ✓ | ✓ |
| Invite, cancel or resend invites, change roles, remove people, delete the workspace | | | ✓ |
| Leave | ✓ | ✓ | (delete instead) |

The server enforces all of this (`403` with `data.code = "role_required"` and `data.role`
= the role needed); the UI should simply not offer what the role can't do. For a viewer,
make the canvas and details panel read-only, but keep folding, panning and zooming: those
are theirs. Folding is per person: a `PATCH /topics/{id}` with **only** `is_collapsed` works
for viewers and changes only their own view. Show `updated_by` as "Edited by Bob · 2 min ago"
using the member list.

`GET /workspaces?scope=owned` lists workspaces you own, `scope=shared` those shared with you
(a "Shared with me" view); the default `all` lists both. Every member has their own star,
archive and "last opened", so archiving a shared workspace only hides it from your list.

### Members

`GET /workspaces/{id}/members` (any member), captured as the owner:

```json
{
  "members": [
    { "user_id": "77a9bd19-…", "full_name": "Ada Lovelace", "email": "ada@example.com",
      "role": "owner", "color": 0, "joined_at": "2026-12-11T06:34:01.748199Z" },
    { "user_id": "4b267850-…", "full_name": "Bob Byte", "email": "bob@example.com",
      "role": "editor", "color": 1, "joined_at": "2026-12-11T06:34:01.811138Z" }
  ],
  "invites": [
    { "id": "ba2bd099-…", "email": "cy@example.com", "role": "viewer", "invited_by": "77a9bd19-…",
      "created_at": "2026-12-11T06:34:01.827970Z", "expires_at": "2026-12-18T06:34:01.827970Z",
      "email_status": "sent" }
  ],
  "limit": 3
}
```

`invites` lists pending invites, and only for the owner (others get `[]`). `email_status`:
`queued` (sending), `sent`, or `failed` → show "Couldn't send. Resend or copy the link".

| Action | Request | Response |
|---|---|---|
| Change a role (owner) | `PATCH /workspaces/{id}/members/{userId}` `{"role": "editor" \| "viewer"}` | the member; `409 owner_role_fixed` for the owner |
| Remove someone (owner) | `DELETE /workspaces/{id}/members/{userId}` | `204` |
| Leave | `DELETE /workspaces/{id}/members/{yourUserId}` | `204`; the owner gets `409 owner_cannot_leave` ("delete it instead") |

Removing or leaving also clears that person's folding and viewport of the workspace.

### Inviting (owner)

`POST /workspaces/{id}/invites` `{"email": "bob@example.com", "role": "editor"}` → `201`
(captured):

```json
{
  "invite": { "id": "117bd54e-…", "email": "bob@example.com", "role": "editor",
    "invited_by": "77a9bd19-…", "created_at": "2026-12-11T06:34:01.777242Z",
    "expires_at": "2026-12-18T06:34:01.777242Z", "email_status": "queued" },
  "invite_url": "http://localhost:5173/invite/tW1SwftdxT2c96Kq5q-jePre3sh5uPVtOELGPF-pKuI"
}
```

The email is sent right after the response. `invite_url` is returned **only here** (the
server keeps just a hash of it): show it with a "Copy link" button, so the owner can share
it if the email is slow. Inviting the same address again replaces the invite (new link,
the old one stops working); so does `POST …/invites/{inviteId}/resend` (same response
shape; the invite gets a **new id**). `DELETE …/invites/{inviteId}` cancels it (`204`).
Invites expire after 7 days.

| Status | `data.code` | Show |
|---|---|---|
| `409` | `already_member` | "Bob is already in this workspace." |
| `409` | `workspace_full` (`data.limit`: 3) | "A workspace can have 3 people, you included." Pending invites count, so cancel one to free a place. |
| `422` | field `email` | "That's you." for your own address; otherwise an invalid address |
| `429` | | "You've sent a lot of invites today." (20 a day), `Retry-After` |

### The invite page (`/invite/:token` in the web-UI)

The email links to `FRONTEND_URL/invite/<token>`. Add this route **outside** `RequireAuth`.

1. `GET /invites/{token}` (no sign-in, `auth: false`), captured:

   ```json
   { "status": "pending", "email": "bob@example.com", "role": "editor",
     "workspace": { "id": "c3ac78b6-…", "name": "Product roadmap", "icon": "🗂️", "color": "blue" },
     "invited_by": { "full_name": "Ada Lovelace" } }
   ```

   `status`: `pending`; `expired`, `revoked` or `accepted` ("This invite can't be used any
   more. Ask Ada for a new one."); `full` (the workspace filled up meanwhile). Unknown
   token: `404` ("This link isn't valid").
2. Show "Ada Lovelace invited you to **Product roadmap**. You can edit it."
   - Not signed in: "Sign in" / "Create an account" links to `/login` or `/register` with
     `?email=<invite email>&next=/invite/<token>`, the email prefilled. A new invitee
     signs up, enters the emailed code on `/verify-email` (which creates the account and
     signs in, Part 1), and `next` brings them back here.
   - Signed in with another address: "This invite is for bob@example.com" and "Sign out".
3. "Join" → `POST /invites/{token}/accept` → `200` with the workspace (your `role`,
   `my_color`). Add it to the store's workspace list and open `/w/<id>`. Accepting again
   once you are a member also returns `200`.

| Status | `data.code` | Show |
|---|---|---|
| `403` | `invite_email_mismatch` | "This invite is for bob@example.com. Sign in with that address." |
| `404` | | "This link isn't valid." |
| `409` | `workspace_full` | "This workspace is full." |
| `410` | `invite_expired`, `invite_revoked`, `invite_used` | "This invite can't be used any more. Ask for a new one." |

The `next` value `/invite/<token>` passes Part 1's `safeNext` as is. Don't log or send the
token anywhere else; the API also keeps it out of its logs.


---

## 22. Live updates: one socket per open workspace

While a workspace is open, the web app keeps one WebSocket to it per tab. Changes are
still **saved over REST** exactly as before; the socket only tells everyone else what
changed, who is here and which card each person has selected, and who is typing in which
note. Nothing is ever sent through the socket that a reload wouldn't also show.

New files:

```
src/lib/live/socket.ts      # connect, auth, reconnect, close codes
src/lib/live/apply.ts       # event kind → store update
src/lib/live/presence.ts    # who is here, selections, note locks (a small store)
```

### Tagging your own requests: `X-Client-Id`

Make one id per tab at start-up (`crypto.randomUUID()`, not persisted) and send it on
**every** API request as `X-Client-Id` (add it in `send()` of `lib/api/client.ts`). The
socket's `auth` message carries the same id. Every event says `mine: true` when it was
caused by a request with this tab's id, so the tab can skip its own echoes (the store
already holds that state; see "Applying events" for the one exception). Ids are 1-64
characters of `A-Z a-z 0-9 _ -`; anything else is ignored.

### Connecting

```ts
// src/lib/live/socket.ts
const url = API_BASE_URL.replace(/^http/, "ws") + `/workspaces/${workspaceId}/live`
const ws = new WebSocket(url)
ws.onopen = async () => {
  ws.send(JSON.stringify({
    type: "auth",
    token: await getAccessToken(),
    client_id: CLIENT_ID,
    since: lastEventId, // from GET /workspaces/{id} (or the last event applied); null = none
  }))
}
```

- The page's origin must be one of the API's `CORS_ORIGINS`, else the handshake fails
  (`403`).
- The first message must be `auth`, within 10 seconds. The token goes in the message, never
  in the URL.
- **Keep it authorised:** every 60 seconds the server checks each socket. An expired token
  closes it with `4401` unless a fresh one came. So, while the socket is open, set a timer
  for shortly before the access token expires; at that point call `getAccessToken()` (it
  refreshes early) and send `{type: "auth", token, client_id}` again. Signing out elsewhere
  or being removed also closes it.
- `last_event_id` is a new field on every workspace response (`WorkspaceRead`, null when the
  workspace has no events yet). Add it to the type in section 3:

  ```ts
  last_event_id: number | null // newest live event when read; connect with since = this
  ```

  Load the workspace over REST, then connect with `since` set to the `last_event_id` that
  came with it. Anything saved between the two arrives as catch-up events, so nothing falls
  in the gap.

### What the server sends

After `auth`, once (captured):

```json
{ "type": "ready",
  "connection_id": "580a66b5-…", "role": "editor", "color": 1,
  "last_event_id": 4, "resync": false,
  "presence": [ { "connection_id": "580a66b5-…", "user_id": "03fedf37-…", "full_name": "Bob",
                  "color": 1, "selected_topic_id": null } ],
  "locks": [] }
```

- `presence` lists every open tab, yours included (match `connection_id`). One person
  can have several tabs: show each **person** once (group by `user_id`).
- `locks` lists notes someone is typing in: `{note_id, topic_id, user_id, connection_id,
  expires_at}`.
- `resync: true`: you were away too long (more than 500 events, or longer than the server
  keeps them: 24 hours). Reload the workspace over REST (`loadWorkspace`). Then carry on with
  this socket; no reconnect is needed.
- Then, if `since` was given and `resync` is false, the missed events follow, in order.
  Each event's `id` increases; remember the last one applied for the next reconnect.

A change someone saved (captured):

```json
{ "type": "event", "id": 5, "kind": "topic.upserted",
  "by": "03fedf37-…", "mine": false,
  "data": { "items": [ { "id": "72599b46-…", "title": "Roadmap", "parent_id": null,
    "note_count": 1, "attachment_count": 0, "updated_by": "03fedf37-…", "…": "…" } ] } }
```

Other messages:

```jsonc
{ "type": "presence", "action": "join" | "leave" | "select", "connection_id": "…",
  "user_id": "…", "full_name": "Ada", "color": 0, "selected_topic_id": "…" | null }
{ "type": "lock", "note_id": "…", "topic_id": "…", "holder": { "user_id": "…",
  "connection_id": "…", "expires_at": "…" } | null }    // null: released
{ "type": "lock.result", "note_id": "…", "ok": true | false, "holder": { … } | null }
{ "type": "access", "role": "viewer" }                  // your role changed
```

### Applying events (`src/lib/live/apply.ts`)

Each event carries the same JSON the REST endpoints return, so the store needs no extra
request. Kinds:

| `kind` | `data` | Store update |
|---|---|---|
| `workspace.updated` | `{id, name, description, icon, color, updated_at}` | merge into the workspace (only shared fields: your star/archive are yours) |
| `workspace.deleted` | `{id}` | leave the workspace, toast "This workspace was deleted"; the socket then closes with `4404` |
| `topic.upserted` | `{items: TopicRead[]}` | upsert each (create, edit, move, re-order, tags, note/attachment counts) |
| `topic.deleted` | `{ids: string[]}` | remove those topics, which is the whole subtree, and their notes, attachments and relationships |
| `note.upserted` / `note.deleted` | `NoteRead` / `{id, topic_id}` | upsert / remove |
| `attachment.upserted` / `attachment.deleted` | `AttachmentRead` / `{id, topic_id}` | upsert / remove |
| `relationship.upserted` / `relationship.deleted` | `RelationshipRead` / `{id}` | upsert / remove |
| `tag.upserted` / `tag.deleted` | `TagRead` / `{id}` | upsert / remove (the topics that had it come as `topic.upserted`) |
| `member.added` / `member.updated` | the member item (section 21) | upsert in the members list; `member_count` |
| `member.removed` | `{user_id}` | remove from the members list. If it's you: the socket closes with `4403` next |
| `resync` | `{}` | reload the workspace over REST (sent after copying topics into it) |

Rules:

- **Your own changes (`mine: true`):** skip them while this tab still has queued ops for
  the workspace: the store is already ahead. When the queue is idle, apply them like any
  other event. That way the store ends up exactly as the server has it, `updated_at`
  included.
- **Someone else's change to something you have unsent edits for:** keep your pending
  values for the fields you changed (your queued op will overwrite them on the server
  anyway), and take the rest from the event.
- **`is_collapsed` is not in `topic.upserted`.** Folding a card is per person, so keep your
  own value when upserting a topic. Folding sends no event.
- A note edit doesn't send `topic.upserted`; if you show the topic's "last edited" time,
  take the newer of it and the note's `updated_at`.
- Ignore events with an `id` at or below the last one applied (can happen around a
  reconnect).
- An event for something not in the store (e.g. an upsert of a note in a topic you never
  loaded): upsert anyway; it's the server's current state.

### Presence and selections

- Show the people here (one avatar each, in their `color`) in the workspace header.
- When the user selects a card, send `{type: "select", topic_id}` (`null` when nothing is
  selected), at most 4 times a second. Draw a ring in the person's colour around each card
  others have selected.
- `presence` `leave` removes that tab; a person disappears when their last tab has left.
- Viewers send `select` too.

### Note locks: one person types in a note at a time

Editors only. Viewers' requests are refused (`ok: false`).

1. When the note editor gets focus, send `{type: "lock", note_id}`.
   - `lock.result` `ok: true`: type away. While typing, send `{type: "renew", note_id}`
     every 10 seconds (a lock lasts 30 seconds from the last take or renew).
   - `ok: false`: someone else holds it. Keep the editor read-only and show
     "Bob is editing…" (`holder.user_id` → the member's name). Try again when a `lock`
     message says it was released (`holder: null`) or when its `expires_at` passes.
2. When the editor loses focus, or the note or tab closes, send `{type: "unlock", note_id}`
   after the last save has been sent.
3. Everyone gets `lock` messages: show a small badge on the card (`topic_id`) and lock the
   note's editor for others. Treat a lock as released once `expires_at` has passed, even
   without a message (the holder may have crashed).
4. The same person in another tab can take over their own lock.
5. If your socket drops, your locks are kept for 10 seconds, so saves still in flight get
   through; after reconnecting, send `lock` again for the note you're in.
6. The server enforces this on REST too: saving or deleting a note another person holds
   returns `409` (captured):

   ```json
   { "message": "Bob is editing this note",
     "data": { "code": "note_locked",
               "holder": { "user_id": "03fedf37-…", "full_name": "Bob",
                           "expires_at": "2026-12-11T07:09:34.242454Z" } } }
   ```

   Keep the user's text and show "Bob is editing this note. Your changes weren't saved."
   with a "Copy my text" button. Without a socket (no lock taken), saves are allowed when
   nobody else holds the lock. Deleting the whole **topic** is allowed even while a note
   in it is locked.

### Closing and reconnecting

| Close code | Meaning | Do |
|---|---|---|
| `1000` | normal | nothing |
| `1006`, `1011`, `1012`, `1013` | network, server restart, server overloaded | reconnect with backoff (1, 2, 5, 10, 30 s, plus up to 1 s of random jitter) and `since` = the last event id applied |
| `4401` | token missing, expired or revoked | `refreshAccessToken()`, reconnect once; if that fails, the session is over (Part 1) |
| `4403` | you were removed from the workspace | leave it, back to the dashboard, toast "You were removed from <name>" |
| `4404` | no access, or the workspace was deleted | leave it, toast, refresh the workspace list |
| `4409` | more than 5 tabs on this workspace | don't reconnect; show "Open in too many tabs" with a "Reconnect" button |

- Show a small "Live" / "Reconnecting…" indicator. While disconnected, the app keeps
  working: saves go over REST as before, and the next `ready` catches it up.
- Close the socket when leaving the workspace, and on sign-out (`beforeSignOut`).
- When the tab becomes visible after being hidden, reconnect at once if the socket is
  closed (don't wait for the backoff).
- With live updates in place, section 16's "reload when the tab becomes visible after 60
  seconds" is no longer needed for the open workspace; keep the `BroadcastChannel` for the
  dashboard.

### Limits

Messages to the server are at most 4 KB and 20 a second (more are dropped). At most 5
sockets per person per workspace; a 6th closes the oldest with `4409`.
