import { apiRequest } from "@/lib/api/client";

export type PolicyJsonValue =
  | string
  | number
  | boolean
  | null
  | PolicyJsonValue[]
  | { [key: string]: PolicyJsonValue };

export interface PolicyCatalogRule {
  source_document: string;
  product_name: string;
  clause_number: string;
  section_heading: string | null;
  clause_heading: string | null;
  pdf_page: number;
  source_wording: string;
  interpretation: Record<string, PolicyJsonValue>;
  extraction_method: string;
  uncertainty_or_missing_information: string | null;
}

export interface PolicyProduct {
  product_name: string;
  source_document: string;
  insurer: string;
  irdai_registration_number_as_printed: string | null;
  uin_as_printed: string | null;
  pdf_page_count: number;
  rules: PolicyCatalogRule[];
}

export interface PolicyRulesVersion {
  version: "m6" | "m7" | "unresolved";
  admission_date_before?: string;
  admission_date_on_or_after?: string;
  condition?: string;
}

export interface PolicyCatalogResponse {
  catalog_title: string;
  catalog_version: number;
  extraction_method: string;
  policies: PolicyProduct[];
  rules_versions: PolicyRulesVersion[];
}

export function getPolicyCatalog(
  signal?: AbortSignal,
): Promise<PolicyCatalogResponse> {
  return apiRequest<PolicyCatalogResponse>("/api/policies", { signal });
}
