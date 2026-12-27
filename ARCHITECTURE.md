# ClaimGraph architecture

## System view

```mermaid
flowchart LR
    Browser[Browser] --> Frontend[Next.js frontend]
    Frontend -->|Bearer-authenticated REST| API[FastAPI application]
    API --> Identity[Identity and claim-access service]
    API --> JobService[Claim job service]
    JobService -->|durable job/result| PostgreSQL[(PostgreSQL)]
    JobService -->|in-process wake-up| Queue[In-memory work queue]
    Queue --> Worker[Claim processing worker]
    Worker --> Documents[Dataset and upload document store]
    Documents --> Processor[Document processor and page classifier]
    Processor --> OCR[Configured OCR adapter]
    Processor --> Evidence[Evidence extractor with provenance]
    Evidence --> Fraud[Fraud and quality signals]
    Evidence --> PolicyContext[Policy context resolver]
    PolicyContext -->|Login / GetPolicy| Starr[Starr Core SOAP 1.1]
    PolicyContext --> Catalog[Structured policy catalog]
    Worker --> Adjudicator[Deterministic adjudication]
    Worker --> Reasoner[Optional policy-clause reasoning]
    Reasoner -->|retrieved clauses + scoped evidence| LLM[Configured OpenAI-compatible provider]
    Worker -->|persist result| PostgreSQL
    Reviewer[Claims Officer] --> Frontend
    API --> Review[Officer review service]
    Review -->|append only| Audit[(claim_review_audit)]
    Review -->|same transaction| Outbox[(core_decision_submissions)]
    Outbox -->|SubmitClaimDecision / GetClaimStatus| Starr
```

The in-memory queue is a wake-up mechanism, not the durable source of truth.
Jobs, processing state, and results are stored in PostgreSQL when configured;
the worker periodically recovers eligible work from that store.

## End-to-end claim flow

1. A claim enters through the authenticated document-registration/upload path
   or the explicitly enabled evaluator path. Uploaded documents are validated
   for allowed type/signature, size, page/pixel limits, and safe filenames.
2. Registration stores uploads under the configured upload root. The worker's
   preflight reads embedded PDF text or invokes OCR, extracts evidence with
   source/page provenance, and pins the rules version from admission-date
   evidence before the durable job is queued.
3. The worker classifies pages and claim type, then computes fraud/quality
   signals from the extracted evidence. Those signals carry supporting
   evidence and request review; they do not prove fraud or automatically
   reject a claim.
4. A single verified document-derived policy number may be sent to Starr
   `GetPolicy`. The resolver combines returned member/plan values with
   document-derived product evidence and the structured policy catalog.
   Missing, conflicting, unavailable, or unknown policy values remain review
   conditions rather than guessed data.
5. Deterministic adjudication computes the financial result from policy
   context, evidence, and the pinned rules version. Optional LLM reasoning is
   invoked for retrieved-clause interpretation; its citations are validated
   against those sources. LLM output cannot supply or alter the payable amount
   or deterministic decision.
6. The job result is persisted and exposed to the authorized queue and review
   workspace. An officer decision appends an immutable audit record. When Core
   delivery is configured, the same transaction creates an outbox submission;
   retries reuse its persisted request id, and ambiguous delivery can be
   reconciled with `GetClaimStatus`.

## Components and responsibilities

| Component | Responsibility |
| --- | --- |
| Next.js frontend | Authenticated queue, claim details, review, policy catalog, administration, and analytics UI |
| FastAPI routes | Request validation, authentication/access enforcement, pagination, status and response serialization |
| Identity service | Admin/Claims Officer accounts, password verification, bearer-token revocation, and per-claim access |
| Dataset/document services | Manifest validation, safe persistent uploads, PDF/image validation, page processing, and OCR integration |
| Evidence extractor | Converts document text/layout into typed, confidence-bearing candidates with source/page provenance |
| Claim worker | Queue preflight, rules-version pinning, processing stages, lease/retry handling, and result persistence |
| Policy context resolver | Calls optional Starr lookup with verified policy evidence and maps only recognized fields/products |
| Deterministic adjudicator | Applies M6/M7 rules and calculates payable amount independently of LLM output |
| Policy reasoning service | Retrieves relevant clauses, calls an optional compatible provider, parses structured output, and validates citations |
| Officer review service | Produces review packets and appends officer decisions/audit records |
| Core decision service | Persists an idempotent outbox item and sends officer-authorized decisions through the SOAP adapter |
| PostgreSQL stores | Durable jobs, accounts/access, revoked tokens, append-only reviews, and Core outbox state |

## Database entities and relationships

```mermaid
flowchart TB
    Users[auth_users]
    Access[claim_user_access]
    Revoked[auth_revoked_tokens]
    Jobs[claim_jobs]
    Audits[claim_review_audit]
    Submissions[core_decision_submissions]

    Users -->|FK user_id| Access
    Users -->|FK authorized_by| Access
    Users -->|FK user_id| Revoked
    Jobs -.->|claim_id logical association; no claim table/FK| Access
    Jobs -.->|claim_id logical association| Audits
    Audits -.->|unique audit_record_id logical link; no FK| Submissions
```

- `auth_users` stores username, role (`admin` or `claims_officer`), password
  hash, active state, token version, and timestamps.
- `claim_user_access` assigns a user to a claim id. The user and grantor fields
  reference `auth_users`; `claim_id` is not a foreign key to a claims table.
- `auth_revoked_tokens` stores revoked-token identifiers and expiration times.
- `claim_jobs` stores one row per submitted job, including claim id, source
  references, status, result payload, pinned rules version, attempts, progress,
  and processing lease. There is no separate claims or policy table.
- `claim_review_audit` stores officer decisions and reasoning snapshots. A
  PostgreSQL trigger makes it append-only.
- `core_decision_submissions` is the durable outbox. Its audit-record id and
  request id are unique; the audit association is logical rather than a
  database foreign key.
- Policy wording and the structured clause catalog are files under `data/`;
  uploaded documents are files under the configured upload root. Evaluation
  manifests and gold-set labels are separate evaluation assets.

## Engineering trade-offs

- **Durable store plus in-process queue:** PostgreSQL enables recovery and
  persistent status; an in-memory queue keeps dispatch simple. Database state
  remains authoritative across restarts.
- **Queue-time preflight:** Admission-date extraction delays job acceptance
  briefly, but pins M6/M7 rules so retries and recovery do not silently change
  versions.
- **Optional external providers:** SOAP and LLM integrations require explicit
  configuration. Unknown SOAP actions or absent provider configuration are
  not replaced with guessed “success” responses.
- **Evidence-first processing:** Provenance and uncertainty are preserved,
  which favors officer review over silently choosing among conflicting data.
- **Independent financial authority:** LLMs assist with clause interpretation
  only; deterministic rules own the financial calculation.
- **Immutable audit trail:** Append-only review history supports traceability,
  but prevents removal of historical audit records through normal database
  operations.
