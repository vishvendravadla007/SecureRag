# SecureRAG — Step 7 Comprehensive Security Audit Report

- **Project:** SecureRAG (`C:\Users\vishv\securerag`)
- **Branch:** `testing` (all fixes remain uncommitted in the local working tree per instructions)
- **Scope:** Full-stack security audit across Domains A–I (`Authentication & Session`, `Authorization & RBAC`, `Multi-Tenant Isolation`, `API Security`, `File Upload & Storage`, `RAG & LLM Security`, `Frontend Security`, `Secrets & Configuration`, `Audit Logging & Privacy`), remediation of confirmed safe findings, regression test coverage, and full-suite verification.

---

## 1. Classification Key

Every finding in this report uses one of the four mandatory classifications:

1. **Confirmed vulnerability** — Directly verified in code/tests before remediation; fixed and covered by regression tests where noted.
2. **Potential vulnerability requiring further verification** — Defense-in-depth gap, architectural trade-off, dependency advisory, or production runtime configuration that cannot be fully verified without modifying production state or upgrading major frameworks.
3. **Not vulnerable based on tested evidence** — Directly inspected in code and/or exercised by automated tests with no flaw found.
4. **Not tested** — Out of scope for offline/non-destructive testing (e.g., live third-party OAuth round-trips or destructive production penetration tests).

---

## 2. Executive Summary

Across the 9 security domains, **5 confirmed vulnerabilities** were identified and fixed locally in the backend, **6 regression tests** were added in `backend/tests/test_security_audit_step7.py`, and all automated verification checks passed after the final edit:

| Severity | Finding | Status |
|---|---|---|
| High | OAuth sign-in auto-reactivated deactivated accounts (`oauth_service.py`) | **Fixed & Verified** |
| Medium | Cookie-authenticated unsafe requests lacked CSRF Origin/Referer/`Sec-Fetch-Site` check (`request_context.py`) | **Fixed & Verified** |
| Medium | `PUT /settings/notifications` lacked `ADMIN` role enforcement (`settings.py`) | **Fixed & Verified** |
| Medium | `GET /notifications` exposed filenames/IDs of restricted documents to non-admins (`audit.py`) | **Fixed & Verified** |
| Low | OAuth callback state not provider-bound, non-constant-time check, raw `error` reflected, incomplete cookie delete (`auth.py`, `oauth_service.py`, `audit_service.py`) | **Fixed & Verified** |

---

## 3. Remediated Findings (`Confirmed vulnerability`)

### 3.1 OAuth Account Suspension Bypass (`High`)
- **Classification:** `Confirmed vulnerability` (**Fixed & Verified**)
- **Locations:**
  - `backend/app/services/oauth_service.py` (`oauth_login`, `exchange_and_load_user`)
- **Issue Before Fix:** Existing accounts signing in via `/auth/oauth/{provider}/callback` with `user.is_active == False` were silently reactivated (`user.is_active = True; user.status = "active"`), allowing deactivated/removed users to regain workspace access via OAuth. Additionally, GitHub OAuth trusted `info.get("email")` from `/user` without always verifying it against `/user/emails`, and `oauth_login` could build a session even when `memberships` was empty.
- **Remediation Applied:**
  - Removed auto-reactivation and raised `AppError("ACCOUNT_DISABLED")` when `not user.is_active`.
  - Raised `AppError("NO_MEMBERSHIP", status_code=403)` if `memberships` is empty.
  - Updated GitHub profile resolution in `exchange_and_load_user` to select only verified email addresses from `GITHUB_EMAILS_URL`.
- **Verification:** `test_oauth_rejects_disabled_user` in `backend/tests/test_security_audit_step7.py` confirms HTTP `403 ACCOUNT_DISABLED` and preserves `status="disabled"`.

### 3.2 Missing CSRF Origin Validation on Cookie-Authenticated Mutations (`Medium`)
- **Classification:** `Confirmed vulnerability` (**Fixed & Verified**)
- **Location:** `backend/app/middleware/request_context.py` (`RequestContextMiddleware`, `_is_csrf_origin_blocked`)
- **Issue Before Fix:** Session cookies (`sr_access_token`, `sr_refresh_token`) can be configured with `COOKIE_SAMESITE=none; COOKIE_SECURE=true` in cross-site deployments (`securerag-app.vercel.app` -> `securerag-3sxo.onrender.com`). Because `POST` form submissions or simple `text/plain` requests carry ambient cookies without triggering CORS preflight, mutating endpoints called without an explicit `Authorization: Bearer` header lacked server-side Origin/Referer validation.
- **Remediation Applied:** Added `_is_csrf_origin_blocked(request)` in `RequestContextMiddleware` for unsafe methods (`POST`, `PUT`, `PATCH`, `DELETE`) when `Authorization` is absent and an auth cookie (`sr_access_token` or `sr_refresh_token`) is present:
  - Rejects `Origin: null`, malformed origins, or origins not matching self-origin, `settings.cors_origins_list`, or `settings.frontend_url` with HTTP `403 CSRF_ORIGIN_DENIED`.
  - Falls back to validating `Referer` origin when `Origin` is absent, and rejects `Sec-Fetch-Site: cross-site` requests lacking a trusted origin.
  - Leaves explicit `Authorization: Bearer` API clients and non-browser/server callers without `Origin`/`Referer`/`Sec-Fetch-Site` headers unaffected.
- **Verification:** `test_cookie_csrf_blocks_untrusted_origin_allows_trusted_and_bearer` verifies blocking of untrusted `Origin`, `Origin: null`, untrusted `Referer`, and `Sec-Fetch-Site: cross-site`, while allowing trusted `Origin` and `Bearer` requests.

### 3.3 Missing `ADMIN` RBAC Guard on Organization Notification Settings (`Medium`)
- **Classification:** `Confirmed vulnerability` (**Fixed & Verified**)
- **Location:** `backend/app/api/v1/settings.py` (`save_notifications` / `PUT /settings/notifications`)
- **Issue Before Fix:** `SettingsService` stores a single shared `TenantSettings` row per tenant (`SettingsLayout` describes all Settings tabs as organization-wide configuration). Unlike `PUT /settings/general`, `/security`, `/ai`, and `/billing` (all guarded by `Depends(require_role(Role.ADMIN))`), `PUT /settings/notifications` allowed any `VIEWER` or `MEMBER` to overwrite tenant-wide notification settings.
- **Remediation Applied:** Added `dependencies=[Depends(require_role(Role.ADMIN))]` to `PUT /settings/notifications`.
- **Verification:** `test_non_admin_cannot_modify_notification_settings` verifies `MEMBER` and `VIEWER` receive `403 INSUFFICIENT_ROLE`, while `OWNER`/`ADMIN` receive `200`.

### 3.4 Document ACL Metadata Leak in Notification Feed (`Medium`)
- **Classification:** `Confirmed vulnerability` (**Fixed & Verified**)
- **Location:** `backend/app/api/v1/audit.py` (`list_notifications` / `GET /notifications`)
- **Issue Before Fix:** Non-admin callers (`not role_at_least(membership.role, Role.ADMIN)`) were shown all audit entries where `entry.resource_type == "document"`, exposing the `resource_label` (filename) and `resource_id` link of `confidential` or `restricted` documents they had no permission to view.
- **Remediation Applied:** Loaded referenced `Document` rows and `DocumentPermission` grants scoped to `tenant.id` and filtered non-admin document notifications through `DocumentService._can_view(membership.role, user.id, doc, grants)` (and suppressed deleted-document events unless `entry.user_id == user.id`).
- **Verification:** `test_notifications_do_not_leak_restricted_document_titles` confirms `MEMBER` sees permitted public documents and never sees `restricted` documents created by `OWNER`.

### 3.5 OAuth Callback Hardening & Audit Metadata Key Coverage (`Low`)
- **Classification:** `Confirmed vulnerability` (**Fixed & Verified**)
- **Locations:**
  - `backend/app/api/v1/auth.py` (`oauth_start`, `oauth_callback`)
  - `backend/app/services/audit_service.py` (`SENSITIVE_KEYS`, `sanitize_metadata`)
- **Issue Before Fix:**
  - `oauth_state` cookie stored raw `state` without provider binding and compared with `!=` instead of constant-time `secrets.compare_digest`.
  - Unsanitized `error` query parameter on `/oauth/{provider}/callback` was interpolated into the error detail message.
  - `delete_cookie("oauth_state", path="/")` omitted `httponly`, `secure`, and `samesite` flags, and frontend redirect defaulted directly to `http://localhost:3000` when `FRONTEND_URL` was unset without checking `cors_origins_list`.
  - `AuditService` `sanitize_metadata` only checked exact keys in `SENSITIVE_KEYS`, missing suffixed keys such as `reset_token`, `client_secret`, or `oauth_state`.
- **Remediation Applied:**
  - Bound `oauth_state` cookie value as `f"{provider}:{state}"` and compared using `secrets.compare_digest`.
  - Replaced raw error reflection with a static message, added full cookie attributes on `delete_cookie`, and resolved frontend redirect from `settings.frontend_url` or first non-wildcard origin in `settings.cors_origins_list`.
  - Extended `SENSITIVE_KEYS` (`reset_token`, `invite_token`, `oauth_state`, `client_secret`) and added `_SENSITIVE_SUFFIXES = ("_token", "_secret", "_password", "_key")`.
- **Verification:** `test_oauth_state_bound_to_provider_and_error_not_reflected` and `test_audit_sanitize_metadata_drops_sensitive_suffixes_and_keys`.

---

## 4. Domain-by-Domain Findings

### Domain A — Authentication & Session Security
- **Password hashing (`backend/app/core/security.py`):** `Not vulnerable based on tested evidence` — Uses Argon2id (`time_cost=2, memory_cost=19_456, parallelism=1`). Unknown email login and password-reset flows execute dummy work to reduce timing side channels (`auth_service.py`).
- **JWT tokens & invites (`backend/app/core/security.py`, `auth_service.py`):** `Not vulnerable based on tested evidence` — Enforces token `type` (`access`, `refresh`, `invite`); invite acceptance validates `tid` + `setup` flags and membership presence; `JWT_SECRET_KEY` is required when `APP_ENV=production` (`main.py`).
- **OAuth suspension bypass & callback state (`oauth_service.py`, `auth.py`):** `Confirmed vulnerability` (**Fixed & Verified**, see Sections 3.1 & 3.5).
- **Stateless refresh tokens & password-reset rate limit (`auth_service.py`, `rate_limit.py`):** `Potential vulnerability requiring further verification` — Refresh tokens are stateless JWTs without a server-side JTI revocation blocklist (relying on 14-day expiry, cookie clearing on logout, and `user.is_active` checks); additionally, `POST /auth/forgot-password` does not apply `LoginRateLimiter` (`rate_limiter.check`), though SMTP/rate abuse impact depends on external mail configuration.
- **Trusted proxy `X-Forwarded-For` (`dependencies.py`):** `Potential vulnerability requiring further verification` — `client_context()` reads the leftmost `X-Forwarded-For` IP for audit logs and rate limiting, which is safe behind Render's proxy if Render overwrites/prepends cleanly, but could be spoofed if exposed directly without a trusted proxy layer.

### Domain B — Authorization & RBAC
- **Permission matrix & route dependencies (`permissions.py`, `api_keys.py`, `users.py`, `collections.py`, `chat.py`, `search.py`):** `Not vulnerable based on tested evidence` — Protected routes consistently enforce `require_permission` / `require_role` and service-layer role checks (including `CANNOT_MODIFY_SELF`, `LAST_OWNER`, and owner-rank protection in `user_service.py`).
- **`PUT /settings/notifications` missing `ADMIN` guard (`settings.py`):** `Confirmed vulnerability` (**Fixed & Verified**, see Section 3.3).
- **`GET /notifications` restricted document leak (`audit.py`):** `Confirmed vulnerability` (**Fixed & Verified**, see Section 3.4).

### Domain C — Multi-Tenant Isolation
- **Server-derived tenant resolution (`dependencies.py`, `document_service.py`, `collection_service.py`, `chat.py`, `search.py`):** `Not vulnerable based on tested evidence` — Tenant context comes solely from verified DB memberships; explicit `X-Tenant-Id` / `sr_tenant` hints are verified against memberships (`403 TENANT_ACCESS_DENIED`). Cross-tenant resource lookups consistently scope by `tenant_id` (`404` on mismatch).
- **Vector & lexical retrieval tenant filtering (`rag/retriever.py`, `ingestion/vector_store.py`, `document_service.py`):** `Not vulnerable based on tested evidence` — `tenant_id` is stamped server-side at ingest and enforced on vector search and `DocumentService._can_view` ACL checks before context reaches LLM generation.

### Domain D — API Security & Input Validation
- **CORS, security headers & error envelope (`main.py`, `exceptions.py`, `request_context.py`):** `Not vulnerable based on tested evidence` — Production forbids `*` in `CORS_ORIGINS`; unhandled exceptions return `500 INTERNAL_ERROR` without stack traces; `RequestContextMiddleware` sets `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: strict-origin-when-cross-origin`.
- **Cookie-authenticated CSRF (`request_context.py`):** `Confirmed vulnerability` (**Fixed & Verified**, see Section 3.2).
- **SQL injection & command/eval sinks (`backend/app`):** `Not vulnerable based on tested evidence` — Recursive scan found zero `text(f"...")`, `execute(f"...")`, `subprocess`, `os.system`, `shell=True`, `yaml.load`, `pickle.loads`, `eval(`, or `exec(` sinks; queries use SQLAlchemy ORM parameterization.
- **Configured integration URLs (`config.py`, `storage.py`):** `Not vulnerable based on tested evidence` — `LLM_BASE_URL`, `QDRANT_URL`, and `STORAGE_ENDPOINT_URL` are server-side environment settings, never client request parameters.

### Domain E — File Upload & Storage Security
- **Upload bounds & private storage (`documents.py`, `document_service.py`, `storage.py`):** `Not vulnerable based on tested evidence` — Uploads bound body reads to `max_upload_bytes + 1`, validate extension/content, generate server-owned storage paths/keys (`<tenant_id>/<document_id>.<ext>`), return `Content-Disposition: attachment` with ASCII fallback + RFC 5987 `filename*` + `Cache-Control: private, no-store`, and keep S3/B2 objects private with no presigned public URLs.

### Domain F — RAG & LLM Security
- **Prompt injection defense & grounded citations (`rag/answer.py`):** `Not vulnerable based on tested evidence` — `SYSTEM_PROMPT` explicitly treats context passages as untrusted data; `bound_context` enforces `MAX_CONTEXT_CHUNKS = 8` and `MAX_CONTEXT_CHARS = 12_000`; `build_citations` maps `[n]` markers strictly back to retrieved chunk metadata without trusting model-supplied IDs/names/pages.

### Domain G — Frontend Security
- **Token storage & tenant hint handling (`src/lib/api/client.ts`):** `Not vulnerable based on tested evidence` — Access token is kept in module memory only (never `localStorage`); `localStorage` holds only UI state and public display cache (`securerag-auth` / `securerag-ui`), and tenant hints are cross-checked against current memberships before sending.
- **XSS / DOM sinks (`src/components/chat/markdown.tsx`, `src/components/ui/chart.tsx`):** `Not vulnerable based on tested evidence` — Chat responses render through `react-markdown` (`^10.1.0`) with `remarkGfm` without raw HTML plugins (default `urlTransform` strips unsafe schemes); the sole `dangerouslySetInnerHTML` usage in `src/components/ui/chart.tsx` injects CSS custom properties from developer-defined `ChartConfig` keys rather than user input.
- **Open redirects (`src/app/(auth)/login/page.tsx`, `signup/page.tsx`):** `Not vulnerable based on tested evidence` — Redirects after sign-in/signup use fixed `/app/dashboard` or `${NEXT_PUBLIC_API_URL}/api/v1/auth/oauth/{provider}` paths; URL query parameters checked in `src/` (`reset-password`, `documents`, `chat`) are never passed to navigation targets.
- **Security headers (`next.config.ts`):** `Not vulnerable based on tested evidence` — Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Permissions-Policy: camera=(), microphone=(), geolocation=()`. (`Content-Security-Policy` is not explicitly configured in `next.config.ts` — noted below as `Potential vulnerability requiring further verification` for defense-in-depth).

### Domain H — Secrets, Config & Dependencies
- **Tracked secret scan & `.gitignore`:** `Not vulnerable based on tested evidence` — Scan across `git ls-files` matched only documented placeholder examples (`.env.example`, `.env.production.example`, `docs/DEPLOYMENT.md`, `backend/app/core/config.py` defaults/normalizers, and test fixtures). `.env` and `.env*.local` are gitignored (only `.env.local.example` and `.env.production.example` are tracked). `AuditService` secret key filtering hardened (see Section 3.5).
- **Frontend `npm audit --omit=dev`:** `Potential vulnerability requiring further verification` — Reported **3 advisories** (1 critical, 2 high):
  - `next` (`15.5.26`, advisories affecting `<=16.3.0-preview.10` including SSG/ISR cache poisoning, Image Optimization SVG, Server Actions DoS, Edge runtime cookie header exposure). Fix noted by `npm audit`: major/breaking upgrade outside semver (`15.5.29` / `16.x`), left unchanged to avoid unrequested dependency upgrades.
  - `postcss` (transitive under `next`, advisories `<=8.5.22`, resolved alongside Next.js upgrade).
  - `zod` (`^4.6.5`, high advisory for `<4.6.6` constrained-collection memory exhaustion; fix available via `npm audit fix`).
- **Backend Python dependency vulnerability scan (`pip-audit`):** `Not tested` — `pip-audit` is not installed in `backend/.venv`, so automated CVE matching against PyPI advisories was not run in this environment (packages listed cleanly via `pip list`).
- **Missing CSP header in Next.js (`next.config.ts`):** `Potential vulnerability requiring further verification` — No `Content-Security-Policy` header is configured in `next.config.ts`.
- **Live third-party OAuth provider round-trip & live production write attacks:** `Not tested` — Real Google/GitHub consent flows require external provider credentials not active in local tests; destructive production tests are prohibited by Step 7 safety rules.

### Domain I — Audit Logging & Privacy
- **Audit log RBAC & secret redaction (`audit.py`, `audit_service.py`):** `Not vulnerable based on tested evidence` for `GET /audit` (`view_audit_logs` restricted to `ADMIN+`, atomic logging in service transactions). `GET /notifications` leak and `sanitize_metadata` suffix coverage fixed as `Confirmed vulnerability` (Sections 3.4 & 3.5).

---

## 5. Verification Summary (Observed After Final Code Edits)

- **Backend Ruff (`ruff check app tests`):** Passed (`0` errors, exit `0`).
- **Backend Pytest (`pytest -q`):** **475 passed**, 0 failed, 1 warning (`Qdrant` local payload index `UserWarning` in `tests/test_chat_generation.py`) in `428.92s` (exit `0`). Includes all 6 new regression tests in `backend/tests/test_security_audit_step7.py`.
- **Frontend TypeScript (`npm run typecheck`):** Passed (`tsc --noEmit`, exit `0`).
- **Frontend ESLint (`npm run lint`):** Passed (`eslint . --max-warnings 0`, exit `0`).
- **Frontend Vitest (`npm test`):** **15 passed** across 6 files, 0 failed (exit `0`).
- **Frontend Upload Workflow (`node tests/upload-workflow.test.mjs`):** **12 passed**, 0 failed (exit `0`).
- **Frontend Production Build (`npm run build`):** Passed — **30/30** routes built cleanly (exit `0`). (No frontend code files were modified during Step 7.)
