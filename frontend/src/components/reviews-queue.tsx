"use client";

import Link from "next/link";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  ClipboardCheck,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api/client";
import {
  listReviews,
  type ReviewQueueResponse,
  type ReviewQueueStatus,
} from "@/lib/api/reviews";

const PAGE_SIZE = 20;

const statusFilters: {
  label: string;
  value: ReviewQueueStatus | null;
}[] = [
  { label: "Awaiting review", value: "awaiting_review" },
  { label: "Reviewed", value: "reviewed" },
  { label: "Queued", value: "queued" },
  { label: "Processing", value: "processing" },
  { label: "Failed", value: "failed" },
  { label: "All statuses", value: null },
];

export function ReviewsQueue() {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<ReviewQueueStatus | null>(
    "awaiting_review",
  );
  const [page, setPage] = useState(1);
  const [requestVersion, setRequestVersion] = useState(0);
  const [result, setResult] = useState<{
    key: string;
    value: ReviewQueueResponse;
  } | null>(null);
  const [failure, setFailure] = useState<{
    key: string;
    error: unknown;
  } | null>(null);

  const requestKey = `${search}\u0000${status ?? "all"}\u0000${page}\u0000${requestVersion}`;
  const loading = result?.key !== requestKey && failure?.key !== requestKey;
  const currentResult =
    result?.key === requestKey ? result.value : undefined;
  const currentError =
    failure?.key === requestKey ? failure.error : undefined;

  useEffect(() => {
    const controller = new AbortController();
    void listReviews({
      search,
      status,
      page,
      pageSize: PAGE_SIZE,
      signal: controller.signal,
    })
      .then((value) => {
        if (controller.signal.aborted) return;
        setResult({ key: requestKey, value });
        setFailure(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setFailure({ key: requestKey, error });
      });

    return () => controller.abort();
  }, [page, requestKey, search, status]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(searchInput.trim());
      setPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  function clearFilters() {
    setSearchInput("");
    setSearch("");
    setStatus("awaiting_review");
    setPage(1);
  }

  const needsLogin =
    currentError instanceof ApiError && currentError.status === 401;
  const forbidden =
    currentError instanceof ApiError && currentError.status === 403;
  const errorMessage =
    currentError instanceof ApiError
      ? currentError.message
      : "Could not reach the reviews service. Check the API connection and try again.";

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Officer workflow
            </span>
            <span className="text-[11px] text-muted">
              Authorized claim assignments
            </span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            Reviews queue
          </h2>
          <p className="mt-1 text-sm text-muted">
            Open claims awaiting officer review, or filter to inspect completed
            and in-progress submissions.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setRequestVersion((version) => version + 1)}
          disabled={loading}
          className="inline-flex h-10 w-fit items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          Refresh
        </button>
      </div>

      <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
        <div className="flex flex-col gap-4 border-b border-line px-5 py-5 sm:px-6">
          <div className="flex flex-col justify-between gap-3 md:flex-row md:items-center">
            <div className="flex h-10 w-full items-center gap-2 rounded-lg border border-line bg-[#f9fafc] px-3 text-muted transition focus-within:border-teal/50 focus-within:bg-white md:max-w-[360px]">
              <Search size={16} />
              <input
                aria-label="Search reviews"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Search claim, patient, hospital, officer..."
                className="min-w-0 flex-1 bg-transparent text-xs text-ink outline-none placeholder:text-muted"
              />
              {searchInput ? (
                <button
                  type="button"
                  aria-label="Clear search"
                  className="rounded p-1 text-slate-400 hover:bg-slate-200/70 hover:text-ink"
                  onClick={() => setSearchInput("")}
                >
                  <X size={14} />
                </button>
              ) : null}
            </div>
            <p className="text-xs text-muted" aria-live="polite">
              {loading
                ? "Loading reviews…"
                : `${currentResult?.total ?? 0} claims`}
            </p>
          </div>

          <div
            aria-label="Filter reviews by status"
            className="flex gap-1 overflow-x-auto pb-0.5"
          >
            {statusFilters.map((filter) => (
              <button
                key={filter.label}
                type="button"
                aria-pressed={status === filter.value}
                onClick={() => {
                  setStatus(filter.value);
                  setPage(1);
                }}
                className={`shrink-0 rounded-lg px-3 py-2 text-[11px] font-semibold transition ${
                  status === filter.value
                    ? "bg-[#eaf5f3] text-[#177e76]"
                    : "text-slate-500 hover:bg-slate-50 hover:text-ink"
                }`}
              >
                {filter.label}
              </button>
            ))}
          </div>
        </div>

        {currentError ? (
          <div className="flex min-h-[310px] flex-col items-center justify-center px-6 text-center">
            <span className="flex size-11 items-center justify-center rounded-full bg-[#fff0f0] text-[#bc5158]">
              <AlertCircle size={20} />
            </span>
            <h3 className="mt-4 text-sm font-semibold text-ink">
              {needsLogin
                ? "Sign in to view the review queue"
                : forbidden
                  ? "Access to the review queue is restricted"
                  : "Reviews could not load"}
            </h3>
            <p className="mt-2 max-w-md text-xs leading-5 text-muted">
              {needsLogin
                ? "Your session is missing or expired. Sign in with your Claims Officer or Admin account."
                : forbidden
                  ? "This account is not authorized to view these claim assignments."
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
                onClick={() => setRequestVersion((version) => version + 1)}
                className="mt-5 inline-flex h-9 items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 hover:bg-slate-50"
              >
                <RefreshCw size={13} />
                Try again
              </button>
            ) : null}
          </div>
        ) : loading ? (
          <LoadingRows />
        ) : currentResult && currentResult.items.length === 0 ? (
          <div className="flex min-h-[310px] flex-col items-center justify-center px-6 text-center">
            <span className="flex size-11 items-center justify-center rounded-full bg-[#edf2f7] text-slate-500">
              <ClipboardCheck size={20} />
            </span>
            <h3 className="mt-4 text-sm font-semibold text-ink">
              {status === "awaiting_review" && !search
                ? "No claims awaiting review"
                : "No claims match your filters"}
            </h3>
            <p className="mt-2 max-w-sm text-xs leading-5 text-muted">
              {status === "awaiting_review" && !search
                ? "Ready claims assigned to your account will appear here."
                : "Try another search or status, or clear filters to see all accessible claims."}
            </p>
            {search || status !== "awaiting_review" ? (
              <button
                type="button"
                onClick={clearFilters}
                className="mt-4 text-xs font-semibold text-[#168c84] hover:text-[#106d67]"
              >
                Clear filters
              </button>
            ) : null}
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[900px] border-collapse text-left">
                <thead>
                  <tr className="bg-[#fafbfd] text-[10px] font-semibold uppercase tracking-[0.08em] text-[#8794a5]">
                    <th className="px-6 py-3.5">Claim ID</th>
                    <th className="px-4 py-3.5">Patient</th>
                    <th className="px-4 py-3.5">Hospital</th>
                    <th className="px-4 py-3.5">Review status</th>
                    <th className="px-4 py-3.5">Assigned officer</th>
                    <th className="px-6 py-3.5">Submission date</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {currentResult?.items.map((claim) => (
                    <tr
                      key={claim.job_id}
                      className="transition hover:bg-[#fbfcfd]"
                    >
                      <td className="whitespace-nowrap px-6 py-4 text-xs font-semibold text-ink">
                        <Link
                          href={`/claims/${encodeURIComponent(claim.claim_id)}`}
                          className="rounded-sm hover:text-[#168c84] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal"
                        >
                          {claim.claim_id}
                        </Link>
                      </td>
                      <td className="px-4 py-4 text-xs text-slate-600">
                        {claim.patient_name || <MissingValue />}
                      </td>
                      <td className="px-4 py-4 text-xs text-slate-600">
                        {claim.hospital_name || <MissingValue />}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4">
                        <ReviewStatusBadge status={claim.review_status} />
                      </td>
                      <td className="px-4 py-4 text-xs text-slate-600">
                        {claim.assigned_officers.length ? (
                          claim.assigned_officers.join(", ")
                        ) : (
                          <MissingValue label="Unassigned" />
                        )}
                      </td>
                      <td className="whitespace-nowrap px-6 py-4 text-xs text-slate-600">
                        {formatTimestamp(claim.submitted_at)}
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
                  (currentResult!.page - 1) * currentResult!.page_size + 1,
                  currentResult!.total,
                )}
                –
                {Math.min(
                  currentResult!.page * currentResult!.page_size,
                  currentResult!.total,
                )}{" "}
                of {currentResult!.total} claims
              </p>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  aria-label="Previous page"
                  disabled={currentResult!.page <= 1 || loading}
                  onClick={() => setPage((current) => Math.max(1, current - 1))}
                  className="flex h-8 items-center gap-1 rounded-lg border border-line bg-white px-2.5 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <ChevronLeft size={14} />
                  Previous
                </button>
                <span className="px-1 text-[11px] text-muted">
                  Page {currentResult!.page} of {currentResult!.total_pages}
                </span>
                <button
                  type="button"
                  aria-label="Next page"
                  disabled={
                    currentResult!.page >= currentResult!.total_pages || loading
                  }
                  onClick={() =>
                    setPage((current) =>
                      Math.min(currentResult!.total_pages, current + 1),
                    )
                  }
                  className="flex h-8 items-center gap-1 rounded-lg border border-line bg-white px-2.5 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Next
                  <ChevronRight size={14} />
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

function LoadingRows() {
  return (
    <div
      aria-label="Loading reviews"
      aria-live="polite"
      className="space-y-0 divide-y divide-line px-6"
    >
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} className="flex h-[61px] items-center gap-5">
          {Array.from({ length: 6 }, (_, cell) => (
            <span
              key={cell}
              className={`h-3 animate-pulse rounded bg-[#edf1f5] ${
                cell === 0 ? "w-24" : "w-28"
              }`}
            />
          ))}
        </div>
      ))}
    </div>
  );
}

function ReviewStatusBadge({ status }: { status: ReviewQueueStatus }) {
  const styles: Record<ReviewQueueStatus, string> = {
    awaiting_review: "bg-[#fff4df] text-[#9a6500]",
    reviewed: "bg-[#e8f5ec] text-[#348252]",
    queued: "bg-[#f0f3f7] text-[#66758a]",
    processing: "bg-[#eaf1fb] text-[#4976ad]",
    failed: "bg-[#fcebed] text-[#bb4c54]",
  };
  const labels: Record<ReviewQueueStatus, string> = {
    awaiting_review: "Awaiting review",
    reviewed: "Reviewed",
    queued: "Queued",
    processing: "Processing",
    failed: "Failed",
  };

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[10px] font-semibold ${styles[status]}`}
    >
      <span className="size-1.5 rounded-full bg-current" />
      {labels[status]}
    </span>
  );
}

function MissingValue({ label = "—" }: { label?: string }) {
  return <span className="text-slate-400">{label}</span>;
}

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}
