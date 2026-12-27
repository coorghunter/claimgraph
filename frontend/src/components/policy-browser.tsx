"use client";

import {
  AlertCircle,
  BookOpenText,
  CalendarDays,
  FileSearch,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ApiError } from "@/lib/api/client";
import {
  getPolicyCatalog,
  type PolicyCatalogResponse,
  type PolicyCatalogRule,
  type PolicyJsonValue,
  type PolicyProduct,
} from "@/lib/api/policies";

export function PolicyBrowser() {
  const [requestState, setRequestState] = useState<
    | {
        version: number;
        status: "ready";
        catalog: PolicyCatalogResponse;
      }
    | { version: number; status: "error"; error: unknown }
    | null
  >(null);
  const [reloadVersion, setReloadVersion] = useState(0);
  const [selectedProduct, setSelectedProduct] = useState("all");
  const [search, setSearch] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void getPolicyCatalog(controller.signal)
      .then((response) => {
        if (!controller.signal.aborted) {
          setRequestState({
            version: reloadVersion,
            status: "ready",
            catalog: response,
          });
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setRequestState({
            version: reloadVersion,
            status: "error",
            error: failure,
          });
        }
      });
    return () => controller.abort();
  }, [reloadVersion]);

  const currentRequest =
    requestState?.version === reloadVersion ? requestState : null;
  const catalog =
    currentRequest?.status === "ready" ? currentRequest.catalog : null;
  const error =
    currentRequest?.status === "error" ? currentRequest.error : null;

  const visibleProducts = useMemo(() => {
    if (!catalog) return [];
    const normalizedSearch = search.trim().toLocaleLowerCase();
    return catalog.policies
      .filter(
        (product) =>
          selectedProduct === "all" ||
          product.product_name === selectedProduct,
      )
      .map((product) => ({
        ...product,
        rules: product.rules.filter((rule) =>
          matchesPolicyRule(rule, normalizedSearch),
        ),
      }))
      .filter((product) => product.rules.length > 0);
  }, [catalog, search, selectedProduct]);

  const loading = currentRequest === null;
  const needsLogin = error instanceof ApiError && error.status === 401;
  const forbidden = error instanceof ApiError && error.status === 403;
  const errorMessage =
    error instanceof ApiError
      ? error.message
      : "The policy catalog could not be loaded.";

  return (
    <div className="space-y-6">
      <header className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Read-only reference
            </span>
            <span className="text-[11px] text-muted">
              Source-grounded policy wording
            </span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            Policy management
          </h2>
          <p className="mt-1 text-sm text-muted">
            Browse products and cited policy clauses. Policy terms are not
            editable here.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setReloadVersion((version) => version + 1)}
          disabled={loading}
          className="inline-flex h-10 w-fit items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          Refresh catalog
        </button>
      </header>

      {error ? (
        <section className="flex min-h-[300px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center">
          <span className="flex size-11 items-center justify-center rounded-full bg-[#fff0f0] text-[#bc5158]">
            <AlertCircle size={20} />
          </span>
          <h3 className="mt-4 text-sm font-semibold text-ink">
            {needsLogin
              ? "Sign in to browse policy documents"
              : forbidden
                ? "Policy catalog access is restricted"
                : "Policy catalog unavailable"}
          </h3>
          <p className="mt-2 max-w-md text-xs leading-5 text-muted">
            {needsLogin
              ? "Your session is missing or expired. Sign in with your Claims Officer or Admin account."
              : forbidden
                ? "This account is not authorized to view the policy catalog."
                : errorMessage}
          </p>
          {needsLogin ? (
            <Link
              href="/login"
              className="mt-5 inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
            >
              Sign in
            </Link>
          ) : !forbidden ? (
            <button
              type="button"
              onClick={() => setReloadVersion((version) => version + 1)}
              className="mt-5 inline-flex h-9 items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 hover:bg-slate-50"
            >
              <RefreshCw size={13} />
              Try again
            </button>
          ) : null}
        </section>
      ) : loading ? (
        <CatalogLoading />
      ) : catalog ? (
        <>
          <RulesVersionPanel catalog={catalog} />

          <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
            <div className="space-y-4 border-b border-line px-5 py-5 sm:px-6">
              <div className="flex flex-col justify-between gap-3 lg:flex-row lg:items-center">
                <div>
                  <h3 className="text-sm font-semibold text-ink">
                    Policy products
                  </h3>
                  <p className="mt-1 text-[11px] text-muted">
                    {catalog.catalog_title} · catalog v{catalog.catalog_version}
                  </p>
                </div>
                <label className="flex h-10 w-full items-center gap-2 rounded-lg border border-line bg-[#f9fafc] px-3 text-muted transition focus-within:border-teal/50 focus-within:bg-white lg:max-w-[390px]">
                  <Search size={16} />
                  <input
                    aria-label="Search policy clauses"
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                    placeholder="Search clauses, wording, limits, exclusions..."
                    className="min-w-0 flex-1 bg-transparent text-xs text-ink outline-none placeholder:text-muted"
                  />
                  {search ? (
                    <button
                      type="button"
                      aria-label="Clear clause search"
                      onClick={() => setSearch("")}
                      className="rounded p-1 text-slate-400 hover:bg-slate-200/70 hover:text-ink"
                    >
                      <X size={14} />
                    </button>
                  ) : null}
                </label>
              </div>

              <div
                aria-label="Filter by policy product"
                className="flex flex-wrap gap-1.5"
              >
                <ProductFilter
                  label="All products"
                  selected={selectedProduct === "all"}
                  onClick={() => setSelectedProduct("all")}
                />
                {catalog.policies.map((product) => (
                  <ProductFilter
                    key={product.product_name}
                    label={product.product_name}
                    selected={selectedProduct === product.product_name}
                    onClick={() => setSelectedProduct(product.product_name)}
                  />
                ))}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-muted">
                <span>
                  Showing{" "}
                  {visibleProducts.reduce(
                    (total, product) => total + product.rules.length,
                    0,
                  )}{" "}
                  clause
                  {visibleProducts.reduce(
                    (total, product) => total + product.rules.length,
                    0,
                  ) === 1
                    ? ""
                    : "s"}
                </span>
                <span>Extracted by {catalog.extraction_method}</span>
              </div>
            </div>

            {visibleProducts.length === 0 ? (
              <div className="flex min-h-[250px] flex-col items-center justify-center px-6 text-center">
                <FileSearch size={22} className="text-slate-400" />
                <h3 className="mt-3 text-sm font-semibold text-ink">
                  No clauses match this filter
                </h3>
                <p className="mt-1 max-w-md text-xs leading-5 text-muted">
                  Try another product or search term. The catalog does not
                  include invented fallback terms.
                </p>
                {search || selectedProduct !== "all" ? (
                  <button
                    type="button"
                    onClick={() => {
                      setSearch("");
                      setSelectedProduct("all");
                    }}
                    className="mt-3 text-xs font-semibold text-[#168c84] hover:text-[#106d67]"
                  >
                    Clear filters
                  </button>
                ) : null}
              </div>
            ) : (
              <div className="divide-y divide-line">
                {visibleProducts.map((product) => (
                  <ProductSection
                    key={product.product_name}
                    product={product}
                    matchingRuleCount={product.rules.length}
                    totalRuleCount={
                      catalog.policies.find(
                        (candidate) =>
                          candidate.product_name === product.product_name,
                      )?.rules.length ?? product.rules.length
                    }
                    searchActive={search.trim().length > 0}
                  />
                ))}
              </div>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}

function RulesVersionPanel({
  catalog,
}: {
  catalog: PolicyCatalogResponse;
}) {
  return (
    <section className="rounded-xl border border-[#d9e8e7] bg-[#f7fbfa] p-5">
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-white text-[#27857e]">
          <CalendarDays size={17} />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold text-ink">
            Rules-version effective dates
          </h3>
          <p className="mt-1 text-[11px] leading-5 text-muted">
            Version selection follows the existing admission-date rules. These
            dates describe rules-engine versions, not the validity period of an
            insurance contract.
          </p>
          <div className="mt-3 grid gap-2 sm:grid-cols-3">
            {catalog.rules_versions.map((version) => (
              <div
                key={version.version}
                className="rounded-lg border border-[#e1eceb] bg-white px-3 py-2.5"
              >
                <p className="text-[10px] font-bold uppercase tracking-wide text-[#27857e]">
                  {version.version}
                </p>
                <p className="mt-1 text-[11px] leading-5 text-slate-700">
                  {version.admission_date_before
                    ? `Admission before ${formatDate(version.admission_date_before)}`
                    : version.admission_date_on_or_after
                      ? `Admission on or after ${formatDate(version.admission_date_on_or_after)}`
                      : version.condition}
                </p>
              </div>
            ))}
          </div>
          <p className="mt-3 text-[10px] text-muted">
            Contract-level effective dates are not specified in the structured
            catalog.
          </p>
        </div>
      </div>
    </section>
  );
}

function ProductSection({
  product,
  matchingRuleCount,
  totalRuleCount,
  searchActive,
}: {
  product: PolicyProduct;
  matchingRuleCount: number;
  totalRuleCount: number;
  searchActive: boolean;
}) {
  return (
    <div>
      <div className="flex flex-col justify-between gap-3 bg-[#fbfcfd] px-5 py-4 sm:flex-row sm:items-center sm:px-6">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-[#edf8f6] text-[#27857e]">
            <BookOpenText size={16} />
          </span>
          <div>
            <h4 className="text-sm font-semibold text-ink">
              {product.product_name}
            </h4>
            <p className="mt-0.5 text-[10px] text-muted">
              {product.insurer}
              {product.uin_as_printed
                ? ` · UIN ${product.uin_as_printed}`
                : ""}
              {product.irdai_registration_number_as_printed
                ? ` · IRDAI ${product.irdai_registration_number_as_printed}`
                : ""}
            </p>
          </div>
        </div>
        <span className="whitespace-nowrap text-[10px] text-muted">
          {searchActive ? `${matchingRuleCount} of ` : ""}
          {totalRuleCount} clauses
        </span>
      </div>
      <div className="space-y-3 px-4 py-4 sm:px-6">
        {product.rules.map((rule) => (
          <ClauseCard
            key={`${rule.source_document}-${rule.clause_number}-${rule.pdf_page}`}
            rule={rule}
          />
        ))}
      </div>
    </div>
  );
}

function ClauseCard({ rule }: { rule: PolicyCatalogRule }) {
  const ruleType = rule.interpretation.rule_type;
  return (
    <article className="rounded-xl border border-line bg-white p-4 shadow-[0_1px_2px_rgba(16,35,58,0.02)] sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-md bg-slate-100 px-2 py-1 text-[10px] font-bold text-slate-700">
              Clause {rule.clause_number}
            </span>
            {typeof ruleType === "string" ? (
              <span className="rounded-full bg-[#edf8f6] px-2 py-1 text-[9px] font-semibold text-[#177e76]">
                {humanize(ruleType)}
              </span>
            ) : null}
          </div>
          <h5 className="mt-2 text-sm font-semibold text-ink">
            {rule.clause_heading || "Policy clause"}
          </h5>
          {rule.section_heading ? (
            <p className="mt-0.5 text-[10px] text-muted">
              {rule.section_heading}
            </p>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-2 rounded-lg border border-line bg-[#fbfcfd] px-2.5 py-2 text-[10px] font-medium text-slate-600">
          <FileReference filename={rule.source_document} page={rule.pdf_page} />
        </div>
      </div>

      <blockquote className="mt-4 border-l-2 border-[#54aaa1] bg-[#f8fbfb] py-2 pl-3 pr-2 text-xs leading-5 text-slate-700">
        {rule.source_wording}
      </blockquote>

      <details className="mt-3 group">
        <summary className="cursor-pointer list-none text-[11px] font-semibold text-[#177e76] marker:hidden">
          Structured interpretation
          <span className="ml-1 inline-block transition group-open:rotate-180">
            ▾
          </span>
        </summary>
        <div className="mt-2 rounded-lg border border-line bg-[#fbfcfd] p-3">
          <JsonFields value={rule.interpretation} />
        </div>
      </details>

      {rule.uncertainty_or_missing_information ? (
        <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-5 text-amber-900">
          <span className="font-semibold">Uncertainty / missing information: </span>
          {rule.uncertainty_or_missing_information}
        </p>
      ) : null}
      <p className="mt-3 text-[10px] text-muted">
        Extraction: {humanize(rule.extraction_method)}
      </p>
    </article>
  );
}

function FileReference({
  filename,
  page,
}: {
  filename: string;
  page: number;
}) {
  return (
    <span>
      {filename} · PDF p. {page}
    </span>
  );
}

function JsonFields({ value }: { value: Record<string, PolicyJsonValue> }) {
  return (
    <dl className="space-y-2">
      {Object.entries(value).map(([key, child]) => (
        <div
          key={key}
          className="grid gap-1 border-b border-slate-100 pb-2 last:border-0 last:pb-0 sm:grid-cols-[minmax(130px,0.8fr)_2fr] sm:gap-3"
        >
          <dt className="text-[10px] font-semibold text-slate-500">
            {humanize(key)}
          </dt>
          <dd className="min-w-0 text-[11px] leading-5 text-slate-700">
            <JsonValueView value={child} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function JsonValueView({ value }: { value: PolicyJsonValue }) {
  if (value === null) return <span>Not specified</span>;
  if (typeof value === "boolean") return <span>{value ? "Yes" : "No"}</span>;
  if (typeof value === "string" || typeof value === "number") {
    return <span className="break-words">{String(value)}</span>;
  }
  if (Array.isArray(value)) {
    return value.length ? (
      <ul className="list-disc space-y-0.5 pl-4">
        {value.map((item, index) => (
          <li key={index}>
            <JsonValueView value={item} />
          </li>
        ))}
      </ul>
    ) : (
      <span>None listed</span>
    );
  }
  return (
    <dl className="space-y-1">
      {Object.entries(value).map(([key, child]) => (
        <div key={key} className="sm:grid sm:grid-cols-[minmax(110px,0.8fr)_2fr] sm:gap-2">
          <dt className="text-[10px] font-medium text-slate-500">
            {humanize(key)}
          </dt>
          <dd>
            <JsonValueView value={child} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ProductFilter({
  label,
  selected,
  onClick,
}: {
  label: string;
  selected: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onClick}
      className={`rounded-lg px-3 py-2 text-[11px] font-semibold transition ${
        selected
          ? "bg-[#eaf5f3] text-[#177e76]"
          : "text-slate-500 hover:bg-slate-50 hover:text-ink"
      }`}
    >
      {label}
    </button>
  );
}

function CatalogLoading() {
  return (
    <div className="space-y-5" aria-label="Loading policy catalog">
      <div className="h-36 animate-pulse rounded-xl bg-slate-200" />
      <div className="h-32 animate-pulse rounded-xl bg-slate-200" />
      <div className="space-y-3 rounded-xl border border-line bg-white p-5">
        {Array.from({ length: 5 }, (_, index) => (
          <div
            key={index}
            className="h-16 animate-pulse rounded-lg bg-[#edf1f5]"
          />
        ))}
      </div>
    </div>
  );
}

function matchesPolicyRule(
  rule: PolicyCatalogRule,
  normalizedSearch: string,
): boolean {
  if (!normalizedSearch) return true;
  return [
    rule.clause_number,
    rule.section_heading,
    rule.clause_heading,
    rule.source_document,
    rule.source_wording,
    rule.extraction_method,
    rule.uncertainty_or_missing_information,
    JSON.stringify(rule.interpretation),
  ]
    .filter((part): part is string => typeof part === "string")
    .join(" ")
    .toLocaleLowerCase()
    .includes(normalizedSearch);
}

function formatDate(value: string): string {
  const date = new Date(`${value}T00:00:00`);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(date);
}

function humanize(value: string): string {
  return value
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}
