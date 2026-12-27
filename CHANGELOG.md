# Changelog

## 2026-12-24

- Added configurable OpenAI-compatible policy reasoning using only retrieved
  policy clauses and question-scoped evidence, with strict structured output
  and citation validation.
- Persisted provider/model metadata, uncertainty, reasoning, citations, and
  safe failure codes in job results and append-only officer decision audit
  snapshots. Missing/conflicting evidence, invalid output, provider errors,
  and timeouts now require review; adjudication remains the sole financial
  authority.
- Added admission-date selection and durable queue-time pinning for Starr
  Health M7 rules.
- Classified all six supported day-care procedure categories from discharge
  summary wording or same-date admission/discharge evidence; conflicting or
  ambiguous classification evidence now requires officer review.
- Applied M7 day-care room-rent/proportionate-deduction exemptions while
  retaining non-payables, waiting periods, cataract sublimits, and co-pay.
- Added the non-network 15% co-pay after other deductions, combined with
  product co-pay and capped at 30%; unknown network status requires review.
- Exposed claim type, persisted rules version, network status, and unresolved
  reasons in officer review packets. Added regression coverage for all six
  procedures, date-boundary/version persistence, co-pay combinations, and
  ambiguous evidence.
- Preserved the evaluator response contract and its sole `claim_type` result
  addition. Documented five controlled M6/M7 conformance scenarios; these are
  not real-claim ground truth, and no evaluation-only gold set was used.
