import type { ReactNode } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import {
  beforeEach,
  describe,
  expect,
  afterEach,
  it,
  vi,
} from "vitest";
import { ClaimReviewWorkspace } from "@/components/claim-review-workspace";
import {
  assignClaimAccess,
  listAdminUsers,
} from "@/lib/api/admin-users";
import { getCoreSubmissions } from "@/lib/api/core-submissions";
import { listClaims } from "@/lib/api/claims";
import {
  getClaimReviewHistory,
  getClaimReviewPacket,
  getClaimStatus,
} from "@/lib/api/claim-review";
import type { AuthUser } from "@/lib/api/auth";
import { useAuth } from "@/lib/auth/auth-provider";

vi.mock("next/link", () => ({
  default: ({
    children,
    href,
  }: {
    children: ReactNode;
    href: string;
  }) => <a href={href}>{children}</a>,
}));

vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: vi.fn() }));
vi.mock("@/lib/api/admin-users", () => ({
  assignClaimAccess: vi.fn(),
  listAdminUsers: vi.fn(),
}));
vi.mock("@/lib/api/claims", () => ({ listClaims: vi.fn() }));
vi.mock("@/lib/api/core-submissions", () => ({
  getCoreSubmissions: vi.fn(),
}));
vi.mock("@/lib/api/claim-review", () => ({
  getClaimDocument: vi.fn(),
  getClaimReviewHistory: vi.fn(),
  getClaimReviewPacket: vi.fn(),
  getClaimStatus: vi.fn(),
  submitOfficerDecision: vi.fn(),
  uploadClaimDocuments: vi.fn(),
}));

const claimId = "CLM001";
let assignedOfficers: string[] = [];

const activeOfficer: AuthUser = {
  user_id: "officer-active",
  username: "Active Officer",
  role: "claims_officer",
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
};
const inactiveOfficer: AuthUser = {
  ...activeOfficer,
  user_id: "officer-inactive",
  username: "Inactive Officer",
  is_active: false,
};
const adminUser: AuthUser = {
  ...activeOfficer,
  user_id: "admin-1",
  username: "Admin",
  role: "admin",
};

function setCurrentUser(user: AuthUser) {
  vi.mocked(useAuth).mockReturnValue({
    user,
    isLoading: false,
    login: async () => {},
    logout: async () => {},
  });
}

function renderWorkspace(user = adminUser) {
  setCurrentUser(user);
  return render(<ClaimReviewWorkspace claimId={claimId} />);
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((settle) => {
    resolve = settle;
  });
  return { promise, resolve };
}

describe("ClaimReviewWorkspace officer assignment", () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    assignedOfficers = [];
    vi.mocked(listClaims).mockImplementation(async () => ({
      items: [
        {
          job_id: "job-1",
          claim_id: claimId,
          patient_name: "Patient",
          hospital_name: "Hospital",
          policy_number: "POL-001",
          admission_date: null,
          status: "failed",
          assigned_officers: [...assignedOfficers],
        },
      ],
      total: 1,
      page: 1,
      page_size: 100,
      total_pages: 1,
    }));
    vi.mocked(getClaimStatus).mockResolvedValue({
      job_id: "job-1",
      status: "failed",
      evidence: null,
      fraud_signals: null,
      claim_type: null,
      page_classifications: [],
      processing_error: "Test processing failure",
      attempt_count: 1,
      progress_stage: "failed",
      progress_completed: 0,
      progress_total: 1,
    });
    vi.mocked(getCoreSubmissions).mockResolvedValue([]);
    vi.mocked(listAdminUsers).mockResolvedValue([activeOfficer, inactiveOfficer]);
    vi.mocked(assignClaimAccess).mockImplementation(async (userId) => {
      if (userId === activeOfficer.user_id) {
        assignedOfficers = [activeOfficer.username];
      }
    });
  });

  it("loads active officers, confirms assignment, and refreshes the claim summary", async () => {
    const directory = deferred<AuthUser[]>();
    vi.mocked(listAdminUsers).mockReturnValue(directory.promise);
    renderWorkspace();

    await screen.findByRole("heading", { name: claimId });
    fireEvent.click(screen.getByRole("button", { name: "Assign Officer" }));
    expect(
      screen.getByText("Loading active Claims Officers…"),
    ).not.toBeNull();
    await act(async () => {
      directory.resolve([activeOfficer, inactiveOfficer, adminUser]);
      await directory.promise;
    });

    const selector = await screen.findByLabelText("Claims Officer");
    expect(
      screen.getByRole("option", { name: "Active Officer" }),
    ).not.toBeNull();
    expect(
      screen.queryByRole("option", { name: "Inactive Officer" }),
    ).toBeNull();
    expect(screen.queryByRole("option", { name: "Admin" })).toBeNull();

    fireEvent.change(selector, { target: { value: activeOfficer.user_id } });
    fireEvent.click(
      screen.getByRole("button", { name: "Confirm assignment" }),
    );

    await waitFor(() => {
      expect(assignClaimAccess).toHaveBeenCalledWith(
        activeOfficer.user_id,
        claimId,
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Active Officer", { exact: true })).not.toBeNull();
    });
    expect(listClaims).toHaveBeenCalledTimes(2);
  });

  it("does not render assignment controls for Claims Officers", async () => {
    renderWorkspace({
      ...activeOfficer,
      username: "Claims Officer",
    });

    await screen.findByRole("heading", { name: claimId });
    expect(
      screen.queryByRole("button", { name: "Assign Officer" }),
    ).toBeNull();
    expect(listAdminUsers).not.toHaveBeenCalled();
  });

  it("shows an empty state when no active Claims Officers are available", async () => {
    vi.mocked(listAdminUsers).mockResolvedValue([inactiveOfficer, adminUser]);
    renderWorkspace();

    await screen.findByRole("heading", { name: claimId });
    fireEvent.click(screen.getByRole("button", { name: "Assign Officer" }));

    expect(
      await screen.findByText(
        "No active Claims Officer accounts are available.",
      ),
    ).not.toBeNull();
    expect(
      screen.getByRole("button", { name: "Confirm assignment" }),
    ).toHaveProperty("disabled", true);
  });

  it("surfaces directory and assignment errors with a retry path", async () => {
    vi.mocked(listAdminUsers)
      .mockRejectedValueOnce(new Error("Directory unavailable"))
      .mockResolvedValueOnce([activeOfficer]);
    vi.mocked(assignClaimAccess).mockRejectedValueOnce(
      new Error("Assignment denied"),
    );
    renderWorkspace();

    await screen.findByRole("heading", { name: claimId });
    fireEvent.click(screen.getByRole("button", { name: "Assign Officer" }));
    expect(await screen.findByText("Directory unavailable")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    fireEvent.change(await screen.findByLabelText("Claims Officer"), {
      target: { value: activeOfficer.user_id },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Confirm assignment" }),
    );
    expect(await screen.findByText("Assignment denied")).not.toBeNull();
  });

  it("shows patient-age evidence and its fraud-signal provenance", async () => {
    const evidence = {
      claim_id: claimId,
      patient_names: null,
      patient_ages: [
        {
          field_name: "patient_age",
          extracted_value: "42",
          normalized_value: "42",
          original_text: "Patient Age: 42",
          supporting_text: "Patient Age: 42",
          source_filename: "bill.pdf",
          page_number: 1,
          extraction_method: "pdf_text" as const,
          confidence: 0.98,
          candidate_confidence: null,
        },
        {
          field_name: "patient_age",
          extracted_value: "43",
          normalized_value: "43",
          original_text: "Age: 43",
          supporting_text: "Age: 43",
          source_filename: "discharge.pdf",
          page_number: 1,
          extraction_method: "pdf_text" as const,
          confidence: 0.98,
          candidate_confidence: null,
        },
      ],
      hospital_names: null,
      admission_dates: null,
      discharge_dates: null,
      diagnoses: null,
      doctor_names: null,
      bill_line_items: null,
      total_billed: null,
      bill_subtotals: null,
      bill_discounts: null,
      bill_taxes: null,
      bill_advances: null,
      invoice_numbers: null,
      policy_products: null,
      conflicting_fields: ["patient_age"],
      financial_validations: [],
      bill_review_required: false,
      bill_review_reasons: [],
      bill_amount_confidence: null,
    };
    const fraudSignals = {
      claim_id: claimId,
      signals: [
        {
          signal_type: "patient_detail_conflict",
          severity: "medium" as const,
          classification: "possible_anomaly" as const,
          reason: "Different patient-age candidates need review.",
          supporting_evidence: [
            {
              source_filename: "bill.pdf",
              claim_id: claimId,
              field_name: "patient_age",
              page_number: 1,
              extraction_method: "pdf_text" as const,
              confidence: 0.98,
              document_sha256: null,
            },
            {
              source_filename: "discharge.pdf",
              claim_id: claimId,
              field_name: "patient_age",
              page_number: 1,
              extraction_method: "pdf_text" as const,
              confidence: 0.98,
              document_sha256: null,
            },
          ],
        },
      ],
    };
    vi.mocked(listClaims).mockResolvedValue({
      items: [
        {
          job_id: "job-1",
          claim_id: claimId,
          patient_name: "Synthetic Person",
          hospital_name: "Synthetic Hospital",
          policy_number: "POL-001",
          admission_date: null,
          status: "ready",
          assigned_officers: [],
        },
      ],
      total: 1,
      page: 1,
      page_size: 100,
      total_pages: 1,
    });
    vi.mocked(getClaimStatus).mockResolvedValue({
      job_id: "job-1",
      status: "ready",
      evidence,
      fraud_signals: fraudSignals,
      claim_type: "hospitalization",
      page_classifications: [],
      processing_error: null,
      attempt_count: 1,
      progress_stage: "complete",
      progress_completed: 5,
      progress_total: 5,
    });
    vi.mocked(getClaimReviewPacket).mockResolvedValue({
      claim_id: claimId,
      evidence,
      evidence_provenance: evidence.patient_ages,
      conflicts: ["patient_age"],
      fraud_signals: fraudSignals,
      adjudication: {
        decision: "review",
        adjudication_result: null,
        review_reasons: ["Conflicting patient-age candidates."],
      },
      automated_recommendation: "query",
      adjudication_explanations: [],
      policy_reasoning: [],
      claim_type: "hospitalization",
      rules_version: "m6",
      network_status: null,
      unresolved_reasons: ["Conflicting patient-age candidates."],
      page_classifications: [],
    });
    vi.mocked(getClaimReviewHistory).mockResolvedValue([]);

    renderWorkspace();

    expect(await screen.findByText("Patient age", { exact: true })).not.toBeNull();
    expect(screen.getByText("42", { exact: true })).not.toBeNull();
    expect(screen.getByText("43", { exact: true })).not.toBeNull();
    expect(
      await screen.findByText(/bill\.pdf · Patient Age · p\.1/),
    ).not.toBeNull();
    expect(
      screen.getByText("Different patient-age candidates need review."),
    ).not.toBeNull();
  });
});
