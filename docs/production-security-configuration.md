# Production security configuration

Set `CLAIMGRAPH_ENVIRONMENT=production` to enable production startup checks.
Claim and administrative routes require individual accounts and short-lived
signed Bearer access tokens. `/health` and the login endpoint remain
unauthenticated, and interactive API documentation is disabled. Production
requires:

- `CLAIMGRAPH_DATABASE_URL` with the PostgreSQL `psycopg` driver.
- `CLAIMGRAPH_AUTH_TOKEN_SIGNING_SECRET`, a non-default secret of at least 32
  characters.
- `CLAIMGRAPH_DEBUG=false`.

The default token lifetime is 15 minutes and is capped at one hour. Logout
revokes the current token in PostgreSQL. Account roles and active status are
checked against PostgreSQL on each authenticated request, so role changes and
account deactivation take effect immediately.

After applying Alembic migrations to `head`, provision the first production
administrator interactively from the `backend/` directory:

```text
python -m app.auth.cli
```

The command prompts for the initial username and password and only succeeds
when the account table is empty. In non-production environments, the one-time
`POST /api/auth/bootstrap-admin` endpoint is available for local setup.
Administrators can create/deactivate accounts, change roles, reset passwords,
and grant/revoke per-claim access. Passwords are stored with Argon2id hashes
and new/reset passwords must be at least 12 characters.
The roles are `admin` and `claims_officer`; Claim Officers receive no claim
access by default.

The application rejects wildcard CORS. Configure browser access only for
explicit HTTPS origins, for example:

```text
CLAIMGRAPH_CORS_ALLOWED_ORIGINS=["https://claims.example"]
```

An empty origin list disables cross-origin browser access. If a Starr SOAP
endpoint is configured in production, it must use HTTPS and both SOAP
credentials must be set.

Document limits are configurable with `CLAIMGRAPH_MAX_DOCUMENT_SIZE_BYTES`,
`CLAIMGRAPH_MAX_DOCUMENT_PAGES`, `CLAIMGRAPH_MAX_IMAGE_PIXELS`, and
`CLAIMGRAPH_ALLOWED_DOCUMENT_EXTENSIONS` (a JSON list containing only `.pdf`,
`.jpg`, and/or `.jpeg`). Defaults are 25 MiB, 500 pages, 40 million image
pixels, and all three supported extensions. The dataset loader rejects
documents that escape the claim directory, exceed limits, or do not match
their declared format.

Reviewer identity is taken from the authenticated account, not the decision
request body. Deploy behind a trusted TLS-terminating boundary. This local
account system does not provide MFA, rate limiting, password recovery, or
enterprise identity federation, and is not evidence of regulatory compliance
or production readiness.

The evaluator test hook is disabled by default and is enabled explicitly with
`CLAIMGRAPH_TEST_HOOK_ENABLED=true`. When enabled, only the evaluator submission
and claim-ID status routes bypass account authentication; ordinary claim,
review, history, and administrative routes remain authenticated. This setting
is permitted in production but the application does not restrict its network
exposure. Enable it only on an isolated evaluator deployment with deployment-
level network controls and isolated claim data, then disable it after the run.
