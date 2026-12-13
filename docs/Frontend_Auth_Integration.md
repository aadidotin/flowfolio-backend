# Frontend Integration, Part 1: API Client and Authentication

How the web-UI (`../web-UI`, React 19 + React Router 8 + Zustand 5 + Vite) connects to this
backend for **signing up, signing in, staying signed in, and signing out**, and the shared
**API client** every later integration builds on.

Part 2 (`Frontend_API_Integration.md`, written after backend Phase 10) covers workspaces,
topics, canvas, relationships, notes, tags, attachments and search. It relies on the client,
the error type and the session hooks defined here.

> All request and response examples below were captured from the running API, not written
> from memory. If the API changes, update this document in the same commit.

---

## Contents

1. [Decisions this document implements](#1-decisions-this-document-implements)
2. [Local development setup](#2-local-development-setup)
3. [Auth API reference](#3-auth-api-reference)
4. [How the session works](#4-how-the-session-works)
5. [File layout in the web-UI](#5-file-layout-in-the-web-ui)
6. [The API client](#6-the-api-client)
7. [The session module (tokens, refresh, sign-out)](#7-the-session-module-tokens-refresh-sign-out)
8. [The auth store and app start-up](#8-the-auth-store-and-app-start-up)
9. [Routes and guards](#9-routes-and-guards)
10. [Sign-in and sign-up pages](#10-sign-in-and-sign-up-pages)
11. [Replacing the mock user, profile, sign-out](#11-replacing-the-mock-user-profile-sign-out)
12. [Browser storage policy](#12-browser-storage-policy)
13. [Multiple tabs](#13-multiple-tabs)
14. [Error handling reference](#14-error-handling-reference)
15. [Security notes](#15-security-notes)
16. [What Part 2 relies on](#16-what-part-2-relies-on)
17. [Implementation order and test checklist](#17-implementation-order-and-test-checklist)

---

## 1. Decisions this document implements

Recorded in section 15 of `Backend_Architecture_Blueprint.md`:

| Topic | Decision |
|---|---|
| Token transport | Both tokens arrive in the JSON response body. The access token is sent as `Authorization: Bearer …`. No cookies. |
| Token storage | Access token **in memory only**. Refresh token in `localStorage`, so a reload keeps the user signed in. |
| Refresh tokens | Single-use and rotated. Presenting a used one **revokes the whole session** (theft detection). The frontend must therefore **never refresh twice with the same token, across all tabs** (sections 7 and 13). |
| Logout | `POST /auth/logout` revokes the session immediately. The access token stops working at once, not after 15 minutes. |
| Brute force | Failed logins are limited per email (5 per 15 min) and per IP address (20 per 15 min); registrations to 10 per IP per hour. Over a limit the API returns `429` with `Retry-After` (seconds). |
| Email confirmation | Sign-up creates **no account**: it saves a pending sign-up, emails a 6-digit code and returns a private `signup_ticket`. Entering the code (`POST /auth/register/confirm`) creates the account, already confirmed, and signs in. Signing up again with the same email replaces the pending sign-up (new ticket; the old one stops working). Every account is confirmed, so there is no "unconfirmed" state and no `email_unverified` error any more. |
| Sample data | Created by the backend at registration (Phase 10). The frontend just shows the dashboard. |
| Prototype data | Not imported. The web-UI's demo seed and "Reset demo data" are removed. |
| Content in the browser | In memory only. `localStorage` keeps the refresh token, the user-tagged queue of unsent changes (Part 2) and UI preferences. |
| Sign-out | Send pending changes, revoke the session, clear everything, and sign out the other tabs. |
| CORS | Explicit origins. **Credentials are disabled**, so do not use `credentials: "include"`. |

---

## 2. Local development setup

**Backend** (this repository):

```bash
uv run alembic upgrade head
uv run fastapi dev            # http://127.0.0.1:8000, docs at http://127.0.0.1:8000/api/v1/docs
```

**Web-UI**: create `web-UI/.env.local` (Vite loads it automatically; git-ignored):

```bash
VITE_API_URL=http://localhost:8000/api/v1
```

Open the app at **`http://localhost:5173`**. The backend's default `CORS_ORIGINS` is
`["http://localhost:5173"]`, and `http://127.0.0.1:5173` is a *different* origin that
would be blocked. To use another origin, add it to `CORS_ORIGINS` in the backend `.env`.

There is no `src/vite-env.d.ts` in the web-UI yet. Add one so the variable is typed:

```ts
// src/vite-env.d.ts
/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string
}
interface ImportMeta {
  readonly env: ImportMetaEnv
}
```

**Useful backend settings for testing** (backend `.env`, then restart):

| Setting | Use |
|---|---|
| `ACCESS_TOKEN_EXPIRE_MINUTES=1` | Exercise refreshing every minute instead of every 15. |
| `REFRESH_TOKEN_EXPIRE_DAYS=…` | Sessions slide: each refresh issues a new refresh token valid this many days (default 7), so active users stay signed in and users idle longer than that must sign in again. |
| `LOGIN_MAX_FAILURES_PER_EMAIL=2` | Reach the `429` quickly. |

**Production:** build with `VITE_API_URL=https://api.example.com/api/v1`, and set the
backend's `CORS_ORIGINS=["https://app.example.com"]`.

---

## 3. Auth API reference

Base URL: `${VITE_API_URL}`, for example `http://localhost:8000/api/v1`.

The success and error bodies below are real responses.

**Every error** has the shape:

```jsonc
{
  "message": "Human-readable summary",
  "data": { ... },                                   // only on some errors
  "errors": [{ "field": "email", "message": "…" }]   // only on 422
}
```

**Every response** carries an `X-Request-ID` header. Show it in "something went wrong"
messages so a report can be matched to the server logs.

A cross-origin page can read only the response headers the API's CORS configuration exposes:
`X-Request-ID`, `Retry-After`, `Content-Disposition`, `Deprecation`, `Sunset` and `Link`.
Any other header reads as `null` in the browser, even though it shows in the network tab.

Timestamps are ISO 8601 UTC strings (`"2026-12-10T06:26:21.787817Z"`); convert them with
`Date.parse()`.

### `POST /auth/register` — start a sign-up

Request (JSON):

```json
{ "email": "ada@example.com", "password": "at-least-8-chars", "full_name": "Ada Lovelace" }
```

| Field | Rules |
|---|---|
| `email` | A valid address. The server trims it and lower-cases it. |
| `password` | 8–128 characters, kept exactly as typed (never trim passwords). |
| `full_name` | 1–100 characters after trimming. |

`202 Accepted`. **No account is created yet and no tokens are returned.** The server saves
a pending sign-up and emails a 6-digit code, valid for 15 minutes (in development, with
`EMAIL_BACKEND=console`, the code is printed in the API's log). Keep the ticket (only this
browser gets it) and show the code screen (section 10).

```jsonc
{
  "signup_ticket": "kX2v…",   // send it with the code to /auth/register/confirm
  "email": "ada@example.com", // normalised (trimmed, lower-cased)
  "resend_in": 60             // seconds until "Send a new code" is allowed
}
```

Signing up again with the same email (for example after a typo in the name) updates the
pending sign-up in place: new name, password and ticket (the previous ticket stops
working) and a new code. If the address already got 5 codes this hour, no new code goes
out: the last code sent stays valid, and `resend_in` says how long until another can be
sent. A pending sign-up is kept for 24 hours after the last sign-up or resend.

| Status | Body / meaning |
|---|---|
| `409` | `{"message": "An account with this email already exists"}` (a confirmed account; a pending sign-up never gives `409`) |
| `422` | `{"message": "Validation failed", "errors": [{"field": "email", "message": "value is not a valid email address: …"}, {"field": "password", "message": "String should have at least 8 characters"}, {"field": "full_name", …}]}` |
| `429` | `{"message": "Too many attempts. Try again later."}`, header `Retry-After: <seconds>` (more than 10 registrations from one address within an hour; **409s count too**) |

### `POST /auth/login` — sign in

**Form-encoded, not JSON** (OAuth2 password flow). The email goes in the field named
**`username`**:

```http
POST /api/v1/auth/login
Content-Type: application/x-www-form-urlencoded

username=ada%40example.com&password=at-least-8-chars
```

`200 OK`:

```jsonc
{
  "access_token": "eyJhbGciOi…",
  "token_type": "bearer",
  "expires_in": 900,                 // seconds (15 min)
  "refresh_token": "eyJhbGciOi…",
  "refresh_token_expires_in": 604800 // seconds (7 days)
}
```

| Status | Body / meaning |
|---|---|
| `401` | `{"message": "Incorrect email or password"}` (`WWW-Authenticate: Bearer`). The same answer for an unknown email and a wrong password. |
| `403` | `{"message": "This account is disabled"}`. Only reported after a correct password. |
| `403` | `{"message": "Finish signing up: enter the code we sent to your email", "data": {"code": "signup_pending", "signup_ticket": "…", "email": "ada@example.com", "resend_in": 0}}`. No account has this email, but a sign-up with this password is waiting for its code (for example the tab was closed). The ticket is **new** (the previous one stops working); store it and open the code screen. No code is sent by this; the screen offers "Send a new code". With a wrong password you get the normal `401`. |
| `422` | Sending JSON instead of a form gives `{"errors": [{"field": "username", "message": "Field required"}, {"field": "password", …}]}` |
| `429` | `{"message": "Too many attempts. Try again later."}` with `Retry-After: 900`. Returned when there were 5 failures for this email, or 20 from this address, in the last 15 minutes. It is checked **before** the password, so even the right password gets `429` while locked. A successful sign-in resets the email's counter. |

### `POST /auth/refresh` — get new tokens

Request (JSON): `{ "refresh_token": "<current refresh token>" }`

`200 OK`: the same shape as login, with a **new** refresh token. The old one is now used
up; store the new one **before** anything else can read the old one (section 7).

| Status | Body / meaning |
|---|---|
| `401` | `{"message": "Invalid or expired refresh token"}`. The token is expired, unknown or revoked, or **it was already used**. In the last case the server revokes the whole session: the new tokens from the earlier refresh stop working too (verified: refresh, access and `/users/me` all return `401` afterwards). Treat every `401` here as "session over". |

### `POST /auth/logout` — end the session

Request (JSON): `{ "refresh_token": "<current refresh token>" }`. `204 No Content`.

Logout is idempotent: an unknown, expired or already-revoked token also gets `204`. An
empty string gets `422`, so don't call it when there's no token. The session's access tokens
stop working immediately.

### `POST /auth/register/confirm` — enter the code

No sign-in needed. Request (JSON): `{ "signup_ticket": "kX2v…", "code": "123456" }`
(exactly 6 digits). `201 Created`: the same tokens as login. The account now exists,
already confirmed, with its sample workspace, and this is its first session; the pending
sign-up is gone, so the ticket can't be used again.

| Status | Body / meaning |
|---|---|
| `422` | `{"message": "Validation failed", "errors": [{"field": "code", "message": "That code isn't right"}]}`; also for a code that isn't 6 digits |
| `400` | `{"message": "This code has expired. Ask for a new one.", "data": {"code": "code_expired"}}` (15 minutes) |
| `400` | `{"message": "Too many wrong tries. Ask for a new code.", "data": {"code": "code_spent"}}` (5 wrong tries; even the right code is refused now) |
| `400` | `{"message": "This sign-up has expired. Please sign up again.", "data": {"code": "signup_expired"}}` (unknown ticket, a ticket replaced by a later sign-up or sign-in, or a pending sign-up past its 24 hours) |
| `409` | `{"message": "An account with this email already exists"}` (an account was created for this email meanwhile) |

Two confirms of the same ticket at once create one account; the second gets
`signup_expired`.

### `POST /auth/register/resend` — email a new code

No sign-in needed. Request (JSON): `{ "signup_ticket": "kX2v…" }`. `204 No Content`; the
previous code stops working, and the pending sign-up is kept for another 24 hours.

| Status | Body / meaning |
|---|---|
| `400` | `{"message": "This sign-up has expired. Please sign up again.", "data": {"code": "signup_expired"}}` |
| `429` | `{"message": "Please wait a moment before asking for another code."}`, `Retry-After: <seconds>` (at most one code a minute) |
| `429` | `{"message": "Too many attempts. Try again later."}` with a longer `Retry-After` (at most 5 codes an hour per email, the sign-up ones included) |

### `GET /users/me` — the signed-in user

Header `Authorization: Bearer <access token>`. `200 OK`: the user.

```json
{ "id": "77a9bd19-2ba7-4ea4-ba40-0044f93f2105", "email": "ada@example.com",
  "full_name": "Ada Lovelace", "email_verified": true,
  "created_at": "2026-12-11T06:34:01.460143Z", "updated_at": "2026-12-11T06:34:01.460157Z" }
```

`email_verified` is always `true`: an account exists only once its email is confirmed.

| Status | Body |
|---|---|
| `401` (no token) | `{"message": "Not authenticated"}`, `WWW-Authenticate: Bearer` |
| `401` (bad, expired or revoked token) | `{"message": "Invalid or expired token"}` |

These two `401`s are what every protected endpoint returns. The client handles them once,
for all endpoints (section 6).

### `PATCH /users/me` — update the profile

Request (JSON): `{ "full_name": "New Name" }`. Only `full_name` can change; email changes
and password changes are not available yet.

| Status | Body |
|---|---|
| `200` | the updated user |
| `422` | `{"field": "full_name", "message": "Value error, full_name cannot be null"}` for `null`; `{"field": "email", "message": "Extra inputs are not permitted"}` for unknown fields |

### Not available (yet)

Password reset, password change, changing the email address, account deletion, and
"sign out everywhere". Don't build UI for them.

---

## 4. How the session works

```text
 sign in ──► access token (memory, 15 min) + refresh token (localStorage, 7 days, single use)
                │
 every request ─┤  Authorization: Bearer <access token>
                │
 token close to expiry, or a 401 ──► ONE refresh (one per browser, across tabs)
                │                      ├─ 200: new access + new refresh token → retry the request once
                │                      └─ 401: session over → clear everything → /login
                │
 reload ────────┴─► no access token in memory → refresh with the stored token → GET /users/me
```

There are three rules. Everything in sections 6, 7 and 13 exists to keep them:

1. **Only one refresh at a time per browser.** Two tabs, two components, or React
   StrictMode's double effects must never send the same refresh token twice. That counts
   as token theft, and the user is signed out everywhere.
2. **Store the new refresh token before releasing the lock**, and always read the token from
   storage *inside* the lock. Another tab may have just replaced it.
3. **A `401` from `/auth/refresh` ends the session.** A network error does not: the user
   is offline, so keep the session and try again later.

---

## 5. File layout in the web-UI

New files (suggested names; keep them if you have no reason to change):

```text
src/
├── vite-env.d.ts                    # typed VITE_API_URL (section 2)
├── lib/api/
│   ├── config.ts                    # API_BASE_URL
│   ├── errors.ts                    # ApiError
│   ├── client.ts                    # request(): auth header, refresh-and-retry, error parsing
│   └── types.ts                     # wire types (snake_case, as the API sends them)
├── features/auth/
│   ├── session.ts                   # tokens, single-flight refresh, sign-out, hooks
│   ├── auth-store.ts                # Zustand: status + current user
│   ├── auth-api.ts                  # login / register / confirm / resend / me / updateMe
│   ├── tab-sync.ts                  # BroadcastChannel between tabs
│   ├── guards.tsx                   # RequireAuth, RedirectIfAuthenticated
│   ├── pending-signup.ts            # the sign-up ticket in sessionStorage (section 10)
│   └── user.ts                      # CurrentUser mapping + initials()
└── pages/
    ├── login-page.tsx
    ├── register-page.tsx
    └── verify-email-page.tsx        # the code screen
```

Changed files:

| File | Change |
|---|---|
| `src/main.tsx` | Start `bootstrapSession()` before rendering (section 8). |
| `src/router.tsx` | Add `/login`, `/register` and `/verify-email` (all public); wrap the app in `RequireAuth` (section 9). |
| `src/components/app/app-sidebar.tsx` | Remove `MOCK_USER` and "Reset demo data"; enable "Sign out"; replace "Free plan" with the email (section 11). |
| `src/pages/settings-page.tsx` | Real profile with an editable name; remove "Reset demo data"; new "Data" text. |
| `src/pages/dashboard-page.tsx` | Greeting from the real first name. |
| `src/features/workspace/share-popover.tsx` | Real user in the "(you) Owner" row. |

---

## 6. The API client

A thin wrapper around `fetch`. It:
- attaches the access token;
- refreshes once and retries on `401`;
- turns every failure into one error type;
- cancels requests left over from a previous session.

No new dependency is needed.

```ts
// src/lib/api/config.ts
export const API_BASE_URL = (
  import.meta.env.VITE_API_URL ?? "http://localhost:8000/api/v1"
).replace(/\/+$/, "")
```

```ts
// src/lib/api/errors.ts
export interface FieldError {
  field: string
  message: string
}

/** Every failed API call becomes an ApiError (except deliberate cancellation). */
export class ApiError extends Error {
  /** HTTP status; 0 = no response (offline, DNS, CORS, timeout). */
  readonly status: number
  /** 422 errors by field path, e.g. "email", "positions.3.topic_id". */
  readonly fieldErrors: Record<string, string>
  /** Extra details some errors carry, e.g. {existing_tag_id} on a 409. */
  readonly data: unknown
  /** X-Request-ID of the failed response: show it in error reports. */
  readonly requestId: string | null
  /** Seconds from the Retry-After header (429). */
  readonly retryAfterSeconds: number | null

  constructor(init: {
    status: number
    message: string
    fieldErrors?: Record<string, string>
    data?: unknown
    requestId?: string | null
    retryAfterSeconds?: number | null
  }) {
    super(init.message)
    this.name = "ApiError"
    this.status = init.status
    this.fieldErrors = init.fieldErrors ?? {}
    this.data = init.data ?? null
    this.requestId = init.requestId ?? null
    this.retryAfterSeconds = init.retryAfterSeconds ?? null
  }

  get isNetworkError() {
    return this.status === 0
  }
}

/** True for requests cancelled on purpose (component unmounted, user signed out). */
export function isAbort(error: unknown) {
  return error instanceof DOMException && error.name === "AbortError"
}
```

```ts
// src/lib/api/types.ts — exactly what the API sends
export interface TokenResponse {
  access_token: string
  token_type: "bearer"
  expires_in: number
  refresh_token: string
  refresh_token_expires_in: number
}

export interface UserRead {
  id: string
  email: string
  full_name: string
  email_verified: boolean // always true
  created_at: string
  updated_at: string
}

export interface SignupStarted {
  signup_ticket: string
  email: string
  resend_in: number // seconds
}

export interface ErrorBody {
  message?: string
  data?: unknown
  errors?: { field: string; message: string }[]
}
```

```ts
// src/lib/api/client.ts
import { API_BASE_URL } from "./config"
import { ApiError, type FieldError } from "./errors"
import type { ErrorBody } from "./types"
import { getAccessToken, refreshAccessToken, sessionSignal } from "@/features/auth/session"

type QueryValue = string | number | boolean | null | undefined
export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
  /** JSON body. */
  json?: unknown
  /** application/x-www-form-urlencoded body (login only). */
  form?: URLSearchParams
  /** multipart body (uploads, Part 2). Never set Content-Type yourself. */
  formData?: FormData
  /** Query string; arrays repeat the key (?tag_id=a&tag_id=b). */
  query?: Record<string, QueryValue | QueryValue[]>
  /** Send the access token (default true). False for login/register (and its confirm/resend)/refresh/logout. */
  auth?: boolean
  /** Caller's cancellation (e.g. unmount). */
  signal?: AbortSignal
  /** Default 30 s; 0 disables (large uploads). */
  timeoutMs?: number
  /** "json" (default) or "blob" (file downloads, Part 2). */
  responseType?: "json" | "blob"
}

const DEFAULT_TIMEOUT_MS = 30_000

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const auth = options.auth ?? true
  let token = auth ? await getAccessToken() : null
  let response = await send(path, options, token)

  // The token was rejected (expired early, or the session was revoked): refresh once and retry once.
  // Safe for POST/PATCH too: a 401 is returned before the endpoint does anything.
  if (auth && response.status === 401) {
    token = await refreshAccessToken() // throws (and signs out) if the session is over
    response = await send(path, options, token)
  }
  return parse<T>(response, options.responseType ?? "json")
}

async function send(path: string, options: RequestOptions, token: string | null): Promise<Response> {
  const url = new URL(API_BASE_URL + path)
  for (const [key, value] of Object.entries(options.query ?? {})) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item !== null && item !== undefined) url.searchParams.append(key, String(item))
    }
  }

  const headers = new Headers({ Accept: "application/json" })
  let body: BodyInit | undefined
  if (options.json !== undefined) {
    headers.set("Content-Type", "application/json")
    body = JSON.stringify(options.json)
  } else if (options.form) {
    body = options.form // fetch sets application/x-www-form-urlencoded
  } else if (options.formData) {
    body = options.formData // fetch sets multipart/form-data with the boundary
  }
  if (token) headers.set("Authorization", `Bearer ${token}`)

  const signals: AbortSignal[] = []
  if (options.signal) signals.push(options.signal)
  // Authenticated requests die with the session: a response for the previous user is never applied.
  if (options.auth ?? true) signals.push(sessionSignal())
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS
  if (timeoutMs > 0) signals.push(AbortSignal.timeout(timeoutMs))

  try {
    return await fetch(url, {
      method: options.method ?? (body ? "POST" : "GET"),
      headers,
      body,
      signal: signals.length ? AbortSignal.any(signals) : undefined,
      // No cookies are involved: leave `credentials` at its default ("same-origin").
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error // cancelled: callers ignore
    const timedOut = error instanceof DOMException && error.name === "TimeoutError"
    throw new ApiError({
      status: 0,
      message: timedOut ? "The server took too long to answer." : "Can't reach the server. Check your connection.",
    })
  }
}

async function parse<T>(response: Response, type: "json" | "blob"): Promise<T> {
  const requestId = response.headers.get("X-Request-ID")
  if (response.ok) {
    if (response.status === 204) return undefined as T
    return (type === "blob" ? await response.blob() : await response.json()) as T
  }
  let body: ErrorBody = {}
  try {
    body = (await response.json()) as ErrorBody
  } catch {
    // Not JSON (e.g. an nginx error page during a deploy): fall back to a generic message.
  }
  const retryAfter = Number(response.headers.get("Retry-After"))
  throw new ApiError({
    status: response.status,
    message: body.message ?? genericMessage(response.status),
    fieldErrors: Object.fromEntries((body.errors ?? []).map((e: FieldError) => [e.field, e.message])),
    data: body.data,
    requestId,
    retryAfterSeconds: Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
  })
}

function genericMessage(status: number) {
  if (status === 413) return "That file is too large."
  if (status >= 500) return "Something went wrong on our side."
  return "The request failed."
}
```

Notes:
- `AbortSignal.any` and `AbortSignal.timeout` need Chrome 116+, Firefox 124+ or Safari 17.4+.
- The client never retries on its own, except the single retry after a refresh. Retrying
  writes is Part 2's job (the change queue).
- Paths are relative to the base URL and start with `/`: `request("/users/me")`.

---

## 7. The session module (tokens, refresh, sign-out)

This is the most delicate part. It enforces the three rules in section 4. The cross-tab
lock uses the **Web Locks API** (`navigator.locks`), which every current browser supports.

```ts
// src/features/auth/session.ts
import { request } from "@/lib/api/client"
import { ApiError } from "@/lib/api/errors"
import type { TokenResponse } from "@/lib/api/types"

const REFRESH_TOKEN_KEY = "lattice:refresh-token"
const LOCK_NAME = "lattice:auth" // shared by refresh and sign-out, in every tab
const EARLY_REFRESH_MS = 30_000 // refresh 30 s before the access token expires

let accessToken: string | null = null
let accessTokenExpiresAt = 0
let refreshing: Promise<string> | null = null
let controller = new AbortController()

export type SignOutReason = "user" | "expired" | "other-tab"

// ---- Hooks for other features (Part 2 registers here) -----------------------------

const beforeSignOutHooks = new Set<() => Promise<void>>()
const signOutHooks = new Set<(reason: SignOutReason) => void>()
const signedOutListeners = new Set<(reason: SignOutReason) => void>()

/** Runs before an explicit sign-out (e.g. send queued changes). Return a promise. */
export function beforeSignOut(fn: () => Promise<void>) {
  beforeSignOutHooks.add(fn)
  return () => beforeSignOutHooks.delete(fn)
}
/** Runs after the session is cleared: reset stores, caches, history. */
export function onSignOut(fn: (reason: SignOutReason) => void) {
  signOutHooks.add(fn)
  return () => signOutHooks.delete(fn)
}
/** Used by the auth store to switch to "anonymous". */
export function onSignedOut(fn: (reason: SignOutReason) => void) {
  signedOutListeners.add(fn)
  return () => signedOutListeners.delete(fn)
}

// ---- Tokens ---------------------------------------------------------------------------

export function hasStoredSession() {
  return localStorage.getItem(REFRESH_TOKEN_KEY) !== null
}

/** Aborted when the session ends: every authenticated request listens to it. */
export function sessionSignal() {
  return controller.signal
}

/** Saves tokens from login or refresh. The refresh token must be saved before the lock is released. */
export function storeTokens(tokens: TokenResponse) {
  accessToken = tokens.access_token
  accessTokenExpiresAt = Date.now() + tokens.expires_in * 1000
  localStorage.setItem(REFRESH_TOKEN_KEY, tokens.refresh_token)
}

/** A valid access token, refreshing first if it is missing or about to expire. */
export async function getAccessToken(): Promise<string> {
  if (accessToken && Date.now() < accessTokenExpiresAt - EARLY_REFRESH_MS) return accessToken
  return refreshAccessToken()
}

/**
 * Exchanges the stored refresh token for new tokens. Single-flight inside this tab
 * (`refreshing`) and across tabs (the Web Lock), so a refresh token is never sent twice.
 */
export function refreshAccessToken(): Promise<string> {
  refreshing ??= navigator.locks
    .request(LOCK_NAME, async () => {
      // Read inside the lock: another tab may have rotated the token while we waited.
      const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
      if (!refreshToken) throw new ApiError({ status: 401, message: "Signed out" })
      const tokens = await request<TokenResponse>("/auth/refresh", {
        method: "POST",
        json: { refresh_token: refreshToken },
        auth: false,
      })
      storeTokens(tokens) // before the lock is released (rule 2)
      return tokens.access_token
    })
    .catch(async (error: unknown) => {
      // 401 = the session is over (expired, revoked, or reuse detected). Offline (status 0) is not.
      if (error instanceof ApiError && error.status === 401) await endSession("expired")
      throw error
    })
    .finally(() => {
      refreshing = null
    })
  return refreshing
}

// ---- Sign-out -------------------------------------------------------------------------

/**
 * Explicit sign-out from the menu. Sends pending changes first (Part 2's hook),
 * then revokes the session on the server and clears this browser.
 */
export async function signOut() {
  for (const hook of beforeSignOutHooks) {
    await hook() // may throw: the caller asks "Sign out anyway?" (section 11)
  }
  await endSession("user")
}

/** Clears the session locally (and on the server for an explicit sign-out). */
export async function endSession(reason: SignOutReason) {
  await navigator.locks.request(LOCK_NAME, async () => {
    const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
    localStorage.removeItem(REFRESH_TOKEN_KEY)
    if (reason === "user" && refreshToken) {
      // Best effort: even if this fails (offline), the token is gone from this browser.
      await request("/auth/logout", {
        method: "POST",
        json: { refresh_token: refreshToken },
        auth: false,
        timeoutMs: 5_000,
      }).catch(() => undefined)
    }
  })
  accessToken = null
  accessTokenExpiresAt = 0
  controller.abort() // cancel the previous session's requests
  controller = new AbortController()
  for (const hook of signOutHooks) hook(reason)
  for (const listener of signedOutListeners) listener(reason)
}

/** Call after a successful sign-in, so later requests get a fresh signal. */
export function startNewSession(tokens: TokenResponse) {
  controller = new AbortController()
  storeTokens(tokens)
}
```

Why each piece exists:

| Piece | Prevents |
|---|---|
| `refreshing` promise | Two components in one tab getting a `401` together and refreshing twice. |
| `navigator.locks.request` | Two tabs refreshing at once with the same token, which counts as reuse and signs the user out everywhere. |
| Reading the token **inside** the lock | A tab using a token that another tab already rotated while it waited. |
| `storeTokens` inside the lock | A second tab reading the old, used token after the first tab's refresh. |
| `endSession` taking the same lock | A refresh finishing *after* sign-out and saving a token again. |
| `controller.abort()` | A slow response for user A being applied after user B signs in. |
| Status 0 doesn't end the session | Signing users out just because their Wi-Fi dropped. |

> **React StrictMode warning.** In development React runs effects twice. If any code calls
> `/auth/refresh` directly from a `useEffect`, every page load sends the same refresh token
> twice. The server sees reuse and revokes the session, so you get signed out on every
> reload, in development only. Always go through `refreshAccessToken()`, and start the
> session from `main.tsx`, never from an effect (section 8).

---

## 8. The auth store and app start-up

```ts
// src/features/auth/user.ts
import type { UserRead } from "@/lib/api/types"

export interface CurrentUser {
  id: string
  email: string
  fullName: string
  initials: string
  createdAt: number
}

export function toCurrentUser(user: UserRead): CurrentUser {
  return {
    id: user.id,
    email: user.email,
    fullName: user.full_name,
    initials: initials(user.full_name),
    createdAt: Date.parse(user.created_at),
  }
}

/** "Ada Lovelace" → "AL"; "Ada" → "AD". Emoji-safe (Array.from splits by code point). */
export function initials(name: string) {
  const words = name.trim().split(/\s+/).filter(Boolean)
  if (words.length === 0) return "?"
  const letters =
    words.length > 1
      ? [Array.from(words[0])[0], Array.from(words[words.length - 1])[0]]
      : Array.from(words[0]).slice(0, 2)
  return letters.join("").toUpperCase()
}
```

```ts
// src/features/auth/auth-api.ts
import { request } from "@/lib/api/client"
import type { SignupStarted, TokenResponse, UserRead } from "@/lib/api/types"

export const authApi = {
  register: (input: { email: string; password: string; fullName: string }) =>
    request<SignupStarted>("/auth/register", {
      method: "POST",
      json: { email: input.email.trim(), password: input.password, full_name: input.fullName.trim() },
      auth: false,
    }),
  login: (email: string, password: string) =>
    request<TokenResponse>("/auth/login", {
      method: "POST",
      form: new URLSearchParams({ username: email.trim(), password }),
      auth: false,
    }),
  me: () => request<UserRead>("/users/me"),
  confirmSignup: (ticket: string, code: string) =>
    request<TokenResponse>("/auth/register/confirm", {
      method: "POST",
      json: { signup_ticket: ticket, code },
      auth: false,
    }),
  resendSignupCode: (ticket: string) =>
    request<void>("/auth/register/resend", { method: "POST", json: { signup_ticket: ticket }, auth: false }),
  updateMe: (patch: { fullName: string }) =>
    request<UserRead>("/users/me", { method: "PATCH", json: { full_name: patch.fullName.trim() } }),
}
```

```ts
// src/features/auth/auth-store.ts
import { create } from "zustand"

import { ApiError } from "@/lib/api/errors"
import { authApi } from "./auth-api"
import { hasStoredSession, onSignedOut, refreshAccessToken, startNewSession, type SignOutReason } from "./session"
import { broadcastSignedIn } from "./tab-sync"
import { toCurrentUser, type CurrentUser } from "./user"

/** loading: checking the stored session · unreachable: server down at start-up */
export type AuthStatus = "loading" | "authenticated" | "anonymous" | "unreachable"

interface AuthState {
  status: AuthStatus
  user: CurrentUser | null
  /** Why the user was signed out, for the login page ("Your session expired"). */
  signedOutReason: SignOutReason | null
  setUser: (user: CurrentUser) => void
}

export const useAuthStore = create<AuthState>()((set) => ({
  status: "loading",
  user: null,
  signedOutReason: null,
  setUser: (user) => set({ status: "authenticated", user, signedOutReason: null }),
}))

onSignedOut((reason) => useAuthStore.setState({ status: "anonymous", user: null, signedOutReason: reason }))

let bootstrapping: Promise<void> | null = null

/** Restores the session on page load. Idempotent, so StrictMode-safe. */
export function bootstrapSession(): Promise<void> {
  bootstrapping ??= (async () => {
    if (!hasStoredSession()) {
      useAuthStore.setState({ status: "anonymous" })
      return
    }
    try {
      await refreshAccessToken()
      useAuthStore.getState().setUser(toCurrentUser(await authApi.me()))
    } catch (error) {
      if (error instanceof ApiError && error.isNetworkError) {
        useAuthStore.setState({ status: "unreachable" }) // keep the stored session; offer "Retry"
      } else {
        useAuthStore.setState({ status: "anonymous" }) // refresh already ended the session on 401
      }
    }
  })()
  return bootstrapping
}

export function retryBootstrap() {
  bootstrapping = null
  useAuthStore.setState({ status: "loading" })
  return bootstrapSession()
}

/** After login, or after the sign-up code is confirmed. */
export async function completeSignIn(tokens: Parameters<typeof startNewSession>[0]) {
  startNewSession(tokens)
  const user = toCurrentUser(await authApi.me())
  useAuthStore.getState().setUser(user)
  broadcastSignedIn(user.id)
}
```

```tsx
// src/main.tsx — start the session check before the first render
import { bootstrapSession } from "@/features/auth/auth-store"
// …existing imports…

void bootstrapSession() // module level: runs once, even under StrictMode

createRoot(document.getElementById("root")!).render(/* unchanged */)
```

---

## 9. Routes and guards

```tsx
// src/features/auth/guards.tsx
import { Navigate, Outlet, useLocation, useSearchParams } from "react-router"

import { retryBootstrap, useAuthStore } from "./auth-store"

/** Only allows in-app paths after login ("/w/123"), never "//evil.com" or "https://…". */
export function safeNext(raw: string | null) {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) return "/"
  return raw
}

export function RequireAuth() {
  const status = useAuthStore((s) => s.status)
  const reason = useAuthStore((s) => s.signedOutReason)
  const location = useLocation()

  if (status === "loading") return <FullPageSpinner />
  if (status === "unreachable") return <ServerUnreachable onRetry={retryBootstrap} />
  if (status === "anonymous") {
    // After an explicit sign-out, don't send the user back to where they were.
    const next = reason === "user" ? "" : `?next=${encodeURIComponent(location.pathname + location.search)}`
    return <Navigate to={`/login${next}`} replace />
  }
  return <Outlet />
}

export function RedirectIfAuthenticated() {
  const status = useAuthStore((s) => s.status)
  const [params] = useSearchParams()
  if (status === "loading") return <FullPageSpinner />
  if (status === "authenticated") return <Navigate to={safeNext(params.get("next"))} replace />
  return <Outlet /> // anonymous or unreachable: the form shows its own errors
}
```

Every signed-in account is confirmed (the account is only created when the sign-up code is
entered), so no guard checks for confirmation. The code screen `/verify-email`
is a public page like `/login` and `/register`: it works from the sign-up ticket kept in
`sessionStorage`, and `RedirectIfAuthenticated` sends the person to `?next` or `/` as soon
as confirming signs them in.

`FullPageSpinner` and `ServerUnreachable` are small components you add (a centred spinner;
a "Can't reach the server" message with a Retry button). Build them from the existing
`components/ui`.

```tsx
// src/router.tsx
export const router = createBrowserRouter([
  {
    element: <RedirectIfAuthenticated />,
    children: [
      { path: "login", element: <LoginPage /> },
      { path: "register", element: <RegisterPage /> },
      { path: "verify-email", element: <VerifyEmailPage /> }, // the code screen (section 10)
    ],
  },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          /* …the existing routes, unchanged: dashboard, workspaces, starred, archived,
             templates, settings, w/:workspaceId, * … */
        ],
      },
    ],
  },
])
```

The auth pages render **outside** `AppShell`: no sidebar, command palette or global
shortcuts. They need their own `<Toaster />` if they show toasts, or move `Toaster` up into
`App.tsx`.

---

## 10. Sign-in and sign-up pages

Use the existing `Input`, `Label` and `Button` components, plus the app's theme and the
`ThemeToggle`. Validate in the browser first, with your own wording; the server's messages
are a fallback, because some are technical (for example
"value is not a valid email address: An email address must have an @-sign.").

### Client-side rules (same as the server)

| Field | Rule | Message |
|---|---|---|
| Email | Looks like an email (`/^[^\s@]+@[^\s@]+\.[^\s@]+$/`) | "Enter a valid email address." |
| Password (sign-up) | 8–128 characters | "Use at least 8 characters." |
| Confirm password (sign-up) | Equal to the password (client-only) | "Passwords don't match." |
| Full name | 1–100 characters after trimming | "Enter your name." |

### Sign-in (`/login`)

```ts
async function onSubmit(email: string, password: string) {
  setSubmitting(true)
  try {
    const tokens = await authApi.login(email, password)
    await completeSignIn(tokens) // RedirectIfAuthenticated then navigates to ?next or "/"
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    switch (error.status) {
      case 401: setFormError("Incorrect email or password."); break
      case 403:
        if (error.code === "signup_pending") {
          // A sign-up with this password is waiting for its code: continue on the code screen.
          savePendingSignupFrom(error.data as SignupStarted)
          navigate(`/verify-email${next ? `?next=${encodeURIComponent(next)}` : ""}`, { state: { fromSignIn: true } })
        } else setFormError("This account is disabled.")
        break
      case 429: startCooldown(error.retryAfterSeconds ?? 60); break // section 14
      case 422: setFieldErrors({ email: error.fieldErrors.username, password: error.fieldErrors.password }); break
      case 0: setFormError(error.message); break
      default: setFormError(`Something went wrong. Reference: ${error.requestId ?? "n/a"}`)
    }
  } finally {
    setSubmitting(false)
  }
}
```

- Show `"Your session expired. Please sign in again."` when
  `signedOutReason === "expired"`, and nothing extra after a normal sign-out.
- Prefill the email from `?email=` (used by sign-up, below).
- Add a "Create an account" link to `/register`, keeping `?next=`.
- `403` with `data.code === "signup_pending"`: the code screen shows "Finish signing up:
  enter the code we sent to {email}." (`savePendingSignupFrom` is in `pending-signup.ts`,
  below.)
- Never say which part was wrong (email or password); the API deliberately doesn't.

### Sign-up (`/register`)

The ticket lives in `sessionStorage` (this tab only, gone when the tab closes):

```ts
// src/features/auth/pending-signup.ts
const KEY = "lattice:signup"

export interface PendingSignup {
  ticket: string
  email: string
  resendAt: number // when another code may be asked for (ms since the epoch)
}

export function savePendingSignup(signup: PendingSignup) {
  sessionStorage.setItem(KEY, JSON.stringify(signup))
}
/** Saves the 202 of POST /auth/register, or the `data` of a login 403 signup_pending. */
export function savePendingSignupFrom(answer: { signup_ticket: string; email: string; resend_in: number }) {
  savePendingSignup({ ticket: answer.signup_ticket, email: answer.email, resendAt: Date.now() + answer.resend_in * 1000 })
}
/** null when nothing (valid) is saved in this tab. */
export function pendingSignup(): PendingSignup | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as PendingSignup | null
    return value && typeof value.ticket === "string" ? value : null
  } catch {
    return null
  }
}
export function forgetPendingSignup() {
  sessionStorage.removeItem(KEY)
}
/** Seconds until another code may be asked for (0 = now). */
export function resendWait() {
  return Math.max(0, Math.ceil(((pendingSignup()?.resendAt ?? 0) - Date.now()) / 1000))
}
```

```ts
async function onSubmit({ email, password, fullName }: Fields) {
  setSubmitting(true)
  try {
    const started = await authApi.register({ email, password, fullName })
    savePendingSignupFrom(started)
    navigate(`/verify-email${location.search}`) // keeps ?next= (an invite link, for example)
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    if (error.status === 409) setFieldErrors({ email: "An account with this email already exists." }) // + "Sign in instead" link
    else if (error.status === 422) setFieldErrors({ email: error.fieldErrors.email, password: error.fieldErrors.password, fullName: error.fieldErrors.full_name })
    else if (error.status === 429) startCooldown(error.retryAfterSeconds ?? 3600)
    else setFormError(error.isNetworkError ? error.message : `Something went wrong. Reference: ${error.requestId ?? "n/a"}`)
  } finally {
    setSubmitting(false)
  }
}
```

No sign-in is attempted: the account doesn't exist until the code is entered. Once it is,
go to `?next` or the dashboard (`/`), which shows the "Getting started" workspace. The
existing onboarding checklist (`onboardingDismissed` in `lattice:ui`) still applies.

### Confirm your email (`/verify-email`)

A public page (inside `RedirectIfAuthenticated`). With no ticket in this tab
(`pendingSignup()` is `null`), go to `/register`. Otherwise: "We sent a 6-digit code to
ada@example.com." (after a `signup_pending` sign-in: "Finish signing up: enter the code we
sent to ada@example.com."). A single input (`inputMode="numeric"`,
`autoComplete="one-time-code"`, 6 digits), a Confirm button, "Send a new code" (counting
down to `resendAt`), and "Use a different email" (forget the ticket, back to `/register`).

```ts
async function onSubmit(code: string) {
  const pending = pendingSignup()
  if (!pending) return navigate("/register", { replace: true })
  try {
    const tokens = await authApi.confirmSignup(pending.ticket, code)
    forgetPendingSignup()
    await completeSignIn(tokens) // RedirectIfAuthenticated then navigates to ?next or "/"
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    const reason = (error.data as { code?: string } | undefined)?.code
    if (error.status === 422) setFieldError(error.fieldErrors.code ?? "That code isn't right.")
    else if (reason === "signup_expired") setExpired(true) // "This sign-up has expired. Please sign up again." + button to /register (email kept)
    else if (error.status === 400) setFormError("That code can't be used any more. Send a new one.") // code_expired / code_spent
    else if (error.status === 409) setFormError("An account with this email already exists.") // + "Sign in instead"
    else setFormError(`Something went wrong. Reference: ${error.requestId ?? "n/a"}`)
  }
}

async function onResend() {
  const pending = pendingSignup()
  if (!pending) return navigate("/register", { replace: true })
  try {
    await authApi.resendSignupCode(pending.ticket)
    toast("We sent a new code.")
    savePendingSignup({ ...pending, resendAt: Date.now() + 60_000 })
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    if (error.status === 429) startCooldown(error.retryAfterSeconds ?? 60)
    else if (error.code === "signup_expired") setExpired(true)
    else throw error
  }
}
```

The ticket only works in the tab that signed up. If that tab was closed, signing in with
the same email and password answers `403 signup_pending` with a new ticket, and the login
page continues here (above).

---

## 11. Replacing the mock user, profile, sign-out

`MOCK_USER` (exported from `app-sidebar.tsx`) is used in four places. Replace each with the
signed-in user:

```ts
const user = useAuthStore((s) => s.user)! // non-null inside RequireAuth
```

| File | Today | Change to |
|---|---|---|
| `app-sidebar.tsx` (`UserMenu`) | `MOCK_USER.initials`, `.name`, "Free plan", `.email` | `user.initials`, `user.fullName`, **`user.email` instead of "Free plan"** (there are no plans), `user.email` |
| `settings-page.tsx` (Profile) | static name and email | the editable name (below), email read-only, "Member since …" from `user.createdAt` |
| `dashboard-page.tsx` | `MOCK_USER.name.split(" ")[0]` | `user.fullName.split(" ")[0]` |
| `share-popover.tsx` | "(you) Owner" row | the real user. Sharing itself has no backend yet. |

Then delete `MOCK_USER`.

**Remove "Reset demo data"** from the user menu and the settings page, and delete
`resetDemoData` and `createSeedData` from the store (sample data now comes from the server).
Change the settings "Local storage" row to something like *"Your workspaces are saved to
your account. This browser only keeps your preferences and changes that haven't been sent
yet."*

**Edit the name** with the existing `InlineEditable` component:

```ts
async function saveName(next: string) {
  const fullName = next.trim()
  if (!fullName || fullName === user.fullName) return
  try {
    const updated = await authApi.updateMe({ fullName })
    useAuthStore.getState().setUser(toCurrentUser(updated))
    toast.success("Name updated")
  } catch (error) {
    toast.error(error instanceof ApiError ? error.fieldErrors.full_name ?? error.message : "Couldn't update your name")
  }
}
```

**Sign out**: the "Sign out" item in `UserMenu` is currently `disabled`. Enable it:

```ts
async function handleSignOut() {
  try {
    await signOut()
  } catch {
    // A beforeSignOut hook failed: some changes couldn't be sent (Part 2).
    requestConfirm({
      title: "Sign out with unsaved changes?",
      description: "Some recent changes couldn't be saved. They will be lost if you sign out now.",
      confirmLabel: "Sign out anyway",
      destructive: true,
      onConfirm: () => void endSession("user"),
    })
  }
}
```

`RequireAuth` then redirects to `/login`. No `navigate()` call is needed.

---

## 12. Browser storage policy

| Key | Holds | Cleared |
|---|---|---|
| `lattice:refresh-token` | the refresh token | on every sign-out, and when the session expires |
| `lattice:sync-queue:<userId>` | changes not yet sent (Part 2) | after an explicit sign-out (once sent). **Kept** when the session expires, so the same user's changes are sent after signing in again; discarded if a different user signs in. |
| `lattice:ui` | theme, sidebar, tips and similar preferences | kept: preferences belong to the browser, not the account. Remove its per-workspace `viewports` and `viewModes` (viewports move to the server in Part 2; view modes refer to another user's workspace IDs) |
| `lattice:knowledge` | **legacy**: the prototype's content | delete once at start-up (`localStorage.removeItem("lattice:knowledge")`); Part 2 removes the store's `persist` |
| `lattice:signup` (**`sessionStorage`**) | the pending sign-up: `{ticket, email, resendAt}` | when the code is confirmed, on "Use a different email", and when the tab closes |

Access tokens and workspace content are never written to storage.

`onSignOut` hooks that must be registered (here and in Part 2):

```ts
onSignOut(() => {
  useKnowledgeStore.setState(emptyData()) // in-memory content
  clearHistory()                          // undo/redo must not cross accounts
  useCanvasStore.getState().clearSelection()
  useUIStore.setState({ viewports: {}, viewModes: {} })
})
```

---

## 13. Multiple tabs

Tabs share `localStorage` and the Web Lock, but not memory. They talk over a
`BroadcastChannel`:

```ts
// src/features/auth/tab-sync.ts
import { endSession, onSignOut } from "./session"
import { retryBootstrap, useAuthStore } from "./auth-store"

type Message = { type: "signed-out" } | { type: "signed-in"; userId: string }
const channel = new BroadcastChannel("lattice:auth")

export function broadcastSignedIn(userId: string) {
  channel.postMessage({ type: "signed-in", userId } satisfies Message)
}

// Tell the other tabs when this one signs out (but don't echo messages from them).
onSignOut((reason) => {
  if (reason !== "other-tab") channel.postMessage({ type: "signed-out" } satisfies Message)
})

channel.onmessage = ({ data }: MessageEvent<Message>) => {
  const { status, user } = useAuthStore.getState()
  if (data.type === "signed-out" && status === "authenticated") {
    void endSession("other-tab") // local cleanup only; the session is already revoked
  }
  if (data.type === "signed-in") {
    if (status !== "authenticated") void retryBootstrap() // pick up the new session
    else if (user?.id !== data.userId) location.reload() // another account took over this browser
  }
}
```

Import `tab-sync.ts` once from `main.tsx`.

| Scenario | Result |
|---|---|
| Tabs A and B both need a refresh | One refreshes; the other waits for the lock, reads the **new** token and refreshes with that. No reuse. |
| Sign out in A | A revokes the session and broadcasts; B clears itself and shows `/login`. |
| Sign in on A's login page while B shows `/login` too | B picks up the session and opens the app. |
| A token is reused anyway (old build, bug) | The server revokes the session; the next refresh in any tab gets `401`, and every tab ends up at `/login` with "session expired". |

---

## 14. Error handling reference

| Status | Where | Show |
|---|---|---|
| `0` | anywhere | "Can't reach the server…". During start-up, the "unreachable" screen with Retry. Never sign out for this. |
| `401` | protected calls | Handled by the client (refresh, then retry once). If the session is over: `/login` with "Your session expired". |
| `401` | login | "Incorrect email or password." |
| `403` | login | "This account is disabled." |
| `403` `signup_pending` | login | Save `data.signup_ticket`, open `/verify-email`: "Finish signing up: enter the code we sent to {email}." |
| `400` `signup_expired` | register/confirm, register/resend | "This sign-up has expired. Please sign up again." + a button to `/register` (email kept) |
| `400` `code_expired` / `code_spent` | register/confirm | "That code can't be used any more. Send a new one." |
| `422` (field `code`) | register/confirm | "That code isn't right." |
| `409` | register, register/confirm | the email field: "An account with this email already exists." + "Sign in instead" |
| `422` | forms | `error.fieldErrors[field]` beside each field. Login sends the email as `username`. |
| `429` | login, register, resend code | Disable the button and count down from `retryAfterSeconds`: "Too many attempts. Try again in 14 min." |
| `5xx` | anywhere | `toast.error("Something went wrong", { description: \`Reference: ${requestId}\` })` |

`email_unverified` no longer exists: every account is confirmed when it is created.

Countdown wording helper:

```ts
export function formatWait(seconds: number) {
  if (seconds < 60) return `${seconds} s`
  const minutes = Math.ceil(seconds / 60)
  return minutes < 60 ? `${minutes} min` : `${Math.ceil(minutes / 60)} h`
}
```

---

## 15. Security notes

- **The refresh token in `localStorage` can be read by any script running on the page.**
  An XSS bug would expose it, so:
  - never render user content as raw HTML (`dangerouslySetInnerHTML`); TipTap renders its
    JSON safely;
  - serve the built app with a strict Content-Security-Policy (no inline scripts, `connect-src`
    limited to the API origin);
  - keep dependencies updated.

  Rotation and reuse detection limit the damage from a stolen token. A stolen *access* token
  works for at most 15 minutes, or until sign-out.
- **Never log or display tokens.** That includes `console.log` of request options and error
  reporters that capture headers.
- **`?next=` is validated** (`safeNext`), so a crafted link can't send users to another site
  after they sign in.
- **No `credentials: "include"`.** The API doesn't use cookies, and its CORS configuration
  doesn't allow credentials.
- **Don't trim or otherwise change passwords.** The server compares them exactly.

---

## 16. What Part 2 relies on

| From here | Used by Part 2 for |
|---|---|
| `request()`, `ApiError`, `isAbort()` | every data call; `fieldErrors` keys such as `positions.3.topic_id` and `tag_ids.1`; `data` on `409`s (for example `existing_tag_id`, `existing_relationship_id`) |
| `responseType: "blob"`, `formData`, `timeoutMs: 0` | attachment downloads and uploads |
| `beforeSignOut(hook)` | sending the change queue before an explicit sign-out (throw if it can't) |
| `onSignOut(hook)` | clearing the knowledge store, history, selection and caches |
| `sessionSignal()` (inside `request`) | dropping the previous user's responses |
| `useAuthStore.getState().user.id` | tagging the change queue (`lattice:sync-queue:<userId>`) |

---

## 17. Implementation order and test checklist

### Order

1. `vite-env.d.ts`, `.env.local`, `lib/api/*` (config, errors, types, client).
2. `features/auth/session.ts`, then `user.ts`, `auth-api.ts`, `auth-store.ts`; start
   `bootstrapSession()` in `main.tsx`.
3. `guards.tsx`, the router changes, and the login, register and verify-email pages.
4. Replace `MOCK_USER`, enable Sign out, remove "Reset demo data", build the profile editing.
5. `tab-sync.ts`, the storage cleanup (section 12), and the `onSignOut` hooks.
6. Run the checklist below against a local backend.

Until Part 2 is implemented, the workspace pages still read the local knowledge store. That's
expected: this part changes only who the user is, not where their data lives.

### Manual test checklist

| # | Scenario | Expected |
|---|---|---|
| 1 | Open the app with no session | Redirected to `/login`; visiting `/w/abc` gives `/login?next=%2Fw%2Fabc` |
| 2 | Register a new account | On the code screen, **not** signed in, and no account exists yet (`/auth/login` gives `403 signup_pending`, not `200`); the code is in the API's log (console email). Entering it signs you in and opens the dashboard; the name shows in the sidebar, settings and greeting |
| 2a | On the code screen: a wrong code, "Send a new code" twice, reload | "That code isn't right."; the second resend counts down from 60 s; after a reload you are still on the code screen |
| 2b | Register, close the tab, sign in with the same email and password | The code screen with "Finish signing up…"; "Send a new code", then the new code signs you in |
| 2c | Open `/verify-email` in a new tab (no ticket) | Sent to `/register` |
| 3 | Register the same email again (after confirming) | "An account with this email already exists." with a sign-in link |
| 3a | Register, don't confirm, register the same email again (in another tab) | `202`; the first tab's code screen now shows "This sign-up has expired. Please sign up again." |
| 4 | Sign in with a wrong password 5 times, then the right one | The 6th attempt shows the cooldown (`429`, about 15 min) |
| 5 | Reload the page while signed in | Still signed in (brief spinner) |
| 6 | Backend `ACCESS_TOKEN_EXPIRE_MINUTES=1`, use the app for 3+ min | No sign-outs; the network tab shows one `/auth/refresh` about every minute |
| 7 | Two tabs, both idle past the access-token expiry, then use both at once | Both keep working; one `/auth/refresh` per expiry per tab, **never** a `401` from refresh |
| 8 | Sign out in tab A | Tab B goes to `/login` within a moment; `lattice:refresh-token` is gone |
| 9 | Stop the backend, reload | "Can't reach the server" with Retry; starting the backend and pressing Retry signs you in again |
| 10 | Revoke the session in the database (`UPDATE auth_sessions SET revoked_at = now()`) and click around | `/login` with "Your session expired" |
| 11 | Edit the name in settings | Updates everywhere; an empty name is rejected |
| 12 | Sign in, sign out, sign in as another user | No trace of the first user (name, undo history, view settings) |
| 13 | Open `/login?next=//evil.example` and sign in | Lands on `/`, not the other site |
| 14 | Dev build with StrictMode, reload 5 times | Still signed in (no reuse sign-outs) |
