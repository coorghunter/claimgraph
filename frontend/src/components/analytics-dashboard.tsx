"use client";

import Link from "next/link";
import {
  Activity,
  AlertCircle,
  BarChart3,
  CalendarDays,
  ClipboardCheck,
  Clock3,
  FileCheck2,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ApiError } from "@/lib/api/client";
import {
  getClaimsAnalytics,
  type AnalyticsProduct,
  type ClaimsAnalyticsResponse,
} from "@/lib/api/analytics";

const decisionLabels: Record<string, string> = {
  approve: "Approve",
  partial: "Partial",
  reject: "Reject",
  query: "Query",
};

const agingLabels: Record<string, string> = {
  under_24_hours: "Under 24 hours",
  one_to_three_days: "1–3 days",
  over_3_days: "Over 3 days",
  unclassified: "Time unavailable",
};

const productLabels: Record<AnalyticsProduct, string> = {
  senior_care: "Senior Care",
  family_floater: "Family Floater",
  smart_health: "Smart Health",
};

type AnalyticsRequestState =
  | {
      key: string;
      status: "ready";
      value: ClaimsAnalyticsResponse;
    }
  | { key: string; status: "error"; error: unknown };

export function AnalyticsDashboard({
  heading = "Analytics dashboard",
}: {
  heading?: string;
}) {
  const [range, setRange] = useState(initialDateRange);
  const [product, setProduct] = useState<AnalyticsProduct | "all">("all");
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [requestState, setRequestState] =
    useState<AnalyticsRequestState | null>(null);

  const requestKey = `${range.start}\u0000${range.end}\u0000${product}\u0000${refreshVersion}`;
  const invalidRange =
    !range.start || !range.end || range.start > range.end;
  const currentState =
    requestState?.key === requestKey ? requestState : null;
  const analytics =
    currentState?.status === "ready" ? currentState.value : null;
  const error =
    currentState?.status === "error" ? currentState.error : null;
  const loading = !invalidRange && currentState === null;

  useEffect(() => {
    if (range.start > range.end) return;
    const controller = new AbortController();
    void getClaimsAnalytics({
      startDate: range.start,
      endDate: range.end,
      product: product === "all" ? null : product,
      signal: controller.signal,
    })
      .then((value) => {
        if (!controller.signal.aborted) {
          setRequestState({ key: requestKey, status: "ready", value });
        }
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setRequestState({ key: requestKey, status: "error", error: failure });
        }
      });

    return () => controller.abort();
  }, [product, range.end, range.start, requestKey]);

  const decisions = useMemo(
    () =>
      Object.entries(decisionLabels).map(([key, label]) => ({
        key,
        label,
        count: analytics?.decision_breakdown[key] ?? 0,
      })),
    [analytics],
  );
  const aging = useMemo(
    () =>
      Object.entries(agingLabels).map(([key, label]) => ({
        key,
        label,
        count: analytics?.queue_aging[key] ?? 0,
      })),
    [analytics],
  );

  const needsLogin = error instanceof ApiError && error.status === 401;
  const forbidden = error instanceof ApiError && error.status === 403;
  const errorMessage =
    error instanceof ApiError
      ? error.message
      : "Could not reach the analytics service. Check the API connection and try again.";
  const decisionTotal = decisions.reduce((total, item) => total + item.count, 0);

  return (
    <div className="space-y-6">
      <header className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Persisted operational data
            </span>
            <span className="text-[11px] text-muted">
              RBAC-scoped claims and audit events
            </span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            {heading}
          </h2>
          <p className="mt-1 text-sm text-muted">
            Claim volume, review workload, processing time, and recorded
            decision and evidence signals.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setRefreshVersion((version) => version + 1)}
          disabled={loading || invalidRange}
          className="inline-flex h-10 w-fit items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          Refresh
        </button>
      </header>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4 shadow-[0_1px_2px_rgba(16,35,58,0.03)] sm:flex-row sm:items-end sm:p-5">
        <div className="flex items-center gap-2 self-start pb-1 text-xs font-semibold text-slate-600 sm:mr-auto sm:self-auto">
          <CalendarDays size={15} className="text-[#27857e]" />
          Report filters
        </div>
        <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
          From
          <input
            type="date"
            value={range.start}
            onChange={(event) =>
              setRange((current) => ({ ...current, start: event.target.value }))
            }
            className="mt-1 block h-9 rounded-lg border border-line bg-white px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
          />
        </label>
        <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
          To
          <input
            type="date"
            value={range.end}
            onChange={(event) =>
              setRange((current) => ({ ...current, end: event.target.value }))
            }
            className="mt-1 block h-9 rounded-lg border border-line bg-white px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
          />
        </label>
        <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
          Product
          <select
            value={product}
            onChange={(event) =>
              setProduct(
                isAnalyticsProduct(event.target.value)
                  ? event.target.value
                  : "all",
              )
            }
            className="mt-1 block h-9 min-w-[170px] rounded-lg border border-line bg-white px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
          >
            <option value="all">All products</option>
            {Object.entries(productLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </section>

      {invalidRange ? (
        <InlineErrorMessage
          message={
            !range.start || !range.end
              ? "Choose both a start date and an end date."
              : "The start date must be on or before the end date."
          }
        />
      ) : error ? (
        <ErrorState
          needsLogin={needsLogin}
          forbidden={forbidden}
          message={errorMessage}
          onRetry={() => setRefreshVersion((version) => version + 1)}
        />
      ) : loading ? (
        <AnalyticsLoading />
      ) : analytics ? (
        <>
          <p className="text-[10px] leading-5 text-muted">
            Counts use each claim’s latest persisted job. Date filters apply to
            that job’s submission date; decision counts include its recorded
            officer audit decisions, and turnaround uses successfully processed
            jobs only. Date boundaries use UTC.
          </p>
          {analytics.total_claims === 0 ? (
            <div className="rounded-xl border border-dashed border-line bg-white px-5 py-7 text-center">
              <FileCheck2 size={21} className="mx-auto text-slate-400" />
              <h3 className="mt-3 text-sm font-semibold text-ink">
                No claims in this range
              </h3>
              <p className="mt-1 text-xs text-muted">
                No persisted latest claim jobs match the selected date range
                and product.
              </p>
            </div>
          ) : null}
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard
              label="Total claims"
              value={formatCount(analytics.total_claims)}
              detail="Latest claim jobs in range"
              icon={FileCheck2}
              iconClass="bg-[#eaf1fb] text-[#4976ad]"
            />
            <MetricCard
              label="Pending reviews"
              value={formatCount(analytics.pending_reviews)}
              detail="Ready without an officer decision"
              icon={ClipboardCheck}
              iconClass="bg-[#fff4df] text-[#c9851a]"
            />
            <MetricCard
              label="Processing turnaround"
              value={formatDuration(analytics.processing_turnaround_seconds)}
              detail={
                analytics.processing_turnaround_seconds === null
                  ? "Unavailable: no completed samples"
                  : `Average · ${analytics.processing_turnaround_sample_size} ready claim${analytics.processing_turnaround_sample_size === 1 ? "" : "s"}`
              }
              icon={Clock3}
              iconClass="bg-[#e5f6f3] text-[#208d83]"
            />
            <MetricCard
              label="Claims with signals"
              value={formatCount(analytics.fraud_claim_count)}
              detail={`${formatCount(analytics.fraud_signal_count)} recorded fraud signals`}
              icon={ShieldAlert}
              iconClass="bg-[#f0edfb] text-[#7664bb]"
            />
          </div>

          {analytics.unclassified_product_claims > 0 && product === "all" ? (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-5 text-amber-900">
              {analytics.unclassified_product_claims} claim
              {analytics.unclassified_product_claims === 1 ? "" : "s"} could
              not be assigned to a product from persisted adjudication data.
              They are included in All products and excluded from product-
              specific filters.
            </p>
          ) : null}

          <div className="grid gap-5 xl:grid-cols-2">
            <section className="rounded-xl border border-line bg-white p-5 shadow-[0_1px_2px_rgba(16,35,58,0.03)] sm:p-6">
              <PanelHeading
                title="Decision breakdown"
                subtitle="Recorded officer audit decisions for claims in this cohort"
                icon={BarChart3}
              />
              {decisionTotal === 0 ? (
                <EmptyPanel message="No officer decisions are recorded for these claims." />
              ) : (
                <div className="mt-5 space-y-4">
                  {decisions.map((decision) => (
                    <CountBar
                      key={decision.key}
                      label={decision.label}
                      count={decision.count}
                      max={Math.max(...decisions.map((item) => item.count), 1)}
                      color={decisionColor(decision.key)}
                    />
                  ))}
                </div>
              )}
            </section>

            <section className="rounded-xl border border-line bg-white p-5 shadow-[0_1px_2px_rgba(16,35,58,0.03)] sm:p-6">
              <PanelHeading
                title="Pending-review queue aging"
                subtitle="Age of claims still awaiting an officer decision"
                icon={Clock3}
              />
              {analytics.pending_reviews === 0 ? (
                <EmptyPanel message="No claims are currently awaiting review in this cohort." />
              ) : (
                <div className="mt-5 space-y-4">
                  {aging.map((bucket) => (
                    <CountBar
                      key={bucket.key}
                      label={bucket.label}
                      count={bucket.count}
                      max={analytics.pending_reviews}
                      color={agingColor(bucket.key)}
                    />
                  ))}
                </div>
              )}
            </section>
          </div>

          <section className="rounded-xl border border-line bg-white p-5 shadow-[0_1px_2px_rgba(16,35,58,0.03)] sm:p-6">
            <PanelHeading
              title="Fraud and review signals"
              subtitle="Recorded extraction signals and unresolved review reasons; not fraud determinations"
              icon={Activity}
            />
            <div className="mt-4 grid gap-5 lg:grid-cols-2">
              <div>
                <h3 className="text-xs font-semibold text-ink">
                  Fraud signals
                </h3>
                <p className="mt-1 text-[10px] text-muted">
                  {analytics.fraud_claim_count} claim
                  {analytics.fraud_claim_count === 1 ? "" : "s"} ·{" "}
                  {analytics.fraud_signal_count} signal
                  {analytics.fraud_signal_count === 1 ? "" : "s"}
                </p>
                {analytics.fraud_signal_breakdown.length ? (
                  <ul className="mt-3 divide-y divide-line">
                    {analytics.fraud_signal_breakdown.map((signal) => (
                      <li
                        key={signal.signal_type}
                        className="flex flex-wrap items-center justify-between gap-2 py-2 text-[11px]"
                      >
                        <span className="font-medium text-slate-700">
                          {humanize(signal.signal_type)}
                        </span>
                        <span className="text-muted">
                          {signal.count} ·{" "}
                          {Object.entries(signal.severity_counts)
                            .map(
                              ([severity, count]) =>
                                `${humanize(severity)} ${count}`,
                            )
                            .join(" / ")}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <EmptyPanel message="No fraud signals are recorded." />
                )}
              </div>
              <div>
                <h3 className="text-xs font-semibold text-ink">
                  Review reasons
                </h3>
                <p className="mt-1 text-[10px] text-muted">
                  {analytics.review_signal_claim_count} claim
                  {analytics.review_signal_claim_count === 1 ? "" : "s"} with
                  persisted unresolved reasons
                </p>
                {analytics.review_signal_breakdown.length ? (
                  <ul className="mt-3 divide-y divide-line">
                    {analytics.review_signal_breakdown.map((item) => (
                      <li
                        key={item.reason}
                        className="flex items-start justify-between gap-3 py-2 text-[11px]"
                      >
                        <span className="leading-5 text-slate-700">
                          {item.reason}
                        </span>
                        <span className="shrink-0 font-semibold text-slate-600">
                          {item.claim_count}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <EmptyPanel message="No unresolved review reasons are recorded." />
                )}
              </div>
            </div>
          </section>

          <div className="flex justify-end">
            <Link
              href="/reviews"
              className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#168c84] hover:text-[#106d67]"
            >
              Open review queue <ClipboardCheck size={14} />
            </Link>
          </div>
        </>
      ) : null}
    </div>
  );
}

function MetricCard({
  label,
  value,
  detail,
  icon: Icon,
  iconClass,
}: {
  label: string;
  value: string;
  detail: string;
  icon: typeof FileCheck2;
  iconClass: string;
}) {
  return (
    <article className="rounded-xl border border-line bg-white p-5 shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-muted">{label}</p>
          <p className="mt-3 truncate text-[27px] font-semibold tracking-[-0.04em] text-ink">
            {value}
          </p>
        </div>
        <span
          className={`flex size-10 shrink-0 items-center justify-center rounded-xl ${iconClass}`}
        >
          <Icon size={19} strokeWidth={1.9} />
        </span>
      </div>
      <p className="mt-4 text-[11px] text-muted">{detail}</p>
    </article>
  );
}

function PanelHeading({
  title,
  subtitle,
  icon: Icon,
}: {
  title: string;
  subtitle: string;
  icon: typeof FileCheck2;
}) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div>
        <h3 className="text-sm font-semibold text-ink">{title}</h3>
        <p className="mt-1 text-[11px] leading-5 text-muted">{subtitle}</p>
      </div>
      <span className="rounded-lg bg-[#f2f5f8] p-2 text-slate-500">
        <Icon size={16} />
      </span>
    </div>
  );
}

function CountBar({
  label,
  count,
  max,
  color,
}: {
  label: string;
  count: number;
  max: number;
  color: string;
}) {
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="text-[11px] font-medium text-slate-600">{label}</span>
        <span className="text-[11px] font-semibold text-ink">
          {formatCount(count)}
        </span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-[#eef1f5]"
        role="img"
        aria-label={`${label}: ${count}`}
      >
        <div
          className={`h-full rounded-full transition-all ${color}`}
          style={{ width: `${max > 0 ? (count / max) * 100 : 0}%` }}
        />
      </div>
    </div>
  );
}

function EmptyPanel({ message }: { message: string }) {
  return <p className="mt-5 text-[11px] text-muted">{message}</p>;
}

function ErrorState({
  needsLogin,
  forbidden,
  message,
  onRetry,
}: {
  needsLogin: boolean;
  forbidden: boolean;
  message: string;
  onRetry: () => void;
}) {
  return (
    <section className="flex min-h-[280px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center">
      <AlertCircle size={21} className="text-rose-600" />
      <h3 className="mt-3 text-sm font-semibold text-ink">
        {needsLogin
          ? "Sign in to view analytics"
          : forbidden
            ? "Analytics access is restricted"
            : "Analytics could not load"}
      </h3>
      <p className="mt-2 max-w-md text-xs leading-5 text-muted">
        {needsLogin
          ? "Your session is missing or expired. Sign in with your Claims Officer or Admin account."
          : forbidden
            ? "This account is not authorized to view these analytics."
            : message}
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
          onClick={onRetry}
          className="mt-5 inline-flex h-9 items-center gap-2 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50"
        >
          <RefreshCw size={13} />
          Try again
        </button>
      ) : null}
    </section>
  );
}

function InlineErrorMessage({ message }: { message: string }) {
  return (
    <p
      role="alert"
      className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] text-rose-800"
    >
      {message}
    </p>
  );
}

function AnalyticsLoading() {
  return (
    <div className="space-y-5" aria-label="Loading analytics">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, index) => (
          <div
            key={index}
            className="h-36 animate-pulse rounded-xl bg-slate-200"
          />
        ))}
      </div>
      <div className="grid gap-5 xl:grid-cols-2">
        <div className="h-64 animate-pulse rounded-xl bg-slate-200" />
        <div className="h-64 animate-pulse rounded-xl bg-slate-200" />
      </div>
    </div>
  );
}

function initialDateRange() {
  const today = toDateInputValue(new Date());
  const start = new Date();
  start.setDate(start.getDate() - 29);
  return { start: toDateInputValue(start), end: today };
}

function toDateInputValue(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function isAnalyticsProduct(value: string): value is AnalyticsProduct {
  return (
    value === "senior_care" ||
    value === "family_floater" ||
    value === "smart_health"
  );
}

function formatCount(value: number): string {
  return new Intl.NumberFormat("en-IN").format(value);
}

function formatDuration(seconds: number | null): string {
  if (seconds === null) return "Unavailable";
  if (seconds >= 86_400) return `${(seconds / 86_400).toFixed(1)} days`;
  if (seconds >= 3_600) return `${(seconds / 3_600).toFixed(1)} hours`;
  if (seconds >= 60) return `${(seconds / 60).toFixed(1)} min`;
  return `${seconds.toFixed(1)} sec`;
}

function decisionColor(decision: string): string {
  switch (decision) {
    case "approve":
      return "bg-[#58b5ad]";
    case "partial":
      return "bg-[#8cb5d1]";
    case "reject":
      return "bg-[#d57272]";
    default:
      return "bg-[#e9ad49]";
  }
}

function agingColor(bucket: string): string {
  switch (bucket) {
    case "under_24_hours":
      return "bg-teal";
    case "one_to_three_days":
      return "bg-[#e9ad49]";
    case "over_3_days":
      return "bg-[#d57272]";
    default:
      return "bg-slate-400";
  }
}

function humanize(value: string): string {
  return value
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}
