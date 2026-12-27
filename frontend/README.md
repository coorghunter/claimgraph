# ClaimGraph frontend

The frontend is a Next.js App Router application using TypeScript, Tailwind
CSS, a shared responsive workspace shell, and typed clients for the existing
FastAPI APIs. It does not substitute demo records for backend data.

## Run locally

Use Node.js 20.9 or later:

```bash
npm install
npm run dev
```

By default, the API client targets `http://localhost:8000`. Set
`NEXT_PUBLIC_API_BASE_URL` to the FastAPI origin when it runs elsewhere. The
backend must separately allow the frontend origin through its configured CORS
origins.

## Screens and API integration

- Overview and Analytics use authenticated `GET /api/analytics`, including
  server-side role-scoped aggregations and date/product filters.
- Claims uses `GET /api/claims`; Reviews uses `GET /api/reviews`. The backend
  filters both queues to all claims for Admins and assigned claims for Claims
  Officers.
- Claim Details loads claim status, review packet, audit history, source
  documents, and Starr Core outbox status from the existing APIs. It uploads
  multiple PDF/JPEG files through `POST /api/claims/{claim_id}/documents` and
  records officer decisions through the review API. The backend worker handles
  processing and decision delivery.
- Policies uses authenticated `GET /api/policies` to browse the structured
  catalog and rules-version data.
- Admin User Management uses the existing `/api/admin/users` endpoints.
- Global Audit uses Admin-only `GET /api/admin/audit-events`.
- Operational Settings is Admin-only and read-only. No operational
  configuration values are exposed by the current backend API, so this screen
  does not invent values or offer unsupported edits.

Authentication is wired to `POST /api/auth/login`, `GET /api/auth/me`, and
`POST /api/auth/logout`. Access tokens are held in memory only, added as bearer
headers by the API client, and cleared on sign out. A page refresh requires the
user to sign in again; no token is persisted in browser storage. The UI does
not bypass backend RBAC or infer claim access from client state. Screens
surface sign-in, forbidden, service-error, loading, and empty states as
applicable.

The claims queue shows the newest persisted job per claim; unsubmitted
dataset-index records are not shown. Missing or conflicting extracted values
are displayed as unavailable rather than guessed. Claim document previews are
restricted to documents referenced by the authorized job.

## Checks

```bash
npm run lint
npm run typecheck
npm run build
```
