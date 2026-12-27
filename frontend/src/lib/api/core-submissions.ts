import { apiRequest } from "@/lib/api/client";

export interface CoreSubmissionStatus {
  submission_id: string;
  status: string;
  attempt_count: number;
  core_reference_number: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export function getCoreSubmissions(
  claimId: string,
  signal?: AbortSignal,
): Promise<CoreSubmissionStatus[]> {
  return apiRequest(
    `/api/claims/${encodeURIComponent(claimId)}/core-submissions`,
    { signal },
  );
}
