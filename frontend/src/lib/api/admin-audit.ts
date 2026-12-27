import { apiRequest } from "@/lib/api/client";

export type AuditAction = "approve" | "partial" | "reject" | "query" | "override";

export interface GlobalAuditEvent {
  record_id: string;
  claim_id: string;
  reviewer_id: string;
  timestamp: string;
  decision: "approve" | "partial" | "reject" | "query";
  reason: string | null;
  automated_recommendation: "approve" | "partial" | "reject" | "query";
  overrides_automated_recommendation: boolean;
}

export interface GlobalAuditResponse {
  items: GlobalAuditEvent[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface GlobalAuditQuery {
  search: string;
  claimId: string;
  reviewer: string;
  action: AuditAction | null;
  startDate: string;
  endDate: string;
  page: number;
  pageSize: number;
  signal?: AbortSignal;
}

export function listGlobalAuditEvents(
  query: GlobalAuditQuery,
): Promise<GlobalAuditResponse> {
  const parameters = new URLSearchParams({
    page: String(query.page),
    page_size: String(query.pageSize),
  });
  if (query.search) parameters.set("search", query.search);
  if (query.claimId) parameters.set("claim_id", query.claimId);
  if (query.reviewer) parameters.set("reviewer", query.reviewer);
  if (query.action) parameters.set("action", query.action);
  if (query.startDate) parameters.set("start_date", query.startDate);
  if (query.endDate) parameters.set("end_date", query.endDate);
  return apiRequest<GlobalAuditResponse>(
    `/api/admin/audit-events?${parameters.toString()}`,
    { signal: query.signal },
  );
}
