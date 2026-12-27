import { apiRequest, apiUpload } from "@/lib/api/client";
import type { ClaimStatus } from "@/lib/api/claims";

export interface RegistrationFieldCandidate {
  value: string;
  original_text: string;
  supporting_text: string;
  source_filename: string;
  page_number: number;
  extraction_method: "pdf_text" | "ocr";
  confidence: number | null;
}

export interface RegistrationDocumentIssue {
  source_filename: string;
  page_number: number | null;
  error_type: string;
}

export interface ClaimRegistrationPreview {
  policy_numbers: RegistrationFieldCandidate[];
  patient_names: RegistrationFieldCandidate[];
  hospital_names: RegistrationFieldCandidate[];
  admission_dates: RegistrationFieldCandidate[];
  discharge_dates: RegistrationFieldCandidate[];
  document_issues: RegistrationDocumentIssue[];
}

export interface ClaimRegistrationResponse {
  claim_id: string;
  job_id: string;
  status: ClaimStatus;
  status_url: string;
}

export function previewClaimRegistration(
  files: File[],
): Promise<ClaimRegistrationPreview> {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  return apiRequest<ClaimRegistrationPreview>(
    "/api/admin/claims/registration/preview",
    { method: "POST", body: formData },
  );
}

export function registerClaim(
  files: File[],
  metadata: { patientName: string },
  onProgress: (percentage: number) => void,
): Promise<ClaimRegistrationResponse> {
  const formData = new FormData();
  formData.append("patient_name", metadata.patientName);
  for (const file of files) {
    formData.append("files", file);
  }
  return apiUpload<ClaimRegistrationResponse>(
    "/api/admin/claims/registration",
    formData,
    onProgress,
  );
}
