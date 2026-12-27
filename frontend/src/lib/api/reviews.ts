import { apiRequest } from "@/lib/api/client";

export type ReviewQueueStatus =
  | "awaiting_review"
  | "reviewed"
  | "queued"
  | "processing"
  | "failed";

export interface ReviewQueueItem {
  job_id: string;
  claim_id: string;
  patient_name: string | null;
  hospital_name: string | null;
  review_status: ReviewQueueStatus;
  assigned_officers: string[];
  submitted_at: string;
}

export interface ReviewQueueResponse {
  items: ReviewQueueItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface ReviewQueueQuery {
  search: string;
  status: ReviewQueueStatus | null;
  page: number;
  pageSize: number;
  signal?: AbortSignal;
}

export function listReviews(
  query: ReviewQueueQuery,
): Promise<ReviewQueueResponse> {
  const parameters = new URLSearchParams({
    page: String(query.page),
    page_size: String(query.pageSize),
  });
  if (query.search) parameters.set("search", query.search);
  if (query.status) parameters.set("status", query.status);

  return apiRequest<ReviewQueueResponse>(
    `/api/reviews?${parameters.toString()}`,
    { signal: query.signal },
  );
}
