import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AuthUser } from "@/lib/api/auth";
import { useAuth } from "@/lib/auth/auth-provider";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

const { replace } = vi.hoisted(() => ({ replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
}));
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: vi.fn(),
}));

const admin: AuthUser = {
  user_id: "admin-1",
  username: "Admin",
  role: "admin",
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
};

function setAuth(user: AuthUser | null, isLoading: boolean) {
  vi.mocked(useAuth).mockReturnValue({
    user,
    isLoading,
    login: async () => {},
    logout: async () => {},
  });
}

describe("WorkspaceAuthGate", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => cleanup());

  it("renders protected content for an authenticated user", () => {
    setAuth(admin, false);

    render(
      <WorkspaceAuthGate>
        <p>Protected workspace</p>
      </WorkspaceAuthGate>,
    );

    expect(screen.getByText("Protected workspace")).not.toBeNull();
    expect(replace).not.toHaveBeenCalled();
  });

  it("shows the session check and redirects when signed out", async () => {
    setAuth(null, false);

    render(
      <WorkspaceAuthGate>
        <p>Protected workspace</p>
      </WorkspaceAuthGate>,
    );

    expect(
      screen.getByText("Checking your ClaimGraph session…"),
    ).not.toBeNull();
    expect(screen.queryByText("Protected workspace")).toBeNull();
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });

  it("waits for session verification before redirecting", () => {
    setAuth(null, true);

    render(
      <WorkspaceAuthGate>
        <p>Protected workspace</p>
      </WorkspaceAuthGate>,
    );

    expect(
      screen.getByRole("status").textContent,
    ).toBe("Checking your ClaimGraph session…");
    expect(replace).not.toHaveBeenCalled();
  });
});
