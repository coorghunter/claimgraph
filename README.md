# ClaimGraph

ClaimGraph is a claims-processing workbench with a Next.js frontend and a
FastAPI backend. It accepts claim documents, extracts evidence with provenance,
resolves policy context when configured, runs deterministic adjudication, and
routes uncertain cases to Claims Officer review. See
[ARCHITECTURE.md](./ARCHITECTURE.md) for the processing and persistence model.

## Requirements and local setup

- Python 3.10 or later.
- Node.js 20.9 or later.
- PostgreSQL for durable jobs and account persistence.
- Tesseract installed and available on `PATH` when using the default OCR
  engine. The configured PaddleOCR adapter is an alternative.

From the repository root, copy [.env.example](./.env.example) to
`backend/.env`, replace its placeholders, and create an empty PostgreSQL
database matching `CLAIMGRAPH_DATABASE_URL`. The example intentionally has no
working credentials or external-provider secrets. Generate a signing secret
with `python -c 'import secrets; print(secrets.token_urlsafe(48))'`; replace
the rejected placeholder value before starting the backend.

Install and initialize the backend from `backend/`:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/alembic upgrade head
.venv/bin/python -m app.auth.cli
.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The CLI prompts for the initial administrator username and password without
echoing the password. It only creates an account when the account table is
empty. For local development without PostgreSQL, the app uses in-memory
stores; those jobs and accounts do not survive restart.

Run the frontend in a second terminal:

```bash
cd frontend
npm ci
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000 npm run dev
```

Run checks from their respective directories:

```bash
# backend
cd backend
.venv/bin/pytest

# frontend
cd frontend
npm run test
npm run lint
npm run typecheck
npm run build
```

### Evaluator login

The deployed instance uses its already-provisioned Admin account. Use the

- **Username:** "test-admin".
- **Password:** "Claim@testadmin2027".

These are the existing deployed-account credentials. Do not create another
Admin account, use the local bootstrap flow, or change the deployed account's
password for evaluator access.

The CLI instructions above are only for provisioning a fresh local development
database; they are not an alternative evaluator login method.

## Implemented feature status

| Area | Status |
| --- | --- |
| Claim intake, document validation, evidence extraction, and provenance | Implemented; upload and dataset-backed paths use the existing worker |
| Claims and review queues, account roles, and per-claim access | Implemented; authenticated and role-scoped |
| OCR | Implemented through configured Tesseract, PaddleOCR, or unavailable adapters |
| Policy and member lookup | Implemented as an optional configured Starr SOAP 1.1 client |
| M6/M7 deterministic rules and officer review | Implemented; unresolved or conflicting evidence routes to review |
| Fraud and quality signals | Implemented as review signals, not automatic fraud findings or rejection |
| Policy-clause reasoning | Implemented as an optional OpenAI-compatible provider; disabled by default |
| Core decision delivery | Implemented as officer-initiated SOAP delivery through a durable outbox |
| Evaluation tooling | Implemented separately from live queue loading; datasets and gold-set fixtures are not startup seeds |

External SOAP and LLM availability depends on deployment configuration and
contract values. No runtime credentials or default login are included in this
repository. A configured adapter is not by itself proof that an external
service is reachable.

Verification status: the Groq-compatible reasoning provider has passed a live
direct-service request and citation-validation smoke test; the complete
background-worker-to-review flow has not been verified against the live
provider. The SOAP adapter has passed a live Login request. The tested
GetPolicy request returned `POLICY_NOT_FOUND`; successful live policy lookup,
SubmitClaimDecision, and GetClaimStatus reconciliation have not yet been
verified. Do not interpret adapter implementation or mocked tests as proof of
those external operations working end to end.

## Reproducible offline evaluation

From the repository root, run
`python backend/scripts/run_claimgraph_evaluation.py`. The command uses the
existing claim dataset, `data/gold_set_20.json` as evaluation-only labels, and
`data/evaluation/manual_review_baseline.json`; by default it processes the
manual baseline's five claims. Gold-set metrics use only the overlap with
those claims; claims without gold-set labels remain in the manual-baseline
report and are not assigned gold-set scores. It writes
`reports/evaluation/claimgraph_evaluation.json` and
`reports/evaluation/claimgraph_evaluation.md`. Select an OCR engine with
`--ocr-engine tesseract|paddleocr|unavailable`.
The backend defaults to Tesseract when `OCR_ENGINE` is unset and checks for
the Tesseract executable at startup; install it and ensure `tesseract` is on
`PATH`. Explicit `OCR_ENGINE` settings continue to select the configured
provider.

The report scores only gold-set fields that exist (patient name, admission
date, discharge date, diagnosis, and total billed). The gold-set fixture
contains no independent-verification metadata; manual-baseline values are
OCR-derived and not visually verified. Decision accuracy is against the
evaluation-only labels and the offline deterministic pipeline, which has no
live policy/member lookup. Payable error is unavailable when no payable amount
is produced, and cost per claim is unavailable without provider usage/cost
data. Neither fixture is read by production processing or adjudication.

## Authenticated document ingestion

Submit one or more uploaded documents for an authorized claim with
`POST /api/claims/{claim_id}/documents` using `multipart/form-data`:
optional `network` (`true`, `false`, or omitted when unknown), and one or more
`files` parts. Policy numbers are extracted from labeled document evidence with
source and page provenance; only one unambiguous extracted value is sent to
Starr `GetPolicy`. Missing, conflicting, or unmatched policy evidence requires
Claims Officer review. The route requires an individual authenticated account
and enforces the existing claim-access assignment rules. It returns the same
queued-job response shape used by claim submissions; processing status is
available from the returned `status_url`.

Uploads reuse the existing `DatasetService`, `DocumentProcessor`, OCR adapter,
evidence extractor, and claim worker. File extensions and signatures, byte
size, PDF page count, image dimensions, and filename/path safety are validated
before a job is accepted. Limits use `CLAIMGRAPH_MAX_DOCUMENT_SIZE_BYTES`,
`CLAIMGRAPH_MAX_DOCUMENT_PAGES`, `CLAIMGRAPH_MAX_IMAGE_PIXELS`, and
`CLAIMGRAPH_ALLOWED_DOCUMENT_EXTENSIONS`. The durable file store defaults to
`data/uploads`; `CLAIMGRAPH_DOCUMENT_UPLOAD_ROOT` can select another location.
That location must be persistent and shared by application instances that
process or recover the same jobs.

To preserve M7's queue-time rules-version pinning, admission-date evidence is
extracted before the durable job is created; the upload response therefore
waits for that existing preflight. The queued job's later classification,
fraud, policy-context, adjudication, and reasoning phases run through the
background worker. Status reports those phases rather than claiming that
preflight extraction is still running.

Each extracted page is classified as `bill`, `discharge_summary`,
`prescription`, `id`, or `other`. Job status and officer review packets retain
the source filename, page number, classification confidence, and extraction
method/confidence. Low-confidence or conflicting classifications remain in
the extracted evidence and are marked for officer review; they are not used to
discard page content. Standard job status also reports progress stage,
completed/total phases, processing attempts, and a safe processing error code.
Transient document-processing failures are retried on the same job for at most
`CLAIMGRAPH_DOCUMENT_PROCESSING_MAX_ATTEMPTS` total attempts (default 3,
maximum 5); validation and other permanent failures remain terminal.
The evaluator hook requires `policy_number` as specified in the client
contract. The value is checked against extracted document evidence; the
authoritative SOAP lookup value is taken from unambiguous, source-backed
document evidence rather than blindly trusting the request field.

Hospital-bill amounts are extracted only from pages classified as bills.
Embedded-PDF and OCR text retain line geometry so table rows can be reconstructed
across columns and pages. Explicit final totals, subtotals, discounts, taxes,
advances, and itemized charges retain source-page provenance and candidate
confidence. Identifiers, dates, phone numbers, and isolated numeric strings are
not treated as monetary evidence. Itemized charges and adjustments are
reconciled arithmetically; missing, low-confidence, conflicting, or
unreconciled amounts require Claims Officer review. The extractor does not
select a total by magnitude or infer one from an unlabeled number.

## Claims queue API

The authenticated frontend claims queue reads `GET /api/claims` with optional
`search`, `status`, `page`, and `page_size` query parameters. The response is
paginated (`items`, `total`, `page`, `page_size`, `total_pages`) and each item
includes the latest `job_id`, claim ID, patient, hospital, verified document
policy number, admission date, current job status, and assigned Claims
Officers. Patient, hospital, policy number, and admission date are returned
only when the latest job contains a single non-conflicting extracted value;
otherwise they are `null`.

Admins can list all claims with persisted jobs. Claims Officers see only claims
assigned to their account. The endpoint returns the latest job per claim and
does not include unsubmitted dataset-index claims. Search covers claim ID,
patient, hospital, policy number, admission date, status, and assigned officer.
It uses the existing job store and identity/access assignments; it does not
create a separate queue or bypass backend authorization.

The Claims Queue links to a claim review workspace. It uses
`GET /api/eval/claims/{job_id}` for processing status and extracted evidence,
`GET /api/eval/claims/{job_id}/review` for the review packet, policy reasoning
and fraud signals, and `GET /api/eval/claims/{job_id}/review/history` for
append-only audit history. Multiple files can be added through the existing
authenticated `POST /api/claims/{claim_id}/documents` endpoint. Source previews
use the authenticated
`GET /api/eval/claims/{job_id}/documents/{filename}` endpoint; it serves only
documents referenced by that job and retains the same claim-access check.

## Starr Health M7 rule-change evaluation

Shipping date: 2026-12-24.

M7 is selected from the extracted admission date and pinned to the job when the
claim is queued. Claims admitted before 2027-01-01 use the existing M6 rules.
Missing or conflicting admission dates are pinned as `unresolved` and require
review rather than receiving a guessed rules version.

Day-care classification is limited to cataract surgery, dialysis,
chemotherapy, lithotripsy, tonsillectomy, and endoscopy. For a supported
procedure, it requires either explicit "day care"/"day-care" wording in the
discharge summary or matching admission and discharge dates. Conflicting or
ambiguous date/wording evidence is classified as unresolved and sent for
officer review. Day care bypasses room-rent caps and proportionate room-rent
deductions; non-payables, waiting periods, cataract sublimits, and co-pay still
apply. M7 adds 15% co-pay for a non-network hospital to the existing product
co-pay, capped at 30% after other deductions. Unknown network status requires
review. Ordinary claim submissions may provide `network: null` when status is
unknown; the evaluator hook retains its required boolean network input.

Officer review packets expose `claim_type`, the persisted `rules_version`,
`network_status`, and `unresolved_reasons`. `claim_type` is internal review
metadata and is not an additional field in the evaluator-facing response
contract.

The table below reports five controlled rule-conformance scenarios, not actual
claims or claim-level ground truth. Scenario amounts are test inputs; the
expected M7 calculations follow the M7 client brief. No gold-set data was used.

| Scenario | M6 (legacy rules) | M7 |
| --- | --- | --- |
| Same-day eligible dialysis, family plan, network | REVIEW; no payable amount | PAYABLE; INR 50,000 |
| Eligible day care with room rent and nursing, family plan, network | REVIEW; no payable amount | PAYABLE; INR 50,000; room cap and proportionate deduction bypassed |
| Family plan, non-network, INR 50,000 remaining | PAYABLE; INR 50,000 | PAYABLE; INR 42,500 |
| Senior plan, non-network, INR 50,000 remaining after INR 10,000 non-payable item | PAYABLE; INR 40,000 | PAYABLE; INR 35,000 (combined 35% capped at 30%) |
| Smart plan, age 61, non-network, INR 50,000 remaining | PAYABLE; INR 45,000 | PAYABLE; INR 37,500 |

Across these five scenarios, M6 returns payable amounts for three and REVIEW
for two; M7 returns payable amounts for all five. These are deterministic
scenario checks only and do not establish OCR accuracy or real-claim
performance. These scenarios cover day care, non-network treatment, and
combined deductions; all six day-care categories and the boundary/recovery
cases are also exercised by `backend/tests/test_starr_m7.py`.

## LLM-assisted policy reasoning

Policy reasoning is disabled by default. To enable the supported
OpenAI-compatible Chat Completions provider, configure
`CLAIMGRAPH_POLICY_REASONING_PROVIDER=openai_compatible`,
`CLAIMGRAPH_POLICY_REASONING_MODEL`, `CLAIMGRAPH_POLICY_REASONING_ENDPOINT`
(the exact full Chat Completions URL), and
`CLAIMGRAPH_POLICY_REASONING_API_KEY`. Set
`CLAIMGRAPH_POLICY_REASONING_TIMEOUT_SECONDS` to adjust the request timeout
(default 20 seconds). The API key is sent only in the Authorization header and
is not included in logs or persisted reasoning results. Production endpoints
must use HTTPS. Provider calls do not follow redirects.
The configured endpoint must implement the OpenAI-compatible Chat Completions
request/response envelope and JSON mode.

The existing deterministic keyword retriever limits the request to relevant
catalog clauses and question-scoped evidence. The provider must return strict
JSON with reasoning, clause citations, supporting evidence IDs, uncertainty,
and a review recommendation. ClaimGraph validates each clause, exact
quotation, and evidence ID against those retrieved sources. Missing or
conflicting evidence, invalid output/citations, provider errors, or timeouts
produce `NEEDS_REVIEW`. Provider/model identifiers, validated reasoning,
citations, uncertainty, and safe failure codes are stored with the durable
`ClaimJobResult`, exposed in the officer review packet, and copied into the
append-only officer audit entry when a decision is recorded. No structured
response contains a payable amount or financial decision; model output is not
an input to deterministic financial calculations. Tests use mocked
providers/transports only.

Policy product resolution prefers a verified Core `GetPolicy` result. If Core
does not provide a recognized product, an explicit supported product name in
the processed policy/member documents can supply the product context. Extracted
product candidates retain filename, page, extraction method, and confidence
provenance in the review packet. Missing, conflicting, or ambiguous product
evidence remains in officer review and is not guessed.

## Test-hook API

The test-hook response contract is enabled only with
`CLAIMGRAPH_TEST_HOOK_ENABLED=true`. `POST /api/eval/claims` accepts the
client-specified JSON fields `claim_id` (string), `policy_number` (string),
`files` (array of file URLs), and `network` (boolean). Submission returns HTTP
`202` with `status_url`. The evaluator must poll the exact URL returned by that
response; clients must not construct or assume a separate status path.

The status response contains `status` (`queued`, `processing`, `ready`, or
`failed`) and `result`. When available, `result` contains `decision`,
`payable_amount`, `fields`, and `fraud_flags`. It does not add internal
`claim_type` metadata to the evaluator-facing contract.

When enabled, test-hook submission and claim-status routes are unauthenticated
for evaluator compatibility. This flag is off by default. If enabled in the
evaluator deployment, restrict access at the deployment/network layer and
protect the associated claim data. Keep the flag enabled for the evaluator
window when required by the client contract, then disable it when that window
ends.

## Starr Health Core v1 SOAP

The optional Core v1 client uses SOAP 1.1 at an explicitly configured endpoint.
Set `CLAIMGRAPH_STARR_SOAP_BASE_URL`, `CLAIMGRAPH_STARR_SOAP_ENDPOINT_PATH`
(default `/core`), `CLAIMGRAPH_STARR_SOAP_USERNAME`,
`CLAIMGRAPH_STARR_SOAP_PASSWORD`, and `CLAIMGRAPH_STARR_SOAP_ACTIONS`. The
action setting is a JSON object with exact `Login`, `GetPolicy`,
`SubmitClaimDecision`, and `GetClaimStatus` keys. An empty action value
explicitly omits the SOAPAction header. No SOAPAction URI is assumed or guessed;
use exact sandbox-assigned values when the contract supplies them. The older
`CLAIMGRAPH_STARR_SOAP_ENDPOINT` setting remains supported as an exact
endpoint-URL setting; use the new base URL and path settings for prefix-aware
endpoint construction.

If the base URL includes a path prefix, the configured endpoint path is
appended to it (`https://host/sandbox` plus `/core` becomes
`https://host/sandbox/core`). Timeout and retry/session behavior can be
controlled with `CLAIMGRAPH_STARR_SOAP_TIMEOUT_SECONDS`,
`CLAIMGRAPH_STARR_SOAP_RETRY_ATTEMPTS`,
`CLAIMGRAPH_STARR_SOAP_RETRY_BASE_DELAY_SECONDS`,
`CLAIMGRAPH_STARR_SOAP_RETRY_MAX_DELAY_SECONDS`,
`CLAIMGRAPH_STARR_SOAP_SESSION_MAX_AGE_SECONDS`, and
`CLAIMGRAPH_STARR_SOAP_SESSION_MAX_CALLS`.

The current response parser expects the SOAP body to contain an operation-specific
`<OperationResponse>` wrapper. `GetPolicyResponse` may contain a nested
`<Policy>` element, which the parser flattens. Wrapper names can be overridden
with the JSON setting `CLAIMGRAPH_STARR_SOAP_RESPONSE_WRAPPERS`. The request uses
the Core v1 namespace for operation and parameter elements. Nullable values are
sent as empty elements.

Policy lookup maps only recognized plan labels and the fields returned by
`GetPolicy`. The contract does not return remaining annual limit or continuity
confirmation, so those values stay unavailable and deterministic adjudication
continues to require review when they are needed. Unknown plan labels are not
coerced to a product. Officer decisions are first
appended to the existing audit history in the same PostgreSQL transaction that
creates their durable `core_decision_submissions` outbox entry, then processed
by the background worker.
Each outbox row stores one RequestId before network submission; retries and
recovery reuse it. A non-empty Core reference number is treated as evidence
that a submission was accepted. After an ambiguous result, the worker queries
`GetClaimStatus`; an empty reference number is treated as not recorded and
allows a retry with the same RequestId. Confirm this interpretation with
Starr's sandbox contract. Requests requiring approval/partial payment without a
deterministic payable amount are persisted as blocked rather than assigned a
fabricated amount. Outbound SOAP delivery is disabled when no SOAP endpoint is
configured; local officer audit remains available in that mode.

## AI usage log

- **OCR:** The configured OCR adapter recognizes text in scanned pages. The
  document processor also reads embedded PDF text. Evidence candidates retain
  source file, page, extraction method, and available confidence. OCR is not a
  policy decision-maker; low-confidence and conflicting evidence remains
  visible for review.
- **LLM policy reasoning:** When explicitly enabled, the configured
  OpenAI-compatible Chat Completions provider receives retrieved policy
  clauses and question-scoped evidence. Its structured response is validated
  against those sources. Invalid citations, provider failures, and uncertain
  evidence require review. The LLM does not calculate payable amounts or set
  the deterministic decision.
- **Financial decision:** Deterministic ClaimGraph rules remain authoritative
  for payable calculations and the automated adjudication outcome. A Claims
  Officer supplies any final human decision.

## Contract and compatibility reference

The repository includes the claim-pack description in `data/README.md` and
regression tests, but no standalone HTTP client brief or Starr WSDL. The
evaluator contract below is checked against the exact-request/response
assertions in `backend/tests/test_api.py`; SOAP operation names and fields are
checked in `backend/tests/test_starr_soap.py`. SOAPAction values remain
deployment configuration and must come from the assigned Core contract;
ClaimGraph does not invent them.

### Evaluator contract

With `CLAIMGRAPH_TEST_HOOK_ENABLED=true`, `POST /api/eval/claims` accepts the
client-specified JSON fields:

- `claim_id`: required string.
- `policy_number`: required string.
- `files`: required array of document URLs (strings).
- `network`: required boolean.

The hook rejects missing required fields and invalid types. Ordinary
authenticated claim submissions may support an unknown network status, but the
evaluator hook requires a boolean.

The enabled hook returns HTTP `202` with exactly `status_url` (string). The
evaluator polls that returned URL. The status response contains:

- `status`: `queued`, `processing`, `ready`, or `failed`.
- `result`: `null` until a result is available, otherwise the result object.

The result contains exactly `decision`, `payable_amount`, `fields`, and
`fraud_flags`. `decision` is one of `approve`, `partial`, `reject`, or `query`;
`payable_amount` is a JSON number or `null`; `fields` contains exactly
`patient_name`, `admission_date`, `discharge_date`, `diagnosis`, and
`total_billed` (the first four are string or `null`, and `total_billed` is a
number or `null`); `fraud_flags` contains only `duplicate_bill`,
`impossible_dates`, `total_mismatch`, or `name_age_mismatch`. Internal
`claim_type` is not part of this external response schema.

When the hook is disabled (the default), the same POST route requires an
authenticated, authorized user and returns the ordinary `job_id`, `status`,
and `status_url` response. The unauthenticated claim-ID status route is only
registered when the hook is enabled. Ordinary job status and review endpoints
remain authenticated.

### Starr Core operation names

The configured SOAP operation keys are case-sensitive:

| Operation | Request elements | Parsed response elements |
| --- | --- | --- |
| `Login` | `Username`, `Password` | required `SessionToken` |
| `GetPolicy` | `SessionToken`, `PolicyNumber` | required `PolicyNumber`; optional `Plan`, `MemberName`, `Age`, `Gender`, `DateOfBirth`, `SumInsured`, `FirstPolicyStartDate` |
| `SubmitClaimDecision` | `SessionToken`, `ClaimId`, `Decision`, `PayableAmount`, `Remarks`, `RequestId` | required `Status`; optional `ReferenceNumber` |
| `GetClaimStatus` | `SessionToken`, `ClaimId` | required `Status`; optional `ReferenceNumber`, `PayableAmount` |

Requests use SOAP 1.1 and the Core v1 namespace. The operation `Decision`
element uses uppercase `APPROVE`, `PARTIAL`, `REJECT`, or `QUERY`. Core status
values are returned as strings; no closed status enum is asserted by this
client. The SOAPAction URI, endpoint, credentials, and any contract-specific
response wrappers must be supplied through configuration.

### HTTP API inventory

Success response fields below are the root fields of the typed response;
nested objects use the Pydantic schemas in `backend/app/`.

| Method and path | Request | Success response |
| --- | --- | --- |
| `GET /health` | — | `200`: `status` |
| `POST /api/auth/bootstrap-admin` (local development only) | `username`, `password` | `201`: `user_id`, `username`, `role`, `is_active`, `created_at` |
| `POST /api/auth/login` | `username`, `password` | `200`: `access_token`, `token_type`, `expires_in` |
| `GET /api/auth/me` | Bearer token | `200`: `user_id`, `username`, `role`, `is_active`, `created_at` |
| `POST /api/auth/logout` | Bearer token | `204`: no body |
| `GET /api/admin/users` | Admin | `200`: list of `user_id`, `username`, `role`, `is_active`, `created_at` |
| `POST /api/admin/users` | `username`, `password`, `role` | `201`: `user_id`, `username`, `role`, `is_active`, `created_at` |
| `PATCH /api/admin/users/{user_id}` | optional `role`, `is_active` (at least one) | `200`: `user_id`, `username`, `role`, `is_active`, `created_at` |
| `POST /api/admin/users/{user_id}/password` | `password` | `204`: no body |
| `GET /api/admin/users/{user_id}/claim-access` | Admin | `200`: list of `user_id`, `claim_id`, `authorized_by`, `created_at` |
| `POST /api/admin/users/{user_id}/claim-access` | `claim_id` | `204`: no body |
| `DELETE /api/admin/users/{user_id}/claim-access/{claim_id}` | Admin | `204`: no body |
| `GET /api/policies` | Authenticated user | `200`: policy catalog and rules versions |
| `POST /api/eval/claims` | Evaluator or authorized claim request; see above | `202`: hook `status_url`, or ordinary `job_id`, `status`, `status_url` |
| `GET /api/eval/claims/{claim_id}/status` | Test hook enabled | `200`: `status`, `result` |
| `GET /api/claims` | optional `search`, `status`, `page`, `page_size` | `200`: `items`, `total`, `page`, `page_size`, `total_pages` |
| `POST /api/admin/claims/registration/preview` | multipart `files` | `200`: `policy_numbers`, `patient_names`, `hospital_names`, `admission_dates`, `discharge_dates`, `document_issues` |
| `POST /api/admin/claims/registration` | multipart `files`, optional `patient_name` | `202`: `claim_id`, `job_id`, `status`, `status_url` |
| `GET /api/reviews` | optional `search`, `status`, `page`, `page_size` | `200`: paginated `job_id`, `claim_id`, `patient_name`, `hospital_name`, `review_status`, `assigned_officers`, `submitted_at` items |
| `GET /api/analytics` | optional `start_date`, `end_date`, `product` | `200`: `start_date`, `end_date`, `product`, `product_options`, `total_claims`, `unclassified_product_claims`, `pending_reviews`, `decision_breakdown`, `processing_turnaround_seconds`, `processing_turnaround_sample_size`, `queue_aging`, `fraud_claim_count`, `fraud_signal_count`, `fraud_signal_breakdown`, `review_signal_claim_count`, `review_signal_breakdown` |
| `POST /api/claims/{claim_id}/documents` | multipart `files`, optional `network` | `202`: `job_id`, `status`, `status_url` |
| `GET /api/eval/claims/{job_id}` | Bearer token with claim access | `200`: `job_id`, `status`, `evidence`, `fraud_signals`, `claim_type`, `page_classifications`, `processing_error`, `attempt_count`, `progress_stage`, `progress_completed`, `progress_total` (unset result fields may be omitted) |
| `GET /api/eval/claims/{job_id}/documents/{filename}` | Bearer token with claim access | `200`: inline PDF/JPEG bytes; only a referenced file is served |
| `GET /api/claims/{claim_id}/core-submissions` | Bearer token with claim access | `200`: list of `submission_id`, `status`, `attempt_count`, `core_reference_number`, `last_error`, `created_at`, `updated_at` |
| `GET /api/eval/claims/{job_id}/review` | Bearer token with claim access | `200`: `claim_id`, `evidence`, `evidence_provenance`, `conflicts`, `fraud_signals`, `adjudication`, `automated_recommendation`, `adjudication_explanations`, `policy_reasoning`, `claim_type`, `rules_version`, `network_status`, `unresolved_reasons`, `page_classifications` |
| `POST /api/eval/claims/{job_id}/review` | Bearer token with claim access; `claim_id`, `decision`, optional `reason` | `201`: `record_id`, `claim_id`, `reviewer_id`, `timestamp`, `decision`, `reason`, `automated_recommendation`, `overrides_automated_recommendation`, `policy_reasoning` |
| `GET /api/eval/claims/{job_id}/review/history` | Bearer token with claim access | `200`: list of `record_id`, `claim_id`, `reviewer_id`, `timestamp`, `decision`, `reason`, `automated_recommendation`, `overrides_automated_recommendation`, `policy_reasoning` |
| `GET /api/admin/audit-events` | Admin; optional `search`, `claim_id`, `reviewer`, `action`, `start_date`, `end_date`, `page`, `page_size` | `200`: `items`, `total`, `page`, `page_size`, `total_pages` |

Job states are `queued`, `processing`, `ready`, and `failed`. Review queue
states are `awaiting_review`, `reviewed`, `queued`, `processing`, and `failed`.
Rules versions are `m6`, `m7`, and `unresolved`. Core outbox states are
`queued`, `processing`, `submitted`, `failed`, and `blocked`.

Except for `/health`, login, the local-development-only bootstrap route, and
evaluator submission/status routes when the test hook is enabled, endpoints
require a bearer token. Admin routes require the Admin role. Claim-scoped
routes enforce the current claim-access rules.
