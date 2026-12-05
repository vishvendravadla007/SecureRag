# Vercel Frontend Deployment — SecureRAG

Status: **deployed and verified**

Backend live URL: `https://securerag-3sxo.onrender.com`
Frontend production URL: `https://securerag-app.vercel.app`
Repository: `https://github.com/enjoybaap6/SecureRag.git`
Branch: `testing`
Commit: `d8310e1` (frontend code unchanged since `3b4eb97`)
Plan: **Hobby (free) only**

## Deployment record (2026-11-04)

- Vercel project: `securerag-app`, team `vishus-projects-8e9760e2`, Hobby plan
- Deployment: `dpl_FXWoiioz4hpShygvxCAQk2im8dUe` — `READY`
- Production URL: `https://securerag-app.vercel.app`
- Backend deploy: `dep-dblj2p0ae00c73cd2110` — `live`, commit `d8310e1`
- Render `CORS_ORIGINS`: `https://securerag-app.vercel.app`
- Browser verification: signup `201`, authenticated `/auth/me` `200`, dashboard API calls `200`,
  cross-origin preflights `200`, no console errors.
- Session cookies: `Secure`, `HttpOnly`, `SameSite=None` (verified in Chrome).
- Note: this Vercel project is not Git-connected yet; future deploys use the CLI or run
  `vercel git connect`.
- Note: document storage is local and ephemeral (no Render disk, no S3/R2); upload persistence
  is not configured.

## Verified build

Local production build completed successfully:

```text
✓ Compiled successfully
✓ Linting and checking validity of types
✓ Generating static pages (25/25)
```

- Next.js `15.5.26`
- Framework preset: Next.js
- Root directory: repository root
- Build command: `npm run build`
- Install command: `npm install`
- Output directory: `.next` (managed by Next.js; `vercel.json` already sets it)

## Required Vercel environment variables

| Variable | Value |
|---|---|
| `NEXT_PUBLIC_API_URL` | `https://securerag-3sxo.onrender.com` |
| `NEXT_PUBLIC_USE_MOCKS` | `false` |

Set these for **Production** (and Preview if previews will be used). Do not set `NEXT_PUBLIC_USE_MOCKS=true`.

## Deploy options

### Option A — Vercel dashboard import (recommended, no CLI install)

1. Open <https://vercel.com/new>
2. Import `enjoybaap6/SecureRag`
3. Select branch **`testing`**
4. Framework preset: **Next.js**
5. Root directory: **repository root**
6. Add the two environment variables above
7. Keep the **Hobby** plan
8. Deploy

### Option B — Vercel CLI (browser login)

```powershell
npx vercel login
npx vercel link
npx vercel --prod
```

When prompted, link to the existing project if one already exists; do not create a paid project.

## After the frontend gets its domain

1. Copy the production domain, e.g. `https://securerag-xxxx.vercel.app`.
2. In Render → `securerag` service → **Environment**, set:
   - `CORS_ORIGINS=https://securerag-xxxx.vercel.app`
   - `COOKIE_SECURE=true`
   - `COOKIE_SAMESITE=none`
3. Save and let Render restart.
4. Verify from the browser:
   - login succeeds
   - session cookie is set with `Secure; SameSite=None`
   - `/app/dashboard` loads real data (not mock data)
   - document upload and chat citations work

## Notes

- The existing `https://securerag.vercel.app` is a static landing page with an unrelated Telegram/LangGraph description; it is **not** this Next.js application. Do not assume it is the deployment target.
- `https://secure-rag.vercel.app` is a 458-byte placeholder titled `frontend`; also not this app.
- The frontend calls the API with `credentials: "include"` and XHR `withCredentials = true`, so exact-origin CORS and `SameSite=None; Secure` are mandatory.
- Do not add a custom domain, paid plan, or paid add-on.
