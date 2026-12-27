import { apiRequest } from "@/lib/api/client";

export type ClaimStatus = "queued" | "processing" | "ready" | "failed";

export interface ClaimsQueueItem {
  job_id: string;
  claim_id: string;
  patient_name: string | null;
  hospital_name: string | null;
  policy_number: string | null;
  admission_date: string | null;
  status: ClaimStatus;
  assigned_officers: string[];
}

export interface ClaimsQueueResponse {
  items: ClaimsQueueItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface ClaimsQueueQuery {
  search: string;
  status: ClaimStatus | null;
  page: number;
  pageSize: number;
  signal?: AbortSignal;
}

export function listClaims(
  query: ClaimsQueueQuery,
): Promise<ClaimsQueueResponse> {
  const parameters = new URLSearchParams({
    page: String(query.page),
    page_size: String(query.pageSize),
  });
  if (query.search) parameters.set("search", query.search);
  if (query.status) parameters.set("status", query.status);

  return apiRequest<ClaimsQueueResponse>(
    `/api/claims?${parameters.toString()}`,
    { signal: query.signal },
  );
}
