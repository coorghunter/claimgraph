"use client";

import Link from "next/link";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  RefreshCw,
  Search,
} from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/auth-provider";
import {
  listGlobalAuditEvents,
  type AuditAction,
  type GlobalAuditResponse,
} from "@/lib/api/admin-audit";

const PAGE_SIZE = 20;

const actionFilters: { value: AuditAction | ""; label: string }[] = [
  { value: "", label: "All actions" },
  { value: "approve", label: "Approve" },
  { value: "partial", label: "Partial" },
  { value: "reject", label: "Reject" },
  { value: "query", label: "Query" },
  { value: "override", label: "Overrides" },
];

function isAuditAction(value: string): value is AuditAction {
  return (
    value === "approve" ||
    value === "partial" ||
    value === "reject" ||
    value === "query" ||
    value === "override"
  );
}

type AuditRequestState =
  | { key: string; status: "ready"; value: GlobalAuditResponse }
  | { key: string; status: "error"; error: unknown };

export function GlobalAudit() {
  const { user, isLoading: authLoading } = useAuth();
  const [search, setSearch] = useState("");
  const [claimId, setClaimId] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [action, setAction] = useState<AuditAction | "">("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [page, setPage] = useState(1);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [requestState, setRequestState] =
    useState<AuditRequestState | null>(null);

  const requestKey = [
    search,
    claimId,
    reviewer,
    action,
    startDate,
    endDate,
    page,
    refreshVersion,
  ].join("\u0000");
  const invalidRange =
    Boolean(startDate && endDate) && startDate > endDate;
  const currentState =
    requestState?.key === requestKey ? requestState : null;
  const audit =
    currentState?.status === "ready" ? currentState.value : null;
  const error =
    currentState?.status === "error" ? currentState.error : null;
  const loading =
    user?.role === "admin" && !invalidRange && currentState === null;

  useEffect(() => {
    if (user?.role !== "admin" || invalidRange) return;
    const controller = new AbortController();
    void listGlobalAuditEvents({
      search: search.trim(),
      claimId: claimId.trim(),
      reviewer: reviewer.trim(),
      action: action || null,
      startDate,
      endDate,
      page,
      pageSize: PAGE_SIZE,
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
  }, [
    action,
    claimId,
    endDate,
    invalidRange,
    page,
    requestKey,
    reviewer,
    search,
    startDate,
    user?.role,
  ]);

  function clearFilters() {
    setSearch("");
    setClaimId("");
    setReviewer("");
    setAction("");
    setStartDate("");
    setEndDate("");
    setPage(1);
  }

  if (authLoading) return <AuditLoading />;
  if (!user) {
    return (
      <AccessState
        title="Sign in required"
        message="Sign in with an Admin account to view global audit records."
        signIn
      />
    );
  }
  if (user.role !== "admin") {
    return (
      <AccessState
        title="Administrator access required"
        message="Global audit records are restricted to Admin accounts."
      />
    );
  }

  const needsLogin = error instanceof ApiError && error.status === 401;
  const forbidden = error instanceof ApiError && error.status === 403;
  const errorMessage =
    error instanceof ApiError
      ? error.message
      : "Could not reach the audit service. Check the API connection and try again.";

  return (
    <div className="space-y-6">
      <header className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Admin only · read-only
            </span>
            <span className="text-[11px] text-muted">
              Append-only claim decision records
            </span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            Global audit
          </h2>
          <p className="mt-1 text-sm text-muted">
            Inspect decisions, recommendation overrides, reviewer identity, and
            recorded reasons across accessible persisted audit history.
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

      <section className="rounded-xl border border-line bg-white p-4 shadow-[0_1px_2px_rgba(16,35,58,0.03)] sm:p-5">
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
          <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500 xl:col-span-2">
            Search claim or reviewer
            <span className="mt-1 flex h-9 items-center gap-2 rounded-lg border border-line bg-[#f9fafc] px-2.5 focus-within:border-teal/50 focus-within:bg-white">
              <Search size={14} />
              <input
                aria-label="Search audit records"
                value={search}
                onChange={(event) => {
                  setSearch(event.target.value);
                  setPage(1);
                }}
                className="min-w-0 flex-1 bg-transparent text-xs font-normal normal-case tracking-normal text-ink outline-none placeholder:text-muted"
                placeholder="Claim ID or reviewer"
              />
            </span>
          </label>
          <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
            Claim
            <input
              value={claimId}
              onChange={(event) => {
                setClaimId(event.target.value);
                setPage(1);
              }}
              placeholder="Filter claim ID"
              className="mt-1 block h-9 w-full rounded-lg border border-line px-2.5 text-xs font-normal normal-case tracking-normal text-ink outline-none focus:border-teal"
            />
          </label>
          <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
            Reviewer
            <input
              value={reviewer}
              onChange={(event) => {
                setReviewer(event.target.value);
                setPage(1);
              }}
              placeholder="Username"
              className="mt-1 block h-9 w-full rounded-lg border border-line px-2.5 text-xs font-normal normal-case tracking-normal text-ink outline-none focus:border-teal"
            />
          </label>
          <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
            Action
            <select
              value={action}
              onChange={(event) => {
                const value = event.target.value;
                setAction(isAuditAction(value) ? value : "");
                setPage(1);
              }}
              className="mt-1 block h-9 w-full rounded-lg border border-line bg-white px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
            >
              {actionFilters.map((filter) => (
                <option key={filter.value || "all"} value={filter.value}>
                  {filter.label}
                </option>
              ))}
            </select>
          </label>
          <div className="grid grid-cols-2 gap-2 sm:col-span-2 xl:col-span-6 xl:grid-cols-[1fr_1fr_auto_auto]">
            <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              From
              <input
                type="date"
                value={startDate}
                onChange={(event) => {
                  setStartDate(event.target.value);
                  setPage(1);
                }}
                className="mt-1 block h-9 w-full rounded-lg border border-line px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
              />
            </label>
            <label className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              To
              <input
                type="date"
                value={endDate}
                onChange={(event) => {
                  setEndDate(event.target.value);
                  setPage(1);
                }}
                className="mt-1 block h-9 w-full rounded-lg border border-line px-2.5 text-xs font-normal normal-case tracking-normal text-ink"
              />
            </label>
            <button
              type="button"
              onClick={clearFilters}
              disabled={
                !search && !claimId && !reviewer && !action && !startDate && !endDate
              }
              className="self-end rounded-lg border border-line px-3 py-2 text-[11px] font-semibold text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Clear filters
            </button>
            <p className="self-center text-[10px] text-muted" aria-live="polite">
              {loading ? "Loading audit records…" : `${audit?.total ?? 0} records`}
            </p>
          </div>
        </div>
        {invalidRange ? (
          <p
            role="alert"
            className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] text-rose-800"
          >
            Start date must be on or before end date.
          </p>
        ) : null}
      </section>

      {error ? (
        <AccessState
          title={
            needsLogin
              ? "Sign in required"
              : forbidden
                ? "Administrator access required"
                : "Audit history unavailable"
          }
          message={
            needsLogin
              ? "Your session is missing or expired. Sign in with an Admin account."
              : forbidden
                ? "The backend did not authorize this account to view global audit records."
                : errorMessage
          }
          signIn={needsLogin}
          onRetry={
            !needsLogin && !forbidden
              ? () => setRefreshVersion((version) => version + 1)
              : undefined
          }
        />
      ) : loading ? (
        <AuditLoading />
      ) : audit && audit.items.length === 0 ? (
        <section className="flex min-h-[280px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center">
          <ClipboardList size={22} className="text-slate-400" />
          <h3 className="mt-3 text-sm font-semibold text-ink">
            {audit.total === 0 && !search && !claimId && !reviewer && !action
              ? "No global audit records"
              : "No records match these filters"}
          </h3>
          <p className="mt-1 max-w-md text-xs leading-5 text-muted">
            {audit.total === 0 && !search && !claimId && !reviewer && !action
              ? "Officer decisions will appear here after they are recorded."
              : "Adjust or clear the filters to search the append-only audit history."}
          </p>
        </section>
      ) : audit ? (
        <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[980px] border-collapse text-left">
              <thead>
                <tr className="bg-[#fafbfd] text-[10px] font-semibold uppercase tracking-[0.08em] text-[#8794a5]">
                  <th className="px-5 py-3.5">Timestamp</th>
                  <th className="px-4 py-3.5">Claim</th>
                  <th className="px-4 py-3.5">Reviewer</th>
                  <th className="px-4 py-3.5">Action</th>
                  <th className="px-4 py-3.5">Recorded change / reason</th>
                  <th className="px-5 py-3.5">Audit record</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {audit.items.map((event) => (
                  <tr
                    key={event.record_id}
                    className="align-top transition hover:bg-[#fbfcfd]"
                  >
                    <td className="whitespace-nowrap px-5 py-4 text-[11px] text-slate-600">
                      <time dateTime={event.timestamp}>
                        {formatTimestamp(event.timestamp)}
                      </time>
                    </td>
                    <td className="px-4 py-4 text-xs font-semibold text-ink">
                      {event.claim_id}
                    </td>
                    <td className="px-4 py-4 text-xs text-slate-600">
                      {event.reviewer_id}
                    </td>
                    <td className="whitespace-nowrap px-4 py-4">
                      <ActionBadge
                        decision={event.decision}
                        overridden={event.overrides_automated_recommendation}
                      />
                    </td>
                    <td className="max-w-[360px] px-4 py-4 text-[11px] leading-5 text-slate-700">
                      <p className="font-medium">
                        {event.overrides_automated_recommendation
                          ? `${humanize(event.automated_recommendation)} → ${humanize(event.decision)}`
                          : `${humanize(event.decision)} (matches recommendation)`}
                      </p>
                      <p className="mt-1 break-words text-muted">
                        {event.reason || "No override reason recorded."}
                      </p>
                    </td>
                    <td className="whitespace-nowrap px-5 py-4 font-mono text-[9px] text-slate-500">
                      {event.record_id}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex flex-col gap-3 border-t border-line px-5 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
            <p className="text-[11px] text-muted">
              Showing{" "}
              {Math.min(
                (audit.page - 1) * audit.page_size + 1,
                audit.total,
              )}
              –
              {Math.min(audit.page * audit.page_size, audit.total)} of{" "}
              {audit.total} records
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                aria-label="Previous audit page"
                disabled={audit.page <= 1 || loading}
                onClick={() => setPage((current) => Math.max(1, current - 1))}
                className="flex h-8 items-center gap-1 rounded-lg border border-line bg-white px-2.5 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft size={14} />
                Previous
              </button>
              <span className="px-1 text-[11px] text-muted">
                Page {audit.page} of {audit.total_pages}
              </span>
              <button
                type="button"
                aria-label="Next audit page"
                disabled={audit.page >= audit.total_pages || loading}
                onClick={() =>
                  setPage((current) =>
                    Math.min(audit.total_pages, current + 1),
                  )
                }
                className="flex h-8 items-center gap-1 rounded-lg border border-line bg-white px-2.5 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Next
                <ChevronRight size={14} />
              </button>
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}

function ActionBadge({
  decision,
  overridden,
}: {
  decision: string;
  overridden: boolean;
}) {
  const tone = overridden
    ? "bg-amber-100 text-amber-800"
    : decision === "approve"
      ? "bg-[#e8f5ec] text-[#348252]"
      : decision === "reject"
        ? "bg-rose-100 text-rose-700"
        : "bg-slate-100 text-slate-600";
  return (
    <span
      className={`rounded-full px-2.5 py-1 text-[10px] font-semibold ${tone}`}
    >
      {overridden ? "Override · " : ""}
      {humanize(decision)}
    </span>
  );
}

function AccessState({
  title,
  message,
  signIn = false,
  onRetry,
}: {
  title: string;
  message: string;
  signIn?: boolean;
  onRetry?: () => void;
}) {
  return (
    <section className="flex min-h-[300px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center">
      <AlertCircle size={22} className="text-amber-700" />
      <h3 className="mt-3 text-sm font-semibold text-ink">{title}</h3>
      <p className="mt-2 max-w-md text-xs leading-5 text-muted">{message}</p>
      {signIn ? (
        <Link
          href="/login"
          className="mt-5 inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
        >
          Sign in
        </Link>
      ) : onRetry ? (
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

function AuditLoading() {
  return (
    <div className="space-y-3" aria-label="Loading audit history">
      <div className="h-28 animate-pulse rounded-xl bg-slate-200" />
      <div className="rounded-xl border border-line bg-white p-5">
        {Array.from({ length: 5 }, (_, index) => (
          <div
            key={index}
            className="h-14 animate-pulse border-b border-line bg-white last:border-0"
          />
        ))}
      </div>
    </div>
  );
}

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function humanize(value: string): string {
  return value
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}
