"use client";

import Link from "next/link";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  CircleCheck,
  FileText,
  FileUp,
  LoaderCircle,
  RefreshCw,
  ShieldAlert,
  Upload,
  UserRoundCheck,
  X,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ChangeEvent,
  type ReactNode,
} from "react";
import { ApiError } from "@/lib/api/client";
import type { AuthUser } from "@/lib/api/auth";
import { assignClaimAccess, listAdminUsers } from "@/lib/api/admin-users";
import {
  getClaimDocument,
  getClaimReviewHistory,
  getClaimReviewPacket,
  getClaimStatus,
  submitOfficerDecision,
  uploadClaimDocuments,
  type BillLineItemEvidence,
  type ClaimReviewPacket,
  type ClaimStatusResponse,
  type EvidenceCandidate,
  type OfficerDecision,
  type ReviewAuditRecord,
} from "@/lib/api/claim-review";
import {
  getCoreSubmissions,
  type CoreSubmissionStatus,
} from "@/lib/api/core-submissions";
import { listClaims, type ClaimsQueueItem } from "@/lib/api/claims";
import { useAuth } from "@/lib/auth/auth-provider";

const PROCESSING_POLL_MS = 2_000;

interface ClaimSummaryState {
  claimId: string;
  item: ClaimsQueueItem | null;
  error: unknown;
}

interface JobSnapshot {
  jobId: string;
  value: ClaimStatusResponse | null;
  error: unknown;
}

interface ReviewSnapshot {
  jobId: string;
  value: ClaimReviewPacket | null;
  error: unknown;
}

interface HistorySnapshot {
  jobId: string;
  value: ReviewAuditRecord[];
  error: unknown;
}

interface SelectedDocumentFile {
  file: File;
  previewUrl: string;
}

interface CoreSnapshot {
  claimId: string;
  submissions: CoreSubmissionStatus[];
  error: unknown;
}

const officerDecisions: {
  value: OfficerDecision;
  label: string;
  description: string;
}[] = [
  {
    value: "approve",
    label: "Approve",
    description: "Accept the recommended payable decision",
  },
  {
    value: "partial",
    label: "Partial",
    description: "Record a partial decision",
  },
  {
    value: "reject",
    label: "Reject",
    description: "Decline the claim",
  },
  {
    value: "query",
    label: "Query",
    description: "Request clarification or further review",
  },
];

const evidenceFields: {
  label: string;
  getCandidates: (
    evidence: NonNullable<ClaimStatusResponse["evidence"]>,
  ) => EvidenceCandidate[] | null;
}[] = [
  { label: "Patient name", getCandidates: (evidence) => evidence.patient_names },
  {
    label: "Patient age",
    getCandidates: (evidence) => evidence.patient_ages ?? null,
  },
  { label: "Hospital", getCandidates: (evidence) => evidence.hospital_names },
  {
    label: "Admission date",
    getCandidates: (evidence) => evidence.admission_dates,
  },
  {
    label: "Discharge date",
    getCandidates: (evidence) => evidence.discharge_dates,
  },
  { label: "Diagnosis", getCandidates: (evidence) => evidence.diagnoses },
  { label: "Total billed", getCandidates: (evidence) => evidence.total_billed },
  { label: "Subtotal", getCandidates: (evidence) => evidence.bill_subtotals },
  { label: "Discounts", getCandidates: (evidence) => evidence.bill_discounts },
  { label: "Taxes", getCandidates: (evidence) => evidence.bill_taxes },
  { label: "Advances", getCandidates: (evidence) => evidence.bill_advances },
  {
    label: "Invoice number",
    getCandidates: (evidence) => evidence.invoice_numbers,
  },
  {
    label: "Policy product",
    getCandidates: (evidence) => evidence.policy_products,
  },
];

export function ClaimReviewWorkspace({ claimId }: { claimId: string }) {
  const { user } = useAuth();
  const [summaryState, setSummaryState] = useState<ClaimSummaryState | null>(
    null,
  );
  const [jobOverride, setJobOverride] = useState<{
    claimId: string;
    jobId: string;
  } | null>(null);
  const [jobSnapshot, setJobSnapshot] = useState<JobSnapshot | null>(null);
  const [reviewSnapshot, setReviewSnapshot] =
    useState<ReviewSnapshot | null>(null);
  const [historySnapshot, setHistorySnapshot] =
    useState<HistorySnapshot | null>(null);
  const [coreSnapshot, setCoreSnapshot] = useState<CoreSnapshot | null>(null);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [summaryRefreshVersion, setSummaryRefreshVersion] = useState(0);
  const [coreRefreshVersion, setCoreRefreshVersion] = useState(0);
  const [assignmentDialogOpen, setAssignmentDialogOpen] = useState(false);
  const [officerDirectoryVersion, setOfficerDirectoryVersion] = useState(0);
  const [officerDirectory, setOfficerDirectory] = useState<
    | {
        version: number;
        status: "ready";
        officers: AuthUser[];
      }
    | {
        version: number;
        status: "error";
        error: unknown;
      }
    | null
  >(null);
  const [selectedOfficerId, setSelectedOfficerId] = useState("");
  const [assignmentSubmitting, setAssignmentSubmitting] = useState(false);
  const [assignmentError, setAssignmentError] = useState<unknown>(null);
  const [assignmentNotice, setAssignmentNotice] = useState("");
  const [activeFilename, setActiveFilename] = useState("");
  const [activePage, setActivePage] = useState<number | null>(null);
  const [previewState, setPreviewState] = useState<{
    key: string;
    url?: string;
    error?: unknown;
  } | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<SelectedDocumentFile[]>(
    [],
  );
  const [selectedUploadIndex, setSelectedUploadIndex] = useState(0);
  const [network, setNetwork] = useState<"unknown" | "network" | "non-network">(
    "unknown",
  );
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const [uploadNotice, setUploadNotice] = useState("");
  const [decisionDialog, setDecisionDialog] =
    useState<OfficerDecision | null>(null);
  const [decisionReason, setDecisionReason] = useState("");
  const [decisionSubmitting, setDecisionSubmitting] = useState(false);
  const [decisionError, setDecisionError] = useState<unknown>(null);
  const [decisionNotice, setDecisionNotice] = useState("");

  const summaryLoading = summaryState?.claimId !== claimId;
  const claim =
    summaryState?.claimId === claimId ? summaryState.item : null;
  const summaryError =
    summaryState?.claimId === claimId ? summaryState.error : null;
  const jobId =
    jobOverride?.claimId === claimId
      ? jobOverride.jobId
      : claim?.job_id ?? "";
  const job =
    jobSnapshot?.jobId === jobId ? jobSnapshot.value : null;
  const jobError =
    jobSnapshot?.jobId === jobId ? jobSnapshot.error : null;
  const review =
    reviewSnapshot?.jobId === jobId ? reviewSnapshot.value : null;
  const reviewError =
    reviewSnapshot?.jobId === jobId ? reviewSnapshot.error : null;
  const history =
    historySnapshot?.jobId === jobId ? historySnapshot.value : [];
  const historyError =
    historySnapshot?.jobId === jobId ? historySnapshot.error : null;
  const coreSubmissions =
    claim && coreSnapshot?.claimId === claim.claim_id
      ? coreSnapshot.submissions
      : null;
  const coreError =
    claim && coreSnapshot?.claimId === claim.claim_id
      ? coreSnapshot.error
      : null;
  const currentOfficerDirectory =
    officerDirectory?.version === officerDirectoryVersion
      ? officerDirectory
      : null;
  const officerDirectoryLoading =
    assignmentDialogOpen &&
    user?.role === "admin" &&
    currentOfficerDirectory === null;
  const activeOfficers =
    currentOfficerDirectory?.status === "ready"
      ? currentOfficerDirectory.officers
      : [];
  const assignedOfficerUsernames = claim?.assigned_officers ?? [];
  const selectedOfficer = activeOfficers.find(
    (officer) => officer.user_id === selectedOfficerId,
  );

  useEffect(() => {
    const controller = new AbortController();

    const loadClaim = async () => {
      try {
        let response = await listClaims({
          search: claimId,
          status: null,
          page: 1,
          pageSize: 100,
          signal: controller.signal,
        });
        let found = response.items.find((item) => item.claim_id === claimId);
        for (
          let page = 2;
          !found && page <= response.total_pages && !controller.signal.aborted;
          page += 1
        ) {
          response = await listClaims({
            search: claimId,
            status: null,
            page,
            pageSize: 100,
            signal: controller.signal,
          });
          found = response.items.find((item) => item.claim_id === claimId);
        }
        if (controller.signal.aborted) return;
        if (!found) {
          setSummaryState({
            claimId,
            item: null,
            error: new ApiError(
              "Claim not found or not assigned to your account.",
              404,
            ),
          });
          return;
        }
        setSummaryState({ claimId, item: found, error: null });
      } catch (error: unknown) {
        if (!controller.signal.aborted) {
          setSummaryState({ claimId, item: null, error });
        }
      }
    };

    void loadClaim();

    return () => controller.abort();
  }, [claimId, summaryRefreshVersion]);

  useEffect(() => {
    if (!assignmentDialogOpen || user?.role !== "admin") return;
    const controller = new AbortController();
    void listAdminUsers(controller.signal)
      .then((users) => {
        if (!controller.signal.aborted) {
          setOfficerDirectory({
            version: officerDirectoryVersion,
            status: "ready",
            officers: users.filter(
              (account) =>
                account.role === "claims_officer" && account.is_active,
            ),
          });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setOfficerDirectory({
            version: officerDirectoryVersion,
            status: "error",
            error,
          });
        }
      });
    return () => controller.abort();
  }, [assignmentDialogOpen, officerDirectoryVersion, user?.role]);

  useEffect(() => {
    if (!jobId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const currentJob = await getClaimStatus(jobId, controller.signal);
        if (controller.signal.aborted) return;
        setJobSnapshot({ jobId, value: currentJob, error: null });

        if (currentJob.status === "ready") {
          const [reviewResult, historyResult] = await Promise.allSettled([
            getClaimReviewPacket(jobId, controller.signal),
            getClaimReviewHistory(jobId, controller.signal),
          ]);
          if (controller.signal.aborted) return;
          if (reviewResult.status === "fulfilled") {
            setReviewSnapshot({
              jobId,
              value: reviewResult.value,
              error: null,
            });
          } else {
            setReviewSnapshot({
              jobId,
              value: null,
              error: reviewResult.reason,
            });
          }
          if (historyResult.status === "fulfilled") {
            setHistorySnapshot({
              jobId,
              value: historyResult.value,
              error: null,
            });
          } else {
            setHistorySnapshot({
              jobId,
              value: [],
              error: historyResult.reason,
            });
          }
        } else {
          setReviewSnapshot({ jobId, value: null, error: null });
          setHistorySnapshot({ jobId, value: [], error: null });
        }

        if (
          currentJob.status === "queued" ||
          currentJob.status === "processing"
        ) {
          timer = setTimeout(() => void poll(), PROCESSING_POLL_MS);
        }
      } catch (error: unknown) {
        if (!controller.signal.aborted) {
          setJobSnapshot({ jobId, value: null, error });
        }
      }
    };

    void poll();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [jobId, refreshVersion]);

  useEffect(() => {
    const activeClaimId = claim?.claim_id;
    if (!activeClaimId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;

    const pollCore = async () => {
      try {
        const submissions = await getCoreSubmissions(
          activeClaimId,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setCoreSnapshot({
          claimId: activeClaimId,
          submissions,
          error: null,
        });
        if (
          submissions.some(
            (submission) =>
              submission.status === "queued" ||
              submission.status === "processing",
          )
        ) {
          timer = setTimeout(() => void pollCore(), PROCESSING_POLL_MS);
        }
      } catch (error: unknown) {
        if (!controller.signal.aborted) {
          setCoreSnapshot({
            claimId: activeClaimId,
            submissions: [],
            error,
          });
        }
      }
    };

    void pollCore();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [claim?.claim_id, coreRefreshVersion]);

  const pageClassifications = useMemo(
    () => review?.page_classifications ?? job?.page_classifications ?? [],
    [job?.page_classifications, review?.page_classifications],
  );
  const documentNames = useMemo(
    () => [...new Set(pageClassifications.map((page) => page.source_filename))],
    [pageClassifications],
  );
  const currentFilename =
    documentNames.includes(activeFilename) ? activeFilename : documentNames[0] ?? "";
  const selectedPage = pageClassifications.find(
    (page) =>
      page.source_filename === currentFilename &&
      page.page_number === activePage,
  );
  const currentPage =
    selectedPage?.page_number ??
    pageClassifications.find((page) => page.source_filename === currentFilename)
      ?.page_number ??
    1;
  const selectedUpload = selectedFiles[selectedUploadIndex] ?? null;

  useEffect(() => {
    return () => {
      for (const selected of selectedFiles) {
        URL.revokeObjectURL(selected.previewUrl);
      }
    };
  }, [selectedFiles]);

  const previewKey = `${jobId}\u0000${currentFilename}`;
  const previewJobId = job?.job_id;
  const previewJobReady = job?.status === "ready";
  useEffect(() => {
    if (!previewJobId || !previewJobReady || !currentFilename) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    void getClaimDocument(previewJobId, currentFilename, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setPreviewState({ key: previewKey, url: objectUrl });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setPreviewState({ key: previewKey, error });
        }
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [currentFilename, previewJobId, previewJobReady, previewKey]);

  const refresh = useCallback(() => {
    setRefreshVersion((version) => version + 1);
    setSummaryRefreshVersion((version) => version + 1);
  }, []);

  function openAssignmentDialog() {
    setSelectedOfficerId("");
    setAssignmentError(null);
    setAssignmentNotice("");
    setOfficerDirectoryVersion((version) => version + 1);
    setAssignmentDialogOpen(true);
  }

  async function confirmOfficerAssignment() {
    if (
      user?.role !== "admin" ||
      !claim ||
      !selectedOfficer ||
      assignedOfficerUsernames.includes(selectedOfficer.username)
    ) {
      return;
    }

    setAssignmentSubmitting(true);
    setAssignmentError(null);
    try {
      await assignClaimAccess(selectedOfficer.user_id, claim.claim_id);
      setAssignmentDialogOpen(false);
      setAssignmentNotice(
        `${selectedOfficer.username} was assigned to ${claim.claim_id}.`,
      );
      refresh();
    } catch (error: unknown) {
      setAssignmentError(error);
    } finally {
      setAssignmentSubmitting(false);
    }
  }

  function onFilesSelected(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files ?? []).map((file) => ({
      file,
      previewUrl: URL.createObjectURL(file),
    }));
    event.currentTarget.value = "";
    setSelectedFiles(files);
    setSelectedUploadIndex(0);
    setUploadError(null);
    setUploadNotice("");
  }

  async function submitUploads() {
    if (!claim || selectedFiles.length === 0) return;
    setUploading(true);
    setUploadError(null);
    setUploadNotice("");
    try {
      const response = await uploadClaimDocuments(
        claim.claim_id,
        selectedFiles.map((selected) => selected.file),
        network === "unknown" ? null : network === "network",
      );
      setJobOverride({ claimId, jobId: response.job_id });
      setActiveFilename("");
      setActivePage(null);
      setSelectedFiles([]);
      setUploadNotice(
        `${response.status === "queued" ? "Documents queued" : "Upload accepted"}; processing will update automatically.`,
      );
    } catch (error: unknown) {
      setUploadError(error);
    } finally {
      setUploading(false);
    }
  }

  async function confirmDecision() {
    if (!decisionDialog || !review || !job) return;
    const reason = decisionReason.trim();
    const overridesRecommendation =
      decisionDialog !== review.automated_recommendation;
    if (overridesRecommendation && !reason) {
      setDecisionError(new Error("Enter a reason to override the recommendation."));
      return;
    }

    setDecisionSubmitting(true);
    setDecisionError(null);
    try {
      const record = await submitOfficerDecision(job.job_id, {
        claim_id: review.claim_id,
        decision: decisionDialog,
        reason: reason || null,
      });
      setDecisionDialog(null);
      setDecisionReason("");
      setDecisionNotice(
        `${humanize(record.decision)} decision recorded for ${record.claim_id}.`,
      );
      setRefreshVersion((version) => version + 1);
      setCoreRefreshVersion((version) => version + 1);
    } catch (error: unknown) {
      setDecisionError(error);
    } finally {
      setDecisionSubmitting(false);
    }
  }

  const isLoading =
    summaryLoading ||
    (!summaryError && Boolean(jobId) && !job && !jobError);
  const primaryError = summaryError ?? (!job ? jobError : null);
  const needsLogin =
    primaryError instanceof ApiError && primaryError.status === 401;
  const forbidden =
    primaryError instanceof ApiError && primaryError.status === 403;
  const currentEvidence = review?.evidence ?? job?.evidence ?? null;
  const conflicts = review?.conflicts ?? currentEvidence?.conflicting_fields ?? [];
  const currentSignals = review?.fraud_signals ?? job?.fraud_signals ?? null;
  const isNewJob = Boolean(claim && jobId !== claim.job_id);
  const displayedPatient =
    currentEvidence?.patient_names?.[0]?.extracted_value ??
    (isNewJob ? null : claim?.patient_name);
  const displayedHospital =
    currentEvidence?.hospital_names?.[0]?.extracted_value ??
    (isNewJob ? null : claim?.hospital_name);
  const currentPreview =
    previewState?.key === previewKey ? previewState : null;
  const previewUrl = currentPreview?.url ?? null;
  const previewError = currentPreview?.error;
  const previewLoading =
    Boolean(job && job.status === "ready" && currentFilename) &&
    currentPreview === null;
  const isDecisionOverride =
    decisionDialog !== null &&
    review !== null &&
    decisionDialog !== review.automated_recommendation;
  const localPreviewUrl = selectedUpload?.previewUrl ?? null;
  const previewSource = localPreviewUrl ?? previewUrl;
  const previewFilename =
    selectedUpload?.file.name ?? currentFilename;

  if (isLoading) {
    return <WorkspaceLoading />;
  }
  if (primaryError || !claim || !job) {
    return (
      <WorkspaceError
        needsLogin={needsLogin}
        forbidden={forbidden}
        message={
          primaryError instanceof Error
            ? primaryError.message
            : "Claim details could not be loaded."
        }
        onRetry={refresh}
      />
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          href="/claims"
          className="inline-flex items-center gap-2 text-xs font-semibold text-slate-500 transition hover:text-[#168c84]"
        >
          <ArrowLeft size={15} />
          Claims queue
        </Link>
        <button
          onClick={refresh}
          className="inline-flex h-9 items-center gap-2 rounded-lg border border-line bg-white px-3 text-xs font-semibold text-slate-600 shadow-sm hover:bg-slate-50"
        >
          <RefreshCw size={14} />
          Refresh
        </button>
      </div>

      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Claim review
            </span>
            <StatusBadge status={job.status} />
            <span className="text-[11px] text-muted">
              {claim.policy_number}
            </span>
          </div>
          <h1 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            {claim.claim_id}
          </h1>
          <p className="mt-1 text-sm text-muted">
            {displayedPatient || "Patient details pending extraction"}
            {displayedHospital ? ` · ${displayedHospital}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
          <span>
            {job.progress_stage.replaceAll("_", " ")} · {job.progress_completed}/
            {job.progress_total} steps
          </span>
          <span aria-hidden="true">·</span>
          <span>{job.attempt_count} processing attempts</span>
        </div>
      </header>

      <section className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-white px-4 py-3">
        <div>
          <h2 className="text-xs font-semibold text-ink">Assigned officers</h2>
          <p className="mt-1 text-xs text-muted">
            {assignedOfficerUsernames.length
              ? assignedOfficerUsernames.join(", ")
              : "No officers assigned"}
          </p>
        </div>
        {user?.role === "admin" ? (
          <button
            type="button"
            onClick={openAssignmentDialog}
            className="inline-flex h-9 items-center gap-2 rounded-lg border border-[#c8e4e1] bg-[#edf8f6] px-3 text-xs font-semibold text-[#167a73] transition hover:bg-[#e1f3f0]"
          >
            <UserRoundCheck size={15} />
            Assign Officer
          </button>
        ) : null}
      </section>
      {assignmentNotice ? (
        <p
          role="status"
          className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800"
        >
          <CheckCircle2 size={15} />
          {assignmentNotice}
        </p>
      ) : null}

      {job.status === "processing" || job.status === "queued" ? (
        <div className="flex items-start gap-3 rounded-xl border border-blue-100 bg-blue-50 px-4 py-3 text-xs text-blue-800">
          <LoaderCircle size={16} className="mt-0.5 animate-spin" />
          <div>
            <p className="font-semibold">
              {job.status === "queued" ? "Claim queued" : "Documents processing"}
            </p>
            <p className="mt-1 text-blue-700">
              This view refreshes automatically while extraction and review
              preparation are in progress.
            </p>
          </div>
        </div>
      ) : null}
      {job.status === "failed" ? (
        <div className="flex items-start gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          <AlertCircle size={16} className="mt-0.5" />
          <div>
            <p className="font-semibold">Document processing failed</p>
            <p className="mt-1">{job.processing_error || "No failure detail was provided."}</p>
          </div>
        </div>
      ) : null}
      {jobError && job ? (
        <InlineError
          error={jobError}
          fallback="The latest status could not be refreshed."
          onRetry={refresh}
        />
      ) : null}

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.1fr)_minmax(420px,0.9fr)]">
        <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)] xl:sticky xl:top-5">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-4">
            <div>
              <h2 className="text-sm font-semibold text-ink">Document review</h2>
              <p className="mt-1 text-[11px] text-muted">
                Source files and page-level classification
              </p>
            </div>
            {documentNames.length > 0 ? (
              <select
                aria-label="Select document"
                value={currentFilename}
                onChange={(event) => {
                  setActiveFilename(event.target.value);
                  setActivePage(null);
                }}
                className="max-w-[240px] rounded-lg border border-line bg-white px-3 py-2 text-xs text-ink"
              >
                {documentNames.map((name) => (
                  <option value={name} key={name}>
                    {name}
                  </option>
                ))}
              </select>
            ) : null}
          </div>

          <div className="flex min-h-[440px] items-center justify-center bg-[#111a27] p-3 sm:p-5">
            {previewLoading ? (
              <div className="flex items-center gap-2 text-xs text-slate-300">
                <LoaderCircle size={16} className="animate-spin" />
                Loading source document…
              </div>
            ) : previewSource ? (
              isPdf(previewFilename) ? (
                <iframe
                  title={`Preview of ${previewFilename}`}
                  src={`${previewSource}#page=${currentPage}`}
                  className="h-[68vh] min-h-[400px] w-full rounded-md bg-white"
                />
              ) : (
                // Only supported uploaded image types are exposed by the API.
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={previewSource}
                  alt={`Preview of ${previewFilename}`}
                  className="max-h-[70vh] max-w-full object-contain"
                />
              )
            ) : previewError ? (
              <div className="max-w-sm text-center text-xs text-slate-300">
                <AlertCircle size={20} className="mx-auto mb-2 text-rose-300" />
                <p>Source document preview could not be loaded.</p>
                <p className="mt-1 text-[10px] text-slate-400">
                  {errorText(previewError, "Check access and try again.")}
                </p>
              </div>
            ) : (
              <div className="max-w-sm text-center text-xs text-slate-300">
                <FileText size={24} className="mx-auto mb-3 text-slate-500" />
                <p className="font-medium text-slate-200">
                  {job.status === "ready"
                    ? "No classified document pages are available."
                    : "Document preview will be available after processing."}
                </p>
                <p className="mt-2 text-[11px] leading-5 text-slate-400">
                  Upload PDF or JPEG documents to attach source material to this
                  claim.
                </p>
              </div>
            )}
          </div>

          <div className="space-y-3 border-t border-line px-5 py-4">
            {documentNames.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {pageClassifications.map((page) => (
                  <button
                    key={`${page.source_filename}-${page.page_number}`}
                    onClick={() => {
                      setActiveFilename(page.source_filename);
                      setActivePage(page.page_number);
                    }}
                    className={`rounded-lg border px-2.5 py-2 text-left transition ${
                      currentFilename === page.source_filename &&
                      currentPage === page.page_number
                        ? "border-teal/40 bg-[#edf8f6]"
                        : "border-line bg-white hover:bg-slate-50"
                    }`}
                  >
                    <span className="block text-[10px] font-semibold text-ink">
                      {page.source_filename} · page {page.page_number}
                    </span>
                    <span className="mt-1 block text-[10px] text-muted">
                      {humanize(page.document_type)} · class{" "}
                      {formatPercent(page.classification_confidence)} · extract{" "}
                      {formatPercent(page.extraction_confidence)}
                    </span>
                    {page.uncertain ? (
                      <span className="mt-1 block text-[10px] font-medium text-amber-700">
                        Needs review{page.review_reason ? `: ${page.review_reason}` : ""}
                      </span>
                    ) : null}
                  </button>
                ))}
              </div>
            ) : null}
            {previewError && !previewSource ? (
              <InlineError
                error={previewError}
                fallback="The document could not be previewed."
                onRetry={refresh}
              />
            ) : null}
          </div>
        </section>

        <div className="space-y-5">
          <UploadPanel
            claim={claim}
            selectedFiles={selectedFiles.map((selected) => selected.file)}
            selectedUploadIndex={selectedUploadIndex}
            network={network}
            uploading={uploading}
            error={uploadError}
            notice={uploadNotice}
            onFilesSelected={onFilesSelected}
            onSelectUpload={setSelectedUploadIndex}
            onNetworkChange={setNetwork}
            onSubmit={() => void submitUploads()}
          />

          {review?.adjudication ? (
            <section className="rounded-xl border border-[#d9e8e7] bg-[#f7fbfa] p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <p className="text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
                    Deterministic assessment
                  </p>
                  <h2 className="mt-1 text-sm font-semibold capitalize text-ink">
                    {humanize(review.automated_recommendation)} recommendation
                  </h2>
                  <p className="mt-1 text-[11px] text-muted">
                    Rules {review.rules_version} · {humanize(review.claim_type)} ·{" "}
                    {review.network_status === null
                      ? "Network status unknown"
                      : review.network_status
                        ? "Network hospital"
                        : "Non-network hospital"}
                  </p>
                </div>
                <div className="text-right">
                  <p className="text-[10px] font-semibold uppercase text-muted">
                    Payable amount
                  </p>
                  <p className="mt-1 text-lg font-semibold text-ink">
                    {formatMoney(
                      review.adjudication.adjudication_result?.payable_amount ??
                        null,
                    )}
                  </p>
                </div>
              </div>
              {review.adjudication.adjudication_result?.deductions.length ? (
                <ul className="mt-3 space-y-1 border-t border-[#dcebea] pt-3 text-[11px] text-slate-600">
                  {review.adjudication.adjudication_result.deductions.map(
                    (deduction, index) => (
                      <li key={`${deduction.clause_reference}-${index}`}>
                        {deduction.reason}: {formatMoney(deduction.amount)} ·{" "}
                        {deduction.clause_reference}
                      </li>
                    ),
                  )}
                </ul>
              ) : null}
              {review.adjudication_explanations.length > 0 ? (
                <ul className="mt-3 space-y-1 border-t border-[#dcebea] pt-3 text-[11px] leading-5 text-slate-600">
                  {review.adjudication_explanations.map((reason, index) => (
                    <li key={`${index}-${reason}`}>{reason}</li>
                  ))}
                </ul>
              ) : null}
            </section>
          ) : null}

          {review ? (
            <section className="rounded-xl border border-line bg-white p-5 shadow-sm">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-sm font-semibold text-ink">
                    Decision &amp; approval
                  </h2>
                  <p className="mt-1 text-[11px] text-muted">
                    Recommended:{" "}
                    <span className="font-semibold capitalize text-ink">
                      {humanize(review.automated_recommendation)}
                    </span>
                    . A confirmation is required before recording.
                  </p>
                </div>
                <span className="rounded-full bg-[#edf8f6] px-2.5 py-1 text-[10px] font-semibold text-[#177e76]">
                  Officer review
                </span>
              </div>
              <div className="mt-4 grid grid-cols-2 gap-2">
                {officerDecisions.map((decision) => {
                  const isRecommended =
                    decision.value === review.automated_recommendation;
                  return (
                    <button
                      key={decision.value}
                      type="button"
                      onClick={() => {
                        setDecisionDialog(decision.value);
                        setDecisionReason("");
                        setDecisionError(null);
                        setDecisionNotice("");
                      }}
                      className={`rounded-lg border p-3 text-left transition hover:border-teal/50 hover:bg-[#f7fbfa] ${
                        isRecommended
                          ? "border-[#b9dbd7] bg-[#f7fbfa]"
                          : "border-line bg-white"
                      }`}
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-ink">
                          {decision.label}
                        </span>
                        {isRecommended ? (
                          <span className="rounded-full bg-[#dff0ed] px-1.5 py-0.5 text-[9px] font-bold text-[#177e76]">
                            Recommended
                          </span>
                        ) : null}
                      </span>
                      <span className="mt-1 block text-[10px] leading-4 text-muted">
                        {decision.description}
                      </span>
                    </button>
                  );
                })}
              </div>
              {decisionNotice ? (
                <p
                  role="status"
                  className="mt-3 flex items-center gap-2 rounded-lg bg-[#edf8f0] px-3 py-2 text-[11px] font-medium text-[#287346]"
                >
                  <CheckCircle2 size={14} />
                  {decisionNotice}
                </p>
              ) : null}
            </section>
          ) : job?.status === "ready" ? (
            <section className="rounded-xl border border-line bg-white p-5 shadow-sm">
              <h2 className="text-sm font-semibold text-ink">
                Decision &amp; approval
              </h2>
              {reviewError ? (
                <InlineError
                  error={reviewError}
                  fallback="The review packet is unavailable; decisions are disabled."
                  onRetry={refresh}
                />
              ) : (
                <p className="mt-2 text-xs text-muted">
                  Loading review recommendation and decision options…
                </p>
              )}
            </section>
          ) : null}

          {claim ? (
            <CoreSubmissionPanel
              submissions={coreSubmissions}
              error={coreError}
              onRetry={() =>
                setCoreRefreshVersion((version) => version + 1)
              }
            />
          ) : null}

          {review?.unresolved_reasons.length ? (
            <section className="rounded-xl border border-amber-200 bg-amber-50 p-4">
              <h2 className="flex items-center gap-2 text-xs font-semibold text-amber-900">
                <ShieldAlert size={15} />
                Needs officer attention
              </h2>
              <ul className="mt-2 space-y-1 text-[11px] leading-5 text-amber-900">
                {review.unresolved_reasons.map((reason, index) => (
                  <li key={`${index}-${reason}`}>{reason}</li>
                ))}
              </ul>
            </section>
          ) : null}

          {conflicts.length > 0 ? (
            <section className="rounded-xl border border-rose-200 bg-rose-50 p-4">
              <h2 className="flex items-center gap-2 text-xs font-semibold text-rose-900">
                <AlertCircle size={15} />
                Conflicting extracted evidence
              </h2>
              <p className="mt-1 text-[11px] leading-5 text-rose-800">
                These fields have multiple or inconsistent source values and
                should not be treated as verified.
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {conflicts.map((field) => (
                  <span
                    key={field}
                    className="rounded-full bg-white px-2 py-1 text-[10px] font-semibold text-rose-800"
                  >
                    {humanize(field)}
                  </span>
                ))}
              </div>
            </section>
          ) : null}

          <details open className="rounded-xl border border-line bg-white shadow-sm">
            <summary className="cursor-pointer list-none border-b border-line px-5 py-4">
              <SectionHeading
                title="Extracted claim information"
                subtitle="Values retain their source and extraction provenance"
              />
            </summary>
            <div className="divide-y divide-line px-5">
              {currentEvidence ? (
                <>
                  {currentEvidence.bill_review_required ? (
                    <div className="my-4 rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
                      <p className="font-semibold">
                        Bill amount requires officer review
                      </p>
                      {currentEvidence.bill_amount_confidence !== null ? (
                        <p className="mt-1">
                          Candidate confidence{" "}
                          {Math.round(
                            currentEvidence.bill_amount_confidence * 100,
                          )}
                          %
                        </p>
                      ) : null}
                      <ul className="mt-1 list-disc pl-4">
                        {currentEvidence.bill_review_reasons.map((reason) => (
                          <li key={reason}>{reason}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {evidenceFields.map((field) => (
                    <EvidenceFieldRow
                      key={field.label}
                      label={field.label}
                      candidates={field.getCandidates(currentEvidence)}
                      onSourceSelect={selectSource}
                    />
                  ))}
                  <BillItems
                    items={currentEvidence.bill_line_items ?? []}
                    onSourceSelect={selectSource}
                  />
                  <FinancialChecks
                    validations={currentEvidence.financial_validations}
                    onSourceSelect={selectSource}
                  />
                </>
              ) : (
                <div className="py-6 text-xs text-muted">
                  Extracted values will appear here when processing completes.
                </div>
              )}
            </div>
          </details>

          <details open className="rounded-xl border border-line bg-white shadow-sm">
            <summary className="cursor-pointer list-none border-b border-line px-5 py-4">
              <SectionHeading
                title="Policy reasoning"
                subtitle="Clause citations and supporting evidence from the review packet"
              />
            </summary>
            <div className="space-y-3 p-5">
              {reviewError ? (
                <InlineError
                  error={reviewError}
                  fallback="Policy reasoning could not be loaded."
                  onRetry={refresh}
                />
              ) : review?.policy_reasoning.length ? (
                review.policy_reasoning.map((reasoning, index) => (
                  <article
                    key={`${reasoning.provider_name ?? "local"}-${index}`}
                    className="rounded-lg border border-line bg-[#fbfcfd] p-3.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span
                        className={`rounded-full px-2 py-1 text-[10px] font-semibold ${
                          reasoning.status === "answered"
                            ? "bg-[#e8f5ec] text-[#348252]"
                            : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        {humanize(reasoning.status)}
                      </span>
                      <span className="text-[10px] text-muted">
                        {reasoning.provider_name
                          ? `${reasoning.provider_name}${reasoning.model_name ? ` · ${reasoning.model_name}` : ""}`
                          : "Deterministic fallback"}
                      </span>
                    </div>
                    {reasoning.reasoning ? (
                      <p className="mt-3 text-xs leading-5 text-slate-700">
                        {reasoning.reasoning}
                      </p>
                    ) : null}
                    {reasoning.uncertainty ? (
                      <p className="mt-2 text-[11px] leading-5 text-amber-800">
                        Uncertainty: {reasoning.uncertainty}
                      </p>
                    ) : null}
                    {reasoning.review_reasons.map((reason, reasonIndex) => (
                      <p
                        key={`${reasonIndex}-${reason}`}
                        className="mt-2 text-[11px] text-amber-800"
                      >
                        {reason}
                      </p>
                    ))}
                    <div className="mt-3 space-y-2">
                      {reasoning.citations.map((citation) => (
                        <div
                          key={`${citation.clause_id}-${citation.source_page}`}
                          className="rounded-md border border-[#e5e9ef] bg-white p-3"
                        >
                          <p className="text-[11px] font-semibold text-ink">
                            {citation.clause_id} · {citation.product_name} · p.
                            {citation.source_page}
                          </p>
                          <p className="mt-1 text-[10px] text-muted">
                            {citation.source_document}
                          </p>
                          <blockquote className="mt-2 border-l-2 border-teal/50 pl-3 text-[11px] leading-5 text-slate-600">
                            {citation.quotation}
                          </blockquote>
                          <p className="mt-2 text-[11px] leading-5 text-slate-700">
                            {citation.model_interpretation}
                          </p>
                          {citation.supporting_evidence.map((source) => (
                            <SourceButton
                              key={source.evidence_id}
                              filename={source.source_filename}
                              page={source.source_page}
                              onClick={selectSource}
                            >
                              Supporting evidence: {source.value}
                            </SourceButton>
                          ))}
                        </div>
                      ))}
                    </div>
                  </article>
                ))
              ) : !review ? (
                <EmptySection message="Loading the review packet…" />
              ) : (
                <EmptySection message="No policy reasoning was recorded for this claim." />
              )}
            </div>
          </details>

          <details open className="rounded-xl border border-line bg-white shadow-sm">
            <summary className="cursor-pointer list-none border-b border-line px-5 py-4">
              <SectionHeading
                title="Fraud and consistency signals"
                subtitle="Evidence indicators for review; not a fraud determination"
              />
            </summary>
            <div className="space-y-3 p-5">
              {currentSignals?.signals.length ? (
                currentSignals.signals.map((signal, index) => (
                  <article
                    key={`${signal.signal_type}-${index}`}
                    className="rounded-lg border border-line p-3.5"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-ink">
                        {humanize(signal.signal_type)}
                      </span>
                      <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] font-semibold text-slate-600">
                        {humanize(signal.severity)}
                      </span>
                      <span className="text-[10px] text-muted">
                        {humanize(signal.classification)}
                      </span>
                    </div>
                    <p className="mt-2 text-[11px] leading-5 text-slate-600">
                      {signal.reason}
                    </p>
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
                      {signal.supporting_evidence.map((source, sourceIndex) => (
                        <span
                          key={`${source.source_filename}-${sourceIndex}`}
                          className="text-[10px] text-muted"
                        >
                          {source.source_filename}
                          {source.field_name
                            ? ` · ${humanize(source.field_name)}`
                            : ""}
                          {source.page_number ? ` · p.${source.page_number}` : ""}
                          {source.confidence !== null
                            ? ` · ${formatPercent(source.confidence)}`
                            : ""}
                        </span>
                      ))}
                    </div>
                  </article>
                ))
              ) : (
                <EmptySection message="No fraud or consistency signals were reported." />
              )}
            </div>
          </details>

          <details open className="rounded-xl border border-line bg-white shadow-sm">
            <summary className="cursor-pointer list-none border-b border-line px-5 py-4">
              <SectionHeading
                title="Audit history"
                subtitle="Append-only officer review records"
              />
            </summary>
            <div className="space-y-3 p-5">
              {historyError ? (
                <InlineError
                  error={historyError}
                  fallback="Audit history could not be loaded."
                  onRetry={refresh}
                />
              ) : !historySnapshot || historySnapshot.jobId !== jobId ? (
                <EmptySection message="Loading audit history…" />
              ) : history.length ? (
                history.map((record) => (
                  <article
                    key={record.record_id}
                    className="rounded-lg border border-line p-3.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-xs font-semibold capitalize text-ink">
                        {humanize(record.decision)}
                        {record.overrides_automated_recommendation
                          ? " · recommendation overridden"
                          : ""}
                      </p>
                      <time
                        dateTime={record.timestamp}
                        className="text-[10px] text-muted"
                      >
                        {formatTimestamp(record.timestamp)}
                      </time>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-600">
                      Reviewed by {record.reviewer_id}
                    </p>
                    {record.reason ? (
                      <p className="mt-2 text-[11px] leading-5 text-slate-600">
                        {record.reason}
                      </p>
                    ) : null}
                  </article>
                ))
              ) : (
                <EmptySection message="No officer review records have been added." />
              )}
            </div>
          </details>
        </div>
      </div>
      {assignmentDialogOpen && user?.role === "admin" ? (
        <div
          className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/45 p-4"
          role="presentation"
        >
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="assign-claim-officer-title"
            className="w-full max-w-md rounded-xl border border-line bg-white p-5 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2
                  id="assign-claim-officer-title"
                  className="text-base font-semibold text-ink"
                >
                  Assign Officer
                </h2>
                <p className="mt-1 text-xs text-muted">
                  Grant a Claims Officer access to {claim.claim_id}.
                </p>
              </div>
              <button
                type="button"
                aria-label="Close assignment dialog"
                onClick={() => setAssignmentDialogOpen(false)}
                disabled={assignmentSubmitting}
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 disabled:opacity-50"
              >
                <X size={17} />
              </button>
            </div>

            {officerDirectoryLoading ? (
              <p
                role="status"
                className="mt-4 flex items-center gap-2 text-xs text-muted"
              >
                <LoaderCircle size={14} className="animate-spin" />
                Loading active Claims Officers…
              </p>
            ) : null}
            {currentOfficerDirectory?.status === "error" ? (
              <div className="mt-4">
                <InlineError
                  error={currentOfficerDirectory.error}
                  fallback="Active Claims Officers could not be loaded."
                  onRetry={() => {
                    setOfficerDirectoryVersion((version) => version + 1);
                  }}
                />
              </div>
            ) : null}
            {currentOfficerDirectory?.status === "ready" &&
            activeOfficers.length === 0 ? (
              <p
                role="status"
                className="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
              >
                No active Claims Officer accounts are available.
              </p>
            ) : null}
            {currentOfficerDirectory?.status === "ready" &&
            activeOfficers.length > 0 ? (
              <div className="mt-4">
                <label
                  htmlFor="claim-assignment-officer"
                  className="block text-xs font-semibold text-slate-700"
                >
                  Claims Officer
                </label>
                <select
                  id="claim-assignment-officer"
                  value={selectedOfficerId}
                  onChange={(event) => {
                    setSelectedOfficerId(event.target.value);
                    setAssignmentError(null);
                  }}
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line bg-white px-3 text-xs text-ink outline-none focus:border-teal"
                >
                  <option value="">Select an officer</option>
                  {activeOfficers.map((officer) => {
                    const alreadyAssigned = assignedOfficerUsernames.includes(
                      officer.username,
                    );
                    return (
                      <option
                        key={officer.user_id}
                        value={officer.user_id}
                        disabled={alreadyAssigned}
                      >
                        {officer.username}
                        {alreadyAssigned ? " (already assigned)" : ""}
                      </option>
                    );
                  })}
                </select>
                {activeOfficers.every((officer) =>
                  assignedOfficerUsernames.includes(officer.username),
                ) ? (
                  <p role="status" className="mt-2 text-[11px] text-muted">
                    All active Claims Officers already have access to this
                    claim.
                  </p>
                ) : null}
              </div>
            ) : null}
            {assignmentError ? (
              <div className="mt-3">
                <InlineError
                  error={assignmentError}
                  fallback="The officer could not be assigned to this claim."
                />
              </div>
            ) : null}

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setAssignmentDialogOpen(false)}
                disabled={assignmentSubmitting}
                className="h-9 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void confirmOfficerAssignment()}
                disabled={
                  assignmentSubmitting ||
                  !selectedOfficer ||
                  assignedOfficerUsernames.includes(
                    selectedOfficer?.username ?? "",
                  ) ||
                  currentOfficerDirectory?.status !== "ready"
                }
                className="inline-flex h-9 items-center gap-2 rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {assignmentSubmitting ? (
                  <LoaderCircle size={14} className="animate-spin" />
                ) : (
                  <UserRoundCheck size={14} />
                )}
                {assignmentSubmitting ? "Assigning…" : "Confirm assignment"}
              </button>
            </div>
          </section>
        </div>
      ) : null}
      {decisionDialog ? (
        <div
          className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/45 p-4"
          role="presentation"
        >
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="confirm-officer-decision"
            className="w-full max-w-md rounded-xl border border-line bg-white p-5 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2
                  id="confirm-officer-decision"
                  className="text-base font-semibold text-ink"
                >
                  Confirm decision
                </h2>
                <p className="mt-1 text-xs text-muted">
                  This will append the decision to the audit history.
                </p>
              </div>
              <button
                type="button"
                aria-label="Close confirmation"
                onClick={() => setDecisionDialog(null)}
                disabled={decisionSubmitting}
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 disabled:opacity-50"
              >
                <X size={17} />
              </button>
            </div>
            <div className="mt-4 rounded-lg bg-slate-50 p-3 text-xs">
              <p>
                Decision:{" "}
                <strong className="capitalize">{humanize(decisionDialog)}</strong>
              </p>
              <p className="mt-1 text-muted">
                Recommendation: {humanize(review?.automated_recommendation ?? "")}
              </p>
            </div>
            {isDecisionOverride ? (
              <label className="mt-4 block text-xs font-semibold text-slate-700">
                Override reason <span className="text-rose-600">*</span>
                <textarea
                  autoFocus
                  required
                  value={decisionReason}
                  onChange={(event) => setDecisionReason(event.target.value)}
                  rows={4}
                  maxLength={2000}
                  placeholder="Explain why this decision differs from the recommendation."
                  className="mt-1.5 block w-full resize-y rounded-lg border border-line px-3 py-2 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
            ) : (
              <p className="mt-4 text-xs leading-5 text-muted">
                This decision matches the recommendation. You can confirm
                without an override reason.
              </p>
            )}
            {decisionError ? (
              <div className="mt-3">
                <InlineError
                  error={decisionError}
                  fallback="The decision could not be recorded."
                />
              </div>
            ) : null}
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setDecisionDialog(null)}
                disabled={decisionSubmitting}
                className="h-9 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void confirmDecision()}
                disabled={
                  decisionSubmitting ||
                  (isDecisionOverride && !decisionReason.trim())
                }
                className="inline-flex h-9 items-center gap-2 rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {decisionSubmitting ? (
                  <LoaderCircle size={14} className="animate-spin" />
                ) : (
                  <CircleCheck size={14} />
                )}
                {decisionSubmitting ? "Recording…" : "Confirm decision"}
              </button>
            </div>
          </section>
        </div>
      ) : null}
    </div>
  );

  function selectSource(filename: string, page: number) {
    setActiveFilename(filename);
    setActivePage(page);
  }
}

function CoreSubmissionPanel({
  submissions,
  error,
  onRetry,
}: {
  submissions: CoreSubmissionStatus[] | null;
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <section className="rounded-xl border border-line bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">
            Starr Core submission
          </h2>
          <p className="mt-1 text-[11px] text-muted">
            Delivery status from the durable decision outbox
          </p>
        </div>
        <button
          type="button"
          onClick={onRetry}
          aria-label="Refresh Core submission status"
          className="rounded-md border border-line p-2 text-slate-500 hover:bg-slate-50"
        >
          <RefreshCw size={14} />
        </button>
      </div>
      {error ? (
        <div className="mt-3">
          <InlineError
            error={error}
            fallback="Core submission status could not be loaded."
            onRetry={onRetry}
          />
        </div>
      ) : submissions === null ? (
        <div className="mt-3 flex items-center gap-2 text-xs text-muted">
          <LoaderCircle size={14} className="animate-spin" />
          Loading submission status…
        </div>
      ) : submissions.length === 0 ? (
        <EmptySection message="No Core decision submissions are recorded for this claim." />
      ) : (
        <div className="mt-4 space-y-3">
          {submissions.map((submission) => (
            <article
              key={submission.submission_id}
              className="rounded-lg border border-line bg-[#fbfcfd] p-3.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span
                  className={`rounded-full px-2.5 py-1 text-[10px] font-semibold ${coreStatusStyle(submission.status)}`}
                >
                  {humanize(submission.status)}
                </span>
                <span className="text-[10px] font-medium text-slate-600">
                  {submission.attempt_count} attempt
                  {submission.attempt_count === 1 ? "" : "s"}
                </span>
              </div>
              <dl className="mt-3 grid gap-x-4 gap-y-2 text-[11px] sm:grid-cols-2">
                <div>
                  <dt className="text-muted">Core reference</dt>
                  <dd className="mt-0.5 break-all font-medium text-ink">
                    {submission.core_reference_number ?? "Not assigned"}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted">Created</dt>
                  <dd className="mt-0.5 text-slate-700">
                    <time dateTime={submission.created_at}>
                      {formatTimestamp(submission.created_at)}
                    </time>
                  </dd>
                </div>
                <div>
                  <dt className="text-muted">Last updated</dt>
                  <dd className="mt-0.5 text-slate-700">
                    <time dateTime={submission.updated_at}>
                      {formatTimestamp(submission.updated_at)}
                    </time>
                  </dd>
                </div>
              </dl>
              {submission.last_error ? (
                <p className="mt-3 rounded-md border border-rose-100 bg-rose-50 px-3 py-2 text-[11px] leading-5 text-rose-800">
                  <span className="font-semibold">Last error: </span>
                  {submission.last_error}
                </p>
              ) : null}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

function coreStatusStyle(status: string): string {
  switch (status) {
    case "submitted":
      return "bg-[#e8f5ec] text-[#348252]";
    case "queued":
      return "bg-slate-100 text-slate-600";
    case "processing":
      return "bg-blue-100 text-blue-700";
    case "failed":
    case "blocked":
      return "bg-rose-100 text-rose-700";
    default:
      return "bg-amber-100 text-amber-800";
  }
}

function UploadPanel({
  claim,
  selectedFiles,
  selectedUploadIndex,
  network,
  uploading,
  error,
  notice,
  onFilesSelected,
  onSelectUpload,
  onNetworkChange,
  onSubmit,
}: {
  claim: ClaimsQueueItem;
  selectedFiles: File[];
  selectedUploadIndex: number;
  network: "unknown" | "network" | "non-network";
  uploading: boolean;
  error: unknown;
  notice: string;
  onFilesSelected: (event: ChangeEvent<HTMLInputElement>) => void;
  onSelectUpload: (index: number) => void;
  onNetworkChange: (network: "unknown" | "network" | "non-network") => void;
  onSubmit: () => void;
}) {
  return (
    <section className="rounded-xl border border-line bg-white p-5 shadow-sm">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">Add claim documents</h2>
          <p className="mt-1 text-[11px] leading-5 text-muted">
            Upload one or more PDF or JPEG files. Existing documents are
            retained; the new files are processed as a new claim job.
          </p>
        </div>
        <FileUp size={18} className="text-[#27857e]" />
      </div>
      <label className="mt-4 flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-[#b8d7d4] bg-[#f7fbfa] px-4 py-5 text-center transition hover:bg-[#eff8f6]">
        <Upload size={19} className="text-[#27857e]" />
        <span className="mt-2 text-xs font-semibold text-ink">
          Choose multiple documents
        </span>
        <span className="mt-1 text-[10px] text-muted">
          PDF or JPEG; server-side limits are enforced
        </span>
        <input
          type="file"
          accept=".pdf,.jpg,.jpeg,application/pdf,image/jpeg"
          multiple
          onChange={onFilesSelected}
          className="sr-only"
        />
      </label>

      {selectedFiles.length > 0 ? (
        <div className="mt-3 space-y-2">
          <p className="text-[11px] font-semibold text-slate-600">
            {selectedFiles.length} file{selectedFiles.length === 1 ? "" : "s"} selected
          </p>
          <div className="max-h-24 space-y-1 overflow-y-auto">
            {selectedFiles.map((file, index) => (
              <button
                key={`${file.name}-${file.size}-${index}`}
                onClick={() => onSelectUpload(index)}
                className={`block w-full truncate rounded px-2 py-1 text-left text-[10px] ${
                  index === selectedUploadIndex
                    ? "bg-[#edf8f6] font-semibold text-[#177e76]"
                    : "text-slate-600 hover:bg-slate-50"
                }`}
              >
                {file.name} · {formatBytes(file.size)}
              </button>
            ))}
          </div>
        </div>
      ) : null}

      <label className="mt-4 block text-[10px] font-semibold uppercase tracking-wide text-slate-500">
        Hospital network status
        <select
          value={network}
          onChange={(event) => {
            const value = event.target.value;
            onNetworkChange(
              value === "network" || value === "non-network"
                ? value
                : "unknown",
            );
          }}
          className="mt-1.5 block h-9 w-full rounded-lg border border-line bg-white px-3 text-xs font-normal normal-case tracking-normal text-ink"
        >
          <option value="unknown">Unknown / not provided</option>
          <option value="network">Network hospital</option>
          <option value="non-network">Non-network hospital</option>
        </select>
      </label>

      {error ? (
        <div className="mt-3">
          <InlineError
            error={error}
            fallback="Documents could not be uploaded."
          />
        </div>
      ) : null}
      {notice ? (
        <p className="mt-3 flex items-center gap-2 text-[11px] text-[#24734b]">
          <CheckCircle2 size={14} />
          {notice}
        </p>
      ) : null}

      <button
        type="button"
        onClick={onSubmit}
        disabled={!selectedFiles.length || uploading}
        className="mt-4 inline-flex h-9 w-full items-center justify-center gap-2 rounded-lg bg-[#168c84] px-3 text-xs font-semibold text-white transition hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-50"
      >
        {uploading ? (
          <LoaderCircle size={14} className="animate-spin" />
        ) : (
          <Upload size={14} />
        )}
        {uploading ? "Uploading…" : "Upload and process"}
      </button>
      <p className="mt-2 text-center text-[10px] text-muted">
        Uploading to claim {claim.claim_id}
      </p>
    </section>
  );
}

function EvidenceFieldRow({
  label,
  candidates,
  onSourceSelect,
}: {
  label: string;
  candidates: EvidenceCandidate[] | null;
  onSourceSelect: (filename: string, page: number) => void;
}) {
  return (
    <div className="py-3.5">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-muted">
        {label}
      </p>
      {candidates?.length ? (
        <div className="mt-2 space-y-2">
          {candidates.map((candidate, index) => (
            <div
              key={`${candidate.source_filename}-${candidate.page_number}-${index}`}
              className="rounded-lg bg-[#fafbfd] p-3"
            >
              <p className="break-words text-xs font-medium text-ink">
                {candidate.extracted_value}
              </p>
              <Provenance
                filename={candidate.source_filename}
                page={candidate.page_number}
                method={candidate.extraction_method}
                confidence={candidate.confidence}
                candidateConfidence={candidate.candidate_confidence}
                onClick={onSourceSelect}
              />
              {candidate.supporting_text ? (
                <p className="mt-2 text-[10px] leading-4 text-slate-500">
                  “{candidate.supporting_text}”
                </p>
              ) : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="mt-1 text-xs text-slate-400">Not extracted</p>
      )}
    </div>
  );
}

function BillItems({
  items,
  onSourceSelect,
}: {
  items: BillLineItemEvidence[];
  onSourceSelect: (filename: string, page: number) => void;
}) {
  return (
    <div className="py-3.5">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-muted">
        Bill line items
      </p>
      {items.length ? (
        <div className="mt-2 space-y-2">
          {items.map((item, index) => (
            <div
              key={`${item.source_filename}-${item.page_number}-${index}`}
              className="rounded-lg bg-[#fafbfd] p-3"
            >
              <div className="flex justify-between gap-3 text-xs">
                <span className="font-medium text-ink">{item.description}</span>
                <span className="shrink-0 font-semibold text-ink">
                  {formatMoney(item.amount)}
                </span>
              </div>
              <Provenance
                filename={item.source_filename}
                page={item.page_number}
                method={item.extraction_method}
                confidence={item.confidence}
                candidateConfidence={item.candidate_confidence}
                onClick={onSourceSelect}
              />
              {item.supporting_text ? (
                <p className="mt-2 text-[10px] leading-4 text-slate-500">
                  “{item.supporting_text}”
                </p>
              ) : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="mt-1 text-xs text-slate-400">No line items extracted</p>
      )}
    </div>
  );
}

function FinancialChecks({
  validations,
  onSourceSelect,
}: {
  validations: NonNullable<
    ClaimStatusResponse["evidence"]
  >["financial_validations"];
  onSourceSelect: (filename: string, page: number) => void;
}) {
  if (!validations.length) return null;
  return (
    <div className="py-3.5">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-muted">
        Financial reconciliation
      </p>
      <div className="mt-2 space-y-2">
        {validations.map((validation, index) => (
          <div
            key={`${validation.total_source_filename}-${validation.total_page_number}-${index}`}
            className="rounded-lg bg-[#fafbfd] p-3 text-[11px] text-slate-600"
          >
            <p>
              Line items {formatMoney(validation.line_item_sum)} · total billed{" "}
              {formatMoney(validation.total_billed)} · difference{" "}
              {formatMoney(validation.difference)}
            </p>
            <p className="mt-1">
              {validation.reconciliation_basis.replaceAll("_", " ")}
              {validation.calculated_total !== null
                ? ` · calculated ${formatMoney(validation.calculated_total)}`
                : ""}
            </p>
            <p
              className={`mt-1 font-semibold ${
                validation.has_discrepancy ? "text-rose-700" : "text-[#348252]"
              }`}
            >
              {validation.has_discrepancy
                ? "Discrepancy reported"
                : "No discrepancy reported"}
            </p>
            <SourceButton
              filename={validation.total_source_filename}
              page={validation.total_page_number}
              onClick={onSourceSelect}
            >
              Total source
            </SourceButton>
          </div>
        ))}
      </div>
    </div>
  );
}

function Provenance({
  filename,
  page,
  method,
  confidence,
  candidateConfidence,
  onClick,
}: {
  filename: string;
  page: number;
  method: string;
  confidence: number | null;
  candidateConfidence?: number | null;
  onClick: (filename: string, page: number) => void;
}) {
  return (
    <button
      onClick={() => onClick(filename, page)}
      className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-left text-[10px] text-[#277d76] hover:underline"
    >
      <span>{filename} · page {page}</span>
      <span>· {humanize(method)}</span>
      <span>· confidence {formatPercent(confidence)}</span>
      {candidateConfidence !== undefined &&
      candidateConfidence !== null ? (
        <span>· amount confidence {formatPercent(candidateConfidence)}</span>
      ) : null}
    </button>
  );
}

function SourceButton({
  filename,
  page,
  onClick,
  children,
}: {
  filename: string;
  page: number;
  onClick: (filename: string, page: number) => void;
  children: ReactNode;
}) {
  return (
    <button
      onClick={() => onClick(filename, page)}
      className="mt-2 block text-left text-[10px] text-[#277d76] hover:underline"
    >
      {children} · {filename} · page {page}
    </button>
  );
}

function SectionHeading({
  title,
  subtitle,
}: {
  title: string;
  subtitle: string;
}) {
  return (
    <>
      <h2 className="text-sm font-semibold text-ink">{title}</h2>
      <p className="mt-1 text-[11px] text-muted">{subtitle}</p>
    </>
  );
}

function EmptySection({ message }: { message: string }) {
  return <p className="py-3 text-xs text-muted">{message}</p>;
}

function StatusBadge({ status }: { status: ClaimStatusResponse["status"] }) {
  const styles: Record<ClaimStatusResponse["status"], string> = {
    queued: "bg-slate-100 text-slate-600",
    processing: "bg-blue-100 text-blue-700",
    ready: "bg-[#e8f5ec] text-[#348252]",
    failed: "bg-rose-100 text-rose-700",
  };
  return (
    <span
      className={`rounded-full px-2.5 py-1 text-[10px] font-semibold ${styles[status]}`}
    >
      {humanize(status)}
    </span>
  );
}

function InlineError({
  error,
  fallback,
  onRetry,
}: {
  error: unknown;
  fallback: string;
  onRetry?: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-[11px] text-rose-800">
      <span className="flex items-center gap-2">
        <AlertCircle size={14} />
        {errorText(error, fallback)}
      </span>
      {onRetry ? (
        <button
          onClick={onRetry}
          className="font-semibold text-rose-900 underline underline-offset-2"
        >
          Retry
        </button>
      ) : null}
    </div>
  );
}

function WorkspaceLoading() {
  return (
    <div className="space-y-5" aria-label="Loading claim review">
      <div className="h-8 w-40 animate-pulse rounded bg-slate-200" />
      <div className="grid gap-5 xl:grid-cols-2">
        <div className="h-[620px] animate-pulse rounded-xl bg-slate-200" />
        <div className="space-y-4">
          <div className="h-36 animate-pulse rounded-xl bg-slate-200" />
          <div className="h-64 animate-pulse rounded-xl bg-slate-200" />
        </div>
      </div>
    </div>
  );
}

function WorkspaceError({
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
    <section className="flex min-h-[360px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center shadow-sm">
      <span className="flex size-11 items-center justify-center rounded-full bg-rose-50 text-rose-600">
        <AlertCircle size={20} />
      </span>
      <h1 className="mt-4 text-base font-semibold text-ink">
        {needsLogin
          ? "Sign in to review this claim"
          : forbidden
            ? "You cannot access this claim"
            : "Claim details could not load"}
      </h1>
      <p className="mt-2 max-w-md text-xs leading-5 text-muted">
        {needsLogin
          ? "Your session is missing or expired. Sign in with an authorized Claims Officer or Admin account."
          : forbidden
            ? "The backend did not authorize this account to access the claim."
            : message}
      </p>
      <div className="mt-5 flex gap-2">
        {needsLogin ? (
          <Link
            href="/login"
            className="inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white"
          >
            Sign in
          </Link>
        ) : !forbidden ? (
          <button
            onClick={onRetry}
            className="inline-flex h-9 items-center gap-2 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600"
          >
            <RefreshCw size={13} />
            Try again
          </button>
        ) : null}
        <Link
          href="/claims"
          className="inline-flex h-9 items-center rounded-lg border border-line px-3 text-xs font-semibold text-slate-600"
        >
          Return to queue
        </Link>
      </div>
    </section>
  );
}

function isPdf(filename: string): boolean {
  return filename.toLowerCase().endsWith(".pdf");
}

function formatPercent(value: number | null): string {
  return value === null ? "Unavailable" : `${Math.round(value * 100)}%`;
}

function formatMoney(value: string | number | null): string {
  if (value === null) return "Unavailable";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  }).format(amount);
}

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function humanize(value: string): string {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
