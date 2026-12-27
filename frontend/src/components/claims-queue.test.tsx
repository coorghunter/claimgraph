import type { ReactNode } from "react";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ClaimsQueue } from "@/components/claims-queue";
import {
  assignClaimAccess,
  listAdminUsers,
} from "@/lib/api/admin-users";
import { listClaims } from "@/lib/api/claims";
import { getClaimStatus } from "@/lib/api/claim-review";
import {
  previewClaimRegistration,
  registerClaim,
} from "@/lib/api/claim-registration";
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
vi.mock("@/lib/api/claim-review", () => ({ getClaimStatus: vi.fn() }));
vi.mock("@/lib/api/claim-registration", () => ({
  previewClaimRegistration: vi.fn(),
  registerClaim: vi.fn(),
}));

const admin: AuthUser = {
  user_id: "admin-1",
  username: "Admin",
  role: "admin",
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
};
const officer: AuthUser = {
  ...admin,
  user_id: "officer-1",
  username: "Claims Officer",
  role: "claims_officer",
};
const preview = {
  policy_numbers: [
    {
      value: "POL-001",
      original_text: "POL-001",
      supporting_text: "Policy Number: POL-001",
      source_filename: "policy.pdf",
      page_number: 1,
      extraction_method: "pdf_text" as const,
      confidence: null,
    },
  ],
  patient_names: [
    {
      value: "Riya Sharma",
      original_text: "Riya Sharma",
      supporting_text: "Patient Name: Riya Sharma",
      source_filename: "policy.pdf",
      page_number: 1,
      extraction_method: "pdf_text" as const,
      confidence: null,
    },
  ],
  hospital_names: [],
  admission_dates: [],
  discharge_dates: [],
  document_issues: [],
};

function setCurrentUser(user: AuthUser) {
  vi.mocked(useAuth).mockReturnValue({
    user,
    isLoading: false,
    login: async () => {},
    logout: async () => {},
  });
}

describe("ClaimsQueue registration", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listClaims).mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 0,
    });
    vi.mocked(listAdminUsers).mockResolvedValue([officer]);
    vi.mocked(assignClaimAccess).mockResolvedValue();
    vi.mocked(getClaimStatus).mockResolvedValue({
      job_id: "job-registration",
      status: "ready",
      evidence: null,
      fraud_signals: null,
      claim_type: null,
      page_classifications: [],
      processing_error: null,
      attempt_count: 1,
      progress_stage: "complete",
      progress_completed: 5,
      progress_total: 5,
    });
  });

  afterEach(() => cleanup());

  it("keeps the registration action hidden from Claims Officers", async () => {
    setCurrentUser(officer);
    render(<ClaimsQueue />);

    await screen.findByText("No claims in this queue");
    expect(
      screen.queryByRole("button", { name: "Register New Claim" }),
    ).toBeNull();
  });

  it("previews metadata, registers multiple documents, and assigns the officer", async () => {
    setCurrentUser(admin);
    vi.mocked(previewClaimRegistration).mockResolvedValue(preview);
    vi.mocked(registerClaim).mockImplementation(
      async (_files, _metadata, onProgress) => {
        onProgress(100);
        return {
          claim_id: "CLM-GENERATED",
          job_id: "job-registration",
          status: "queued",
          status_url: "/api/claims/job-registration/status",
        };
      },
    );
    render(<ClaimsQueue />);

    fireEvent.click(
      await screen.findByRole("button", { name: "Register New Claim" }),
    );
    await screen.findByRole("option", { name: "Claims Officer" });
    const fileInput = document.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    const policy = new File(["policy"], "policy.pdf", {
      type: "application/pdf",
    });
    const bill = new File(["bill"], "bill.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [policy, bill] } });

    fireEvent.click(screen.getByRole("button", { name: "Analyze documents" }));
    await screen.findByText("POL-001");
    expect(screen.getByDisplayValue("Riya Sharma")).not.toBeNull();

    fireEvent.change(screen.getByRole("textbox", { name: /Patient name/ }), {
      target: { value: "Riya S. Sharma" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Register claim" }));

    await screen.findByText("Claim registered");
    expect(registerClaim).toHaveBeenCalledWith(
      [policy, bill],
      { patientName: "Riya S. Sharma" },
      expect.any(Function),
    );
    expect(assignClaimAccess).toHaveBeenCalledWith(
      "officer-1",
      "CLM-GENERATED",
    );
    expect(
      screen.getByRole("link", { name: "Open claim review workspace" }).getAttribute("href"),
    ).toBe("/claims/CLM-GENERATED");
    await waitFor(() => {
      expect(vi.mocked(listClaims).mock.calls.length).toBeGreaterThanOrEqual(
        2,
      );
    });
  });

  it("shows an empty state and blocks registration without active officers", async () => {
    setCurrentUser(admin);
    vi.mocked(listAdminUsers).mockResolvedValue([]);
    render(<ClaimsQueue />);

    fireEvent.click(
      await screen.findByRole("button", { name: "Register New Claim" }),
    );
    expect(
      await screen.findByText(/No active Claims Officers are available/),
    ).not.toBeNull();
    expect(
      screen.getByRole("button", { name: "Register claim" }).hasAttribute(
        "disabled",
      ),
    ).toBe(true);
  });
});
