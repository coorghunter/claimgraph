import { apiRequest, apiRequestBlob } from "@/lib/api/client";
import type { ClaimStatus } from "@/lib/api/claims";

export type ExtractionMethod = "pdf_text" | "ocr";

export interface EvidenceCandidate {
  field_name: string;
  extracted_value: string;
  normalized_value: string;
  original_text: string;
  supporting_text: string;
  source_filename: string;
  page_number: number;
  extraction_method: ExtractionMethod;
  confidence: number | null;
  candidate_confidence: number | null;
}

export interface BillLineItemEvidence {
  description: string;
  amount: string | number;
  original_text: string;
  supporting_text: string;
  source_filename: string;
  page_number: number;
  extraction_method: ExtractionMethod;
  confidence: number | null;
  candidate_confidence: number | null;
}

export interface FinancialValidation {
  line_item_sum: string | number;
  total_billed: string | number;
  difference: string | number;
  has_discrepancy: boolean;
  total_source_filename: string;
  total_page_number: number;
  reconciliation_basis: string;
  calculated_total: string | number | null;
}

export interface ExtractedEvidence {
  claim_id: string;
  patient_names: EvidenceCandidate[] | null;
  patient_ages?: EvidenceCandidate[] | null;
  hospital_names: EvidenceCandidate[] | null;
  admission_dates: EvidenceCandidate[] | null;
  discharge_dates: EvidenceCandidate[] | null;
  diagnoses: EvidenceCandidate[] | null;
  doctor_names: EvidenceCandidate[] | null;
  bill_line_items: BillLineItemEvidence[] | null;
  total_billed: EvidenceCandidate[] | null;
  bill_subtotals: EvidenceCandidate[] | null;
  bill_discounts: EvidenceCandidate[] | null;
  bill_taxes: EvidenceCandidate[] | null;
  bill_advances: EvidenceCandidate[] | null;
  invoice_numbers: EvidenceCandidate[] | null;
  policy_products: EvidenceCandidate[] | null;
  conflicting_fields: string[];
  financial_validations: FinancialValidation[];
  bill_review_required: boolean;
  bill_review_reasons: string[];
  bill_amount_confidence: number | null;
}

export interface PageClassification {
  source_filename: string;
  page_number: number;
  document_type: "bill" | "discharge_summary" | "prescription" | "id" | "other";
  classification_confidence: number;
  extraction_method: ExtractionMethod;
  extraction_confidence: number | null;
  uncertain: boolean;
  review_reason: string | null;
}

export interface FraudSignal {
  signal_type: string;
  severity: "low" | "medium" | "high";
  classification: "confirmed_inconsistency" | "possible_anomaly";
  reason: string;
  supporting_evidence: {
    source_filename: string;
    claim_id: string;
    field_name: string | null;
    page_number: number | null;
    extraction_method: ExtractionMethod | null;
    confidence: number | null;
    document_sha256: string | null;
  }[];
}

export interface FraudSignalReport {
  claim_id: string;
  signals: FraudSignal[];
}

export interface ClaimStatusResponse {
  job_id: string;
  status: ClaimStatus;
  evidence: ExtractedEvidence | null;
  fraud_signals: FraudSignalReport | null;
  claim_type: string | null;
  page_classifications: PageClassification[];
  processing_error: string | null;
  attempt_count: number;
  progress_stage: string;
  progress_completed: number;
  progress_total: number;
}

export interface PolicyReasoningResult {
  status: "answered" | "needs_review";
  reasoning: string | null;
  citations: {
    clause_id: string;
    product_name: string;
    source_document: string;
    source_page: number;
    policy_fact: string;
    quotation: string;
    model_interpretation: string;
    supporting_evidence: {
      evidence_id: string;
      claim_id: string;
      field_name: string;
      value: string;
      source_filename: string;
      source_page: number;
      quotation: string;
      extraction_method: string;
      confidence: number | null;
    }[];
  }[];
  review_reasons: string[];
  provider_name: string | null;
  model_name: string | null;
  uncertainty: string | null;
  review_recommended: boolean;
  failure_code: string | null;
  diagnostic_code: string | null;
  http_status: number | null;
}

export interface ClaimReviewPacket {
  claim_id: string;
  evidence: ExtractedEvidence;
  evidence_provenance: (
    | EvidenceCandidate
    | BillLineItemEvidence
    | FinancialValidation
  )[];
  conflicts: string[];
  fraud_signals: FraudSignalReport;
  adjudication: {
    decision: string;
    adjudication_result: {
      payable_amount: string | number | null;
      deductions: {
        amount: string | number;
        reason: string;
        clause_reference: string;
      }[];
      explanations: string[];
      review_reasons: string[];
      fraud_flags: string[];
    } | null;
    review_reasons: string[];
  };
  automated_recommendation: string;
  adjudication_explanations: string[];
  policy_reasoning: PolicyReasoningResult[];
  claim_type: string;
  rules_version: string;
  network_status: boolean | null;
  unresolved_reasons: string[];
  page_classifications: PageClassification[];
}

export interface ReviewAuditRecord {
  record_id: string;
  claim_id: string;
  reviewer_id: string;
  timestamp: string;
  decision: string;
  reason: string | null;
  automated_recommendation: string;
  overrides_automated_recommendation: boolean;
  policy_reasoning: PolicyReasoningResult[];
}

export type OfficerDecision = "approve" | "partial" | "reject" | "query";

export interface ClaimSubmissionResponse {
  job_id: string;
  status: ClaimStatus;
  status_url: string;
}

export function submitOfficerDecision(
  jobId: string,
  submission: {
    claim_id: string;
    decision: OfficerDecision;
    reason: string | null;
  },
): Promise<ReviewAuditRecord> {
  return apiRequest(
    `/api/eval/claims/${encodeURIComponent(jobId)}/review`,
    { method: "POST", body: JSON.stringify(submission) },
  );
}

export function getClaimStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<ClaimStatusResponse> {
  return apiRequest(`/api/eval/claims/${encodeURIComponent(jobId)}`, {
    signal,
  });
}

export function getClaimReviewPacket(
  jobId: string,
  signal?: AbortSignal,
): Promise<ClaimReviewPacket> {
  return apiRequest(
    `/api/eval/claims/${encodeURIComponent(jobId)}/review`,
    { signal },
  );
}

export function getClaimReviewHistory(
  jobId: string,
  signal?: AbortSignal,
): Promise<ReviewAuditRecord[]> {
  return apiRequest(
    `/api/eval/claims/${encodeURIComponent(jobId)}/review/history`,
    { signal },
  );
}

export function uploadClaimDocuments(
  claimId: string,
  files: File[],
  network: boolean | null,
): Promise<ClaimSubmissionResponse> {
  const form = new FormData();
  if (network !== null) form.set("network", String(network));
  for (const file of files) form.append("files", file);

  return apiRequest(
    `/api/claims/${encodeURIComponent(claimId)}/documents`,
    { method: "POST", body: form },
  );
}

export function getClaimDocument(
  jobId: string,
  filename: string,
  signal?: AbortSignal,
): Promise<Blob> {
  return apiRequestBlob(
    `/api/eval/claims/${encodeURIComponent(jobId)}/documents/${encodeURIComponent(filename)}`,
    { signal },
  );
}
