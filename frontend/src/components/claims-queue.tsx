"use client";

import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  FileSearch,
  FileText,
  LoaderCircle,
  Plus,
  RefreshCw,
  Search,
  UploadCloud,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api/client";
import {
  type ClaimRegistrationPreview,
  type ClaimRegistrationResponse,
  previewClaimRegistration,
  registerClaim,
} from "@/lib/api/claim-registration";
import { assignClaimAccess, listAdminUsers } from "@/lib/api/admin-users";
import type { AuthUser } from "@/lib/api/auth";
import {
  getClaimStatus,
  type ClaimStatusResponse,
} from "@/lib/api/claim-review";
import { useAuth } from "@/lib/auth/auth-provider";
import {
  listClaims,
  type ClaimStatus,
  type ClaimsQueueResponse,
} from "@/lib/api/claims";

const PAGE_SIZE = 20;

const statusFilters: { label: string; value: ClaimStatus | null }[] = [
  { label: "All claims", value: null },
  { label: "Queued", value: "queued" },
  { label: "Processing", value: "processing" },
  { label: "Ready", value: "ready" },
  { label: "Failed", value: "failed" },
];

export function ClaimsQueue() {
  const { user } = useAuth();
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<ClaimStatus | null>(null);
  const [page, setPage] = useState(1);
  const [requestVersion, setRequestVersion] = useState(0);
  const [result, setResult] = useState<{
    key: string;
    value: ClaimsQueueResponse;
  } | null>(null);
  const [failure, setFailure] = useState<{
    key: string;
    error: unknown;
  } | null>(null);
  const [registrationOpen, setRegistrationOpen] = useState(false);

  const requestKey = `${search}\u0000${status ?? "all"}\u0000${page}\u0000${requestVersion}`;
  const loading = result?.key !== requestKey && failure?.key !== requestKey;
  const currentResult =
    result?.key === requestKey ? result.value : undefined;
  const currentError =
    failure?.key === requestKey ? failure.error : undefined;

  useEffect(() => {
    const controller = new AbortController();
    void listClaims({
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
    setStatus(null);
    setPage(1);
  }

  const needsLogin =
    currentError instanceof ApiError && currentError.status === 401;
  const forbidden =
    currentError instanceof ApiError && currentError.status === 403;
  const errorMessage =
    currentError instanceof ApiError
      ? currentError.message
      : "Could not reach the claims service. Check the API connection and try again.";

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Operations
            </span>
            <span className="text-[11px] text-muted">Live claim records</span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            Claims queue
          </h2>
          <p className="mt-1 text-sm text-muted">
            Search submitted claims and review their current processing status.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {user?.role === "admin" && (
            <button
              onClick={() => setRegistrationOpen(true)}
              className="inline-flex h-10 w-fit items-center gap-2 rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white shadow-sm transition hover:bg-[#117a73]"
            >
              <Plus size={14} />
              Register New Claim
            </button>
          )}
          <button
            onClick={() => setRequestVersion((version) => version + 1)}
            disabled={loading}
            className="inline-flex h-10 w-fit items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
            Refresh
          </button>
        </div>
      </div>

      <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
        <div className="flex flex-col gap-4 border-b border-line px-5 py-5 sm:px-6">
          <div className="flex flex-col justify-between gap-3 md:flex-row md:items-center">
            <div className="flex h-10 w-full items-center gap-2 rounded-lg border border-line bg-[#f9fafc] px-3 text-muted transition focus-within:border-teal/50 focus-within:bg-white md:max-w-[360px]">
              <Search size={16} />
              <input
                aria-label="Search claims"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Search ID, patient, hospital, policy..."
                className="min-w-0 flex-1 bg-transparent text-xs text-ink outline-none placeholder:text-muted"
              />
              {searchInput && (
                <button
                  aria-label="Clear search"
                  className="rounded p-1 text-slate-400 hover:bg-slate-200/70 hover:text-ink"
                  onClick={() => setSearchInput("")}
                >
                  <X size={14} />
                </button>
              )}
            </div>
            <p className="text-xs text-muted" aria-live="polite">
              {loading
                ? "Loading claims..."
                : `${currentResult?.total ?? 0} claims`}
            </p>
          </div>

          <div
            aria-label="Filter claims by status"
            className="flex gap-1 overflow-x-auto pb-0.5"
          >
            {statusFilters.map((filter) => (
              <button
                key={filter.label}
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
                ? "Sign in to view claims"
                : forbidden
                  ? "Access to claims is restricted"
                  : "Claims could not load"}
            </h3>
            <p className="mt-2 max-w-md text-xs leading-5 text-muted">
              {needsLogin
                ? "Your session is missing or expired. Sign in with your Claims Officer or Admin account."
                : forbidden
                  ? "This account is not authorized to view these claim records."
                  : errorMessage}
            </p>
            {needsLogin ? (
              <div className="mt-5 flex gap-2">
                <Link
                  href="/login"
                  className="inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
                >
                  Sign in
                </Link>
              </div>
            ) : !forbidden ? (
              <div className="mt-5 flex gap-2">
                <button
                  onClick={() => setRequestVersion((version) => version + 1)}
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 hover:bg-slate-50"
                >
                  <RefreshCw size={13} />
                  Try again
                </button>
              </div>
            ) : null}
          </div>
        ) : loading ? (
          <LoadingRows />
        ) : currentResult && currentResult.items.length === 0 ? (
          <div className="flex min-h-[310px] flex-col items-center justify-center px-6 text-center">
            <span className="flex size-11 items-center justify-center rounded-full bg-[#edf2f7] text-slate-500">
              <FileSearch size={20} />
            </span>
            <h3 className="mt-4 text-sm font-semibold text-ink">
              {currentResult.total === 0 && !search && !status
                ? "No claims in this queue"
                : "No claims match your filters"}
            </h3>
            <p className="mt-2 max-w-sm text-xs leading-5 text-muted">
              {currentResult.total === 0 && !search && !status
                ? "Submitted claims will appear here as soon as they are queued."
                : "Try a different search term or clear the selected status filter."}
            </p>
            {(search || status) && (
              <button
                onClick={clearFilters}
                className="mt-4 text-xs font-semibold text-[#168c84] hover:text-[#106d67]"
              >
                Clear filters
              </button>
            )}
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[980px] border-collapse text-left">
                <thead>
                  <tr className="bg-[#fafbfd] text-[10px] font-semibold uppercase tracking-[0.08em] text-[#8794a5]">
                    <th className="px-6 py-3.5">Claim ID</th>
                    <th className="px-4 py-3.5">Patient</th>
                    <th className="px-4 py-3.5">Hospital</th>
                    <th className="px-4 py-3.5">Policy number</th>
                    <th className="px-4 py-3.5">Admission date</th>
                    <th className="px-4 py-3.5">Status</th>
                    <th className="px-6 py-3.5">Assigned officer</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {currentResult?.items.map((claim) => (
                    <tr
                      key={claim.claim_id}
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
                      <td className="whitespace-nowrap px-4 py-4 text-xs text-slate-600">
                        {claim.policy_number}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-xs text-slate-600">
                        {claim.admission_date ? (
                          formatAdmissionDate(claim.admission_date)
                        ) : (
                          <MissingValue />
                        )}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4">
                        <StatusBadge status={claim.status} />
                      </td>
                      <td className="px-6 py-4 text-xs text-slate-600">
                        {claim.assigned_officers.length > 0 ? (
                          claim.assigned_officers.join(", ")
                        ) : (
                          <MissingValue label="Unassigned" />
                        )}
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
      {registrationOpen && user?.role === "admin" && (
        <ClaimRegistrationDialog
          onClose={() => setRegistrationOpen(false)}
          onRegistered={() =>
            setRequestVersion((version) => version + 1)
          }
        />
      )}
    </div>
  );
}

function ClaimRegistrationDialog({
  onClose,
  onRegistered,
}: {
  onClose: () => void;
  onRegistered: () => void;
}) {
  const { user } = useAuth();
  const [files, setFiles] = useState<File[]>([]);
  const [preview, setPreview] = useState<ClaimRegistrationPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [patientName, setPatientName] = useState("");
  const [officers, setOfficers] = useState<AuthUser[] | null>(null);
  const [officerError, setOfficerError] = useState<string | null>(null);
  const [selectedOfficer, setSelectedOfficer] = useState("");
  const [registering, setRegistering] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [registrationError, setRegistrationError] = useState<string | null>(
    null,
  );
  const [registered, setRegistered] =
    useState<ClaimRegistrationResponse | null>(null);
  const [processingStatus, setProcessingStatus] =
    useState<ClaimStatusResponse | null>(null);
  const [processingStatusError, setProcessingStatusError] = useState<
    string | null
  >(null);
  const [assignmentError, setAssignmentError] = useState<string | null>(null);
  const [assignmentSaving, setAssignmentSaving] = useState(false);

  useEffect(() => {
    const registration = registered;
    if (!registration) return;
    const jobId = registration.job_id;
    const controller = new AbortController();
    let timer: number | undefined;

    async function pollStatus() {
      try {
        const status = await getClaimStatus(jobId, controller.signal);
        if (controller.signal.aborted) return;
        setProcessingStatus(status);
        setProcessingStatusError(null);
        if (status.status === "ready" || status.status === "failed") return;
      } catch (error: unknown) {
        if (controller.signal.aborted) return;
        setProcessingStatusError(
          error instanceof ApiError
            ? error.message
            : "Could not refresh ingestion status.",
        );
      }
      timer = window.setTimeout(() => void pollStatus(), 1500);
    }

    void pollStatus();
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [registered]);

  useEffect(() => {
    if (user?.role !== "admin") return;
    const controller = new AbortController();
    void listAdminUsers(controller.signal)
      .then((users) => {
        if (controller.signal.aborted) return;
        const activeOfficers = users.filter(
          (account) =>
            account.role === "claims_officer" && account.is_active,
        );
        setOfficers(activeOfficers);
        setSelectedOfficer(activeOfficers[0]?.user_id ?? "");
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setOfficerError(
          error instanceof ApiError
            ? error.message
            : "Could not load active Claims Officers.",
        );
        setOfficers([]);
      });
    return () => controller.abort();
  }, [user?.role]);

  async function analyzeDocuments() {
    if (files.length === 0) return;
    setPreviewLoading(true);
    setPreviewError(null);
    setPreview(null);
    try {
      const result = await previewClaimRegistration(files);
      setPreview(result);
      setPatientName(result.patient_names[0]?.value ?? "");
    } catch (error: unknown) {
      setPreviewError(
        error instanceof ApiError
          ? error.message
          : "Could not analyze these documents. Check the API connection and try again.",
      );
    } finally {
      setPreviewLoading(false);
    }
  }

  async function assignRegisteredClaim() {
    if (!registered || !selectedOfficer) return;
    setAssignmentSaving(true);
    setAssignmentError(null);
    try {
      await assignClaimAccess(selectedOfficer, registered.claim_id);
      onRegistered();
      setAssignmentError(null);
    } catch (error: unknown) {
      setAssignmentError(
        error instanceof ApiError
          ? error.message
          : "Claim registered, but officer assignment failed. Try assigning again.",
      );
    } finally {
      setAssignmentSaving(false);
    }
  }

  async function submitRegistration() {
    if (
      !preview ||
      !selectedOfficer ||
      files.length === 0
    ) {
      return;
    }
    setRegistering(true);
    setRegistrationError(null);
    setUploadProgress(0);
    try {
      const response = await registerClaim(
        files,
        { patientName: patientName.trim() },
        setUploadProgress,
      );
      setRegistered(response);
      setUploadProgress(100);
      onRegistered();
      await assignRegisteredClaimFor(response, selectedOfficer);
    } catch (error: unknown) {
      setRegistrationError(
        error instanceof ApiError
          ? error.message
          : "Could not confirm registration. Refresh the queue before retrying to check whether the claim was created.",
      );
    } finally {
      setRegistering(false);
    }
  }

  async function assignRegisteredClaimFor(
    claim: ClaimRegistrationResponse,
    officerId: string,
  ) {
    setAssignmentSaving(true);
    setAssignmentError(null);
    try {
      await assignClaimAccess(officerId, claim.claim_id);
      onRegistered();
    } catch (error: unknown) {
      setAssignmentError(
        error instanceof ApiError
          ? `Claim ${claim.claim_id} was registered, but assignment failed: ${error.message}`
          : `Claim ${claim.claim_id} was registered, but officer assignment failed. Try assigning again.`,
      );
    } finally {
      setAssignmentSaving(false);
    }
  }

  const activeOfficers = officers ?? [];
  const canRegister =
    preview !== null &&
    selectedOfficer.length > 0 &&
    activeOfficers.some((officer) => officer.user_id === selectedOfficer);

  return (
    <div
      className="fixed inset-0 z-[110] flex items-center justify-center bg-slate-950/45 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !registering) onClose();
      }}
    >
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="register-claim-title"
        className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-line bg-white shadow-2xl"
      >
        <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-5 sm:px-7">
          <div>
            <h2
              id="register-claim-title"
              className="text-lg font-semibold tracking-tight text-ink"
            >
              Register New Claim
            </h2>
            <p className="mt-1 text-xs leading-5 text-muted">
              Upload supporting documents. ClaimGraph will extract policy and
              patient details before creating the claim.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={registering}
            aria-label="Close registration"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 disabled:opacity-50"
          >
            <X size={17} />
          </button>
        </div>

        <div className="space-y-5 px-5 py-5 sm:px-7">
          {registered ? (
            <div className="space-y-4">
              <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4">
                <div className="flex items-center gap-2 text-sm font-semibold text-emerald-800">
                  <CheckCircle2 size={17} />
                  Claim registered
                </div>
                <p className="mt-2 text-xs leading-5 text-emerald-800">
                  Claim ID: <strong>{registered.claim_id}</strong>
                  <br />
                  Ingestion status:{" "}
                  <strong>
                    {processingStatus?.status ?? registered.status}
                  </strong>
                  {processingStatus &&
                    processingStatus.status !== "ready" &&
                    processingStatus.status !== "failed" && (
                      <>
                        <br />
                        Stage:{" "}
                        <strong>
                          {processingStatus.progress_stage.replaceAll(
                            "_",
                            " ",
                          )}
                        </strong>{" "}
                        ({processingStatus.progress_completed}/
                        {processingStatus.progress_total})
                      </>
                    )}
                  {processingStatus?.status === "failed" &&
                    processingStatus.processing_error && (
                      <>
                        <br />
                        {processingStatus.processing_error}
                      </>
                    )}
                </p>
                <Link
                  href={`/claims/${encodeURIComponent(registered.claim_id)}`}
                  className="mt-3 inline-flex text-xs font-semibold text-[#117a73] underline underline-offset-2"
                >
                  Open claim review workspace
                </Link>
              </div>
              {processingStatusError && (
                <p role="status" className="text-xs text-amber-800">
                  Ingestion continues in the background. Status refresh failed:{" "}
                  {processingStatusError}
                </p>
              )}
              {assignmentError && (
                <div
                  role="alert"
                  className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900"
                >
                  {assignmentError}
                </div>
              )}
              {assignmentError && activeOfficers.length > 0 && (
                <label className="block text-xs font-medium text-slate-700">
                  Assign to Claims Officer
                  <select
                    value={selectedOfficer}
                    onChange={(event) => setSelectedOfficer(event.target.value)}
                    className="mt-1.5 block h-10 w-full rounded-lg border border-line bg-white px-3 text-xs text-ink"
                  >
                    {activeOfficers.map((officer) => (
                      <option key={officer.user_id} value={officer.user_id}>
                        {officer.username}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {assignmentError && (
                <button
                  type="button"
                  onClick={() => void assignRegisteredClaim()}
                  disabled={assignmentSaving || !selectedOfficer}
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-line px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  {assignmentSaving && (
                    <LoaderCircle size={14} className="animate-spin" />
                  )}
                  Retry officer assignment
                </button>
              )}
              {!assignmentError && (
                <p className="text-xs text-muted">
                  The selected Claims Officer has been assigned.
                </p>
              )}
              <button
                type="button"
                onClick={onClose}
                className="inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3 text-xs font-semibold text-white hover:bg-[#117a73]"
              >
                Close
              </button>
            </div>
          ) : (
            <>
              <label className="flex cursor-pointer flex-col items-center rounded-xl border border-dashed border-slate-300 bg-slate-50 px-5 py-6 text-center hover:border-teal/60 hover:bg-[#f4faf9]">
                <UploadCloud size={22} className="text-[#168c84]" />
                <span className="mt-2 text-xs font-semibold text-ink">
                  Select claim documents
                </span>
                <span className="mt-1 text-[11px] text-muted">
                  Policy card, bills, discharge summary, prescriptions, lab
                  reports, or other supporting PDFs and JPEG images
                </span>
                <input
                  type="file"
                  multiple
                  accept=".pdf,.jpg,.jpeg,application/pdf,image/jpeg"
                  className="sr-only"
                  onChange={(event) => {
                    setFiles(Array.from(event.currentTarget.files ?? []));
                    setPreview(null);
                    setPreviewError(null);
                    setPatientName("");
                  }}
                />
              </label>

              {files.length > 0 && (
                <ul className="space-y-1.5" aria-label="Selected documents">
                  {files.map((file, index) => (
                    <li
                      key={`${file.name}-${index}`}
                      className="flex items-center gap-2 text-xs text-slate-600"
                    >
                      <FileText size={14} className="shrink-0 text-slate-400" />
                      <span className="truncate">{file.name}</span>
                      <span className="shrink-0 text-slate-400">
                        {(file.size / (1024 * 1024)).toFixed(1)} MB
                      </span>
                    </li>
                  ))}
                </ul>
              )}

              <button
                type="button"
                onClick={() => void analyzeDocuments()}
                disabled={files.length === 0 || previewLoading || registering}
                className="inline-flex h-9 items-center gap-2 rounded-lg border border-line px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {previewLoading && (
                  <LoaderCircle size={14} className="animate-spin" />
                )}
                Analyze documents
              </button>

              {previewError && (
                <div role="alert" className="text-xs text-rose-700">
                  {previewError}
                </div>
              )}

              {preview && (
                <div className="space-y-4 rounded-xl border border-line p-4">
                  <div>
                    <h3 className="text-xs font-semibold text-ink">
                      Extracted metadata
                    </h3>
                    <p className="mt-1 text-[11px] text-muted">
                      Policy identifiers are taken only from document evidence.
                      Missing or conflicting values require officer review.
                    </p>
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="text-xs font-medium text-slate-700">
                      Document-extracted policy number
                      <div className="mt-1.5 min-h-10 rounded-lg border border-line px-3 py-2 text-xs text-ink">
                        {preview.policy_numbers.length > 0 ? (
                          <ul className="space-y-1">
                            {preview.policy_numbers.map((candidate, index) => (
                              <li
                                key={`${candidate.source_filename}-${candidate.page_number}-${index}`}
                              >
                                {candidate.value}
                                <span className="ml-2 text-[11px] text-muted">
                                  {candidate.source_filename}, page{" "}
                                  {candidate.page_number}
                                </span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <span className="text-muted">
                            No policy number found; officer review will be
                            required.
                          </span>
                        )}
                      </div>
                    </div>
                    <label className="text-xs font-medium text-slate-700">
                      Patient name
                      <input
                        value={patientName}
                        onChange={(event) => setPatientName(event.target.value)}
                        className="mt-1.5 h-10 w-full rounded-lg border border-line px-3 text-xs text-ink outline-none focus:border-teal/60"
                      />
                      <CandidateSources candidates={preview.patient_names} />
                    </label>
                  </div>
                  {preview.document_issues.length > 0 && (
                    <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-[11px] leading-5 text-amber-900">
                      Some document pages could not be analyzed. They will still
                      be included in the ingestion job for review.
                      <ul className="mt-1 list-inside list-disc">
                        {preview.document_issues.map((issue, index) => (
                          <li key={`${issue.source_filename}-${index}`}>
                            {issue.source_filename}
                            {issue.page_number
                              ? `, page ${issue.page_number}`
                              : ""}
                            : {issue.error_type}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              {officerError && (
                <div role="alert" className="text-xs text-rose-700">
                  Could not load active Claims Officers: {officerError}
                </div>
              )}
              {!officerError && officers === null && (
                <p className="text-xs text-muted" aria-live="polite">
                  Loading active Claims Officers...
                </p>
              )}
              {officers !== null && officers.length === 0 && !officerError && (
                <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  No active Claims Officers are available. Create or activate an
                  officer account before registering a claim.
                </p>
              )}
              {activeOfficers.length > 0 && (
                <label className="block text-xs font-medium text-slate-700">
                  Assign to Claims Officer
                  <select
                    value={selectedOfficer}
                    onChange={(event) => setSelectedOfficer(event.target.value)}
                    className="mt-1.5 block h-10 w-full rounded-lg border border-line bg-white px-3 text-xs text-ink"
                  >
                    {activeOfficers.map((officer) => (
                      <option key={officer.user_id} value={officer.user_id}>
                        {officer.username}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              {registrationError && (
                <div
                  role="alert"
                  className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs leading-5 text-rose-800"
                >
                  {registrationError}
                </div>
              )}

              {registering && (
                <div aria-live="polite">
                  <div className="mb-1.5 flex justify-between text-[11px] text-muted">
                    <span>Uploading documents and queueing ingestion</span>
                    <span>{uploadProgress}%</span>
                  </div>
                  <div
                    role="progressbar"
                    aria-label="Claim registration upload progress"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={uploadProgress}
                    className="h-2 overflow-hidden rounded-full bg-slate-100"
                  >
                    <div
                      className="h-full rounded-full bg-[#168c84] transition-[width]"
                      style={{ width: `${uploadProgress}%` }}
                    />
                  </div>
                </div>
              )}

              <div className="flex flex-col-reverse justify-end gap-2 border-t border-line pt-4 sm:flex-row">
                <button
                  type="button"
                  onClick={onClose}
                  disabled={registering}
                  className="inline-flex h-9 items-center justify-center rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => void submitRegistration()}
                  disabled={
                    !canRegister ||
                    registering ||
                    previewLoading ||
                    officers === null ||
                    Boolean(officerError)
                  }
                  className="inline-flex h-9 items-center justify-center gap-2 rounded-lg bg-[#168c84] px-3 text-xs font-semibold text-white hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {registering && (
                    <LoaderCircle size={14} className="animate-spin" />
                  )}
                  Register claim
                </button>
              </div>
            </>
          )}
        </div>
      </section>
    </div>
  );
}

function CandidateSources({
  candidates,
}: {
  candidates: ClaimRegistrationPreview["policy_numbers"];
}) {
  if (candidates.length === 0) {
    return (
      <span className="mt-1 block text-[10px] font-normal text-amber-700">
        No value found; enter it from the documents.
      </span>
    );
  }
  return (
    <span className="mt-1 block text-[10px] font-normal text-muted">
      Found in {candidates
        .map(
          (candidate) =>
            `${candidate.source_filename} p.${candidate.page_number}`,
        )
        .join(", ")}
    </span>
  );
}

function LoadingRows() {
  return (
    <div
      aria-label="Loading claims"
      aria-live="polite"
      className="space-y-0 divide-y divide-line px-6"
    >
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} className="flex h-[61px] items-center gap-5">
          {Array.from({ length: 7 }, (_, cell) => (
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

function StatusBadge({ status }: { status: ClaimStatus }) {
  const styles: Record<ClaimStatus, string> = {
    queued: "bg-[#f0f3f7] text-[#66758a]",
    processing: "bg-[#eaf1fb] text-[#4976ad]",
    ready: "bg-[#e8f5ec] text-[#348252]",
    failed: "bg-[#fcebed] text-[#bb4c54]",
  };
  const labels: Record<ClaimStatus, string> = {
    queued: "Queued",
    processing: "Processing",
    ready: "Ready",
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

function formatAdmissionDate(value: string): string {
  const parsed = new Date(`${value}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(parsed);
}
