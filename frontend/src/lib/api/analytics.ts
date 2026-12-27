import { apiRequest } from "@/lib/api/client";

export type AnalyticsProduct =
  | "senior_care"
  | "family_floater"
  | "smart_health";

export interface AnalyticsFraudSignalCount {
  signal_type: string;
  count: number;
  severity_counts: Record<string, number>;
}

export interface AnalyticsReviewReasonCount {
  reason: string;
  claim_count: number;
}

export interface ClaimsAnalyticsResponse {
  start_date: string | null;
  end_date: string | null;
  product: AnalyticsProduct | null;
  product_options: AnalyticsProduct[];
  total_claims: number;
  unclassified_product_claims: number;
  pending_reviews: number;
  decision_breakdown: Record<string, number>;
  processing_turnaround_seconds: number | null;
  processing_turnaround_sample_size: number;
  queue_aging: Record<string, number>;
  fraud_claim_count: number;
  fraud_signal_count: number;
  fraud_signal_breakdown: AnalyticsFraudSignalCount[];
  review_signal_claim_count: number;
  review_signal_breakdown: AnalyticsReviewReasonCount[];
}

export interface ClaimsAnalyticsQuery {
  startDate: string;
  endDate: string;
  product: AnalyticsProduct | null;
  signal?: AbortSignal;
}

export function getClaimsAnalytics(
  query: ClaimsAnalyticsQuery,
): Promise<ClaimsAnalyticsResponse> {
  const parameters = new URLSearchParams({
    start_date: query.startDate,
    end_date: query.endDate,
  });
  if (query.product) parameters.set("product", query.product);
  return apiRequest<ClaimsAnalyticsResponse>(
    `/api/analytics?${parameters.toString()}`,
    { signal: query.signal },
  );
}
