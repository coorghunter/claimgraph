import { apiRequest } from "@/lib/api/client";
import type { AuthUser, UserRole } from "@/lib/api/auth";

export function listAdminUsers(signal?: AbortSignal): Promise<AuthUser[]> {
  return apiRequest<AuthUser[]>("/api/admin/users", { signal });
}

export function assignClaimAccess(
  userId: string,
  claimId: string,
): Promise<void> {
  return apiRequest<void>(
    `/api/admin/users/${encodeURIComponent(userId)}/claim-access`,
    {
      method: "POST",
      body: JSON.stringify({ claim_id: claimId }),
    },
  );
}

export function createAdminUser(submission: {
  username: string;
  password: string;
  role: UserRole;
}): Promise<AuthUser> {
  return apiRequest<AuthUser>("/api/admin/users", {
    method: "POST",
    body: JSON.stringify(submission),
  });
}

export function updateAdminUser(
  userId: string,
  update: { role?: UserRole; is_active?: boolean },
): Promise<AuthUser> {
  return apiRequest<AuthUser>(
    `/api/admin/users/${encodeURIComponent(userId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(update),
    },
  );
}

export function resetAdminUserPassword(
  userId: string,
  password: string,
): Promise<void> {
  return apiRequest<void>(
    `/api/admin/users/${encodeURIComponent(userId)}/password`,
    {
      method: "POST",
      body: JSON.stringify({ password }),
    },
  );
}
