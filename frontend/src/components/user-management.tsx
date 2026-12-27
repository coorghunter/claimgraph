"use client";

import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  UserPlus,
  UserRoundCheck,
  UserRoundX,
  Users,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/auth-provider";
import {
  createAdminUser,
  listAdminUsers,
  resetAdminUserPassword,
  updateAdminUser,
} from "@/lib/api/admin-users";
import type { AuthUser, UserRole } from "@/lib/api/auth";

type UserListState =
  | { version: number; status: "ready"; users: AuthUser[] }
  | { version: number; status: "error"; error: unknown };

type PendingUserAction =
  | { type: "role"; user: AuthUser; role: UserRole }
  | { type: "active"; user: AuthUser; isActive: boolean };

const roleLabels: Record<UserRole, string> = {
  admin: "Admin",
  claims_officer: "Claims Officer",
};
const noUsers: AuthUser[] = [];

export function UserManagement() {
  const { user, isLoading: authLoading, logout } = useAuth();
  const router = useRouter();
  const [listState, setListState] = useState<UserListState | null>(null);
  const [reloadVersion, setReloadVersion] = useState(0);
  const [search, setSearch] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [createUsername, setCreateUsername] = useState("");
  const [createRole, setCreateRole] = useState<UserRole>("claims_officer");
  const [createPassword, setCreatePassword] = useState("");
  const [createPasswordConfirm, setCreatePasswordConfirm] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [passwordUser, setPasswordUser] = useState<AuthUser | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [newPasswordConfirm, setNewPasswordConfirm] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [pendingAction, setPendingAction] =
    useState<PendingUserAction | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [operationBusy, setOperationBusy] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (user?.role !== "admin") return;
    const controller = new AbortController();
    void listAdminUsers(controller.signal)
      .then((users) => {
        if (!controller.signal.aborted) {
          setListState({
            version: reloadVersion,
            status: "ready",
            users,
          });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setListState({
            version: reloadVersion,
            status: "error",
            error,
          });
        }
      });
    return () => controller.abort();
  }, [reloadVersion, user?.role]);

  const currentList =
    listState?.version === reloadVersion ? listState : null;
  const users = currentList?.status === "ready" ? currentList.users : noUsers;
  const listError =
    currentList?.status === "error" ? currentList.error : null;
  const listLoading =
    user?.role === "admin" && currentList === null;
  const visibleUsers = useMemo(() => {
    const normalized = search.trim().toLocaleLowerCase();
    if (!normalized) return users;
    return users.filter(
      (account) =>
        account.username.toLocaleLowerCase().includes(normalized) ||
        roleLabels[account.role].toLocaleLowerCase().includes(normalized) ||
        (account.is_active ? "active" : "inactive").includes(normalized),
    );
  }, [search, users]);

  function closeCreateDialog() {
    setCreateOpen(false);
    setCreatePassword("");
    setCreatePasswordConfirm("");
    setCreateError(null);
  }

  function closePasswordDialog() {
    setPasswordUser(null);
    setNewPassword("");
    setNewPasswordConfirm("");
    setPasswordError(null);
  }

  async function submitCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCreateError(null);
    const username = createUsername.trim();
    if (username.length < 3 || username.length > 128) {
      setCreateError("Username must be between 3 and 128 characters.");
      return;
    }
    if (createPassword.length < 12 || createPassword.length > 1024) {
      setCreateError("Password must be between 12 and 1024 characters.");
      return;
    }
    if (createPassword !== createPasswordConfirm) {
      setCreateError("Passwords do not match.");
      return;
    }

    setOperationBusy(true);
    try {
      const created = await createAdminUser({
        username,
        password: createPassword,
        role: createRole,
      });
      setNotice(`${created.username} was created as ${roleLabels[created.role]}.`);
      setCreateOpen(false);
      setCreateUsername("");
      setCreatePassword("");
      setCreatePasswordConfirm("");
      setReloadVersion((version) => version + 1);
    } catch (error: unknown) {
      setCreateError(errorMessage(error, "The account could not be created."));
    } finally {
      setOperationBusy(false);
    }
  }

  async function confirmUserAction() {
    if (!pendingAction) return;
    setOperationBusy(true);
    setActionError(null);
    try {
      if (pendingAction.type === "role") {
        await updateAdminUser(pendingAction.user.user_id, {
          role: pendingAction.role,
        });
        setNotice(
          `${pendingAction.user.username} is now a ${roleLabels[pendingAction.role]}.`,
        );
        if (
          pendingAction.user.user_id === user?.user_id &&
          pendingAction.role !== "admin"
        ) {
          await signOutAfterAccessChange();
          return;
        }
      } else {
        await updateAdminUser(pendingAction.user.user_id, {
          is_active: pendingAction.isActive,
        });
        setNotice(
          `${pendingAction.user.username} was ${
            pendingAction.isActive ? "activated" : "deactivated"
          }.`,
        );
        if (
          pendingAction.user.user_id === user?.user_id &&
          !pendingAction.isActive
        ) {
          await signOutAfterAccessChange();
          return;
        }
      }
      setPendingAction(null);
      setReloadVersion((version) => version + 1);
    } catch (error: unknown) {
      setActionError(error);
    } finally {
      setOperationBusy(false);
    }
  }

  async function submitPasswordReset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPasswordError(null);
    if (newPassword.length < 12 || newPassword.length > 1024) {
      setPasswordError("Password must be between 12 and 1024 characters.");
      return;
    }
    if (newPassword !== newPasswordConfirm) {
      setPasswordError("Passwords do not match.");
      return;
    }
    if (!passwordUser) return;

    setOperationBusy(true);
    try {
      await resetAdminUserPassword(passwordUser.user_id, newPassword);
      setNotice(`Password reset for ${passwordUser.username}.`);
      setPasswordUser(null);
      setNewPassword("");
      setNewPasswordConfirm("");
    } catch (error: unknown) {
      setPasswordError(errorMessage(error, "The password could not be reset."));
    } finally {
      setOperationBusy(false);
    }
  }

  async function signOutAfterAccessChange() {
    try {
      await logout();
    } catch (error: unknown) {
      setNotice(
        `Account access changed. Local sign-out completed, but the server could not confirm it: ${errorMessage(error, "unknown sign-out error")}`,
      );
    } finally {
      router.replace("/login");
    }
  }

  if (authLoading) return <PageLoading />;
  if (!user) {
    return (
      <AccessState
        title="Sign in required"
        message="Sign in with an Admin account to manage ClaimGraph users."
        action={
          <Link
            href="/login"
            className="inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
          >
            Sign in
          </Link>
        }
      />
    );
  }
  if (user.role !== "admin") {
    return (
      <AccessState
        title="Administrator access required"
        message="Claims Officers cannot view or use account-management controls."
      />
    );
  }

  if (listError) {
    const forbidden =
      listError instanceof ApiError && listError.status === 403;
    const unauthorized =
      listError instanceof ApiError && listError.status === 401;
    return (
      <AccessState
        title={
          unauthorized
            ? "Sign in required"
            : forbidden
              ? "Administrator access required"
              : "Users could not be loaded"
        }
        message={
          unauthorized
            ? "Your session is missing or expired. Sign in with an Admin account."
            : forbidden
              ? "The backend did not authorize this account to manage users."
              : errorMessage(listError, "The user directory is unavailable.")
        }
        action={
          unauthorized ? (
            <Link
              href="/login"
              className="inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
            >
              Sign in
            </Link>
          ) : !forbidden ? (
            <button
              type="button"
              onClick={() => setReloadVersion((version) => version + 1)}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50"
            >
              <RefreshCw size={13} />
              Retry
            </button>
          ) : null
        }
      />
    );
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2">
            <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
              Admin only
            </span>
            <span className="text-[11px] text-muted">
              Account access and roles
            </span>
          </div>
          <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
            User management
          </h2>
          <p className="mt-1 text-sm text-muted">
            Create accounts, manage roles and access, and reset passwords.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            setNotice("");
            setReloadVersion((version) => version + 1);
          }}
          disabled={listLoading}
          className="inline-flex h-10 w-fit items-center gap-2 rounded-lg border border-line bg-white px-3.5 text-xs font-semibold text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <RefreshCw size={14} className={listLoading ? "animate-spin" : ""} />
          Refresh
        </button>
      </header>

      <section className="rounded-xl border border-[#d9e8e7] bg-[#f7fbfa] p-4 sm:p-5">
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
          <div className="flex items-start gap-3">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-white text-[#27857e]">
              <ShieldCheck size={17} />
            </span>
            <div>
              <h3 className="text-xs font-semibold text-ink">
                Role-protected administration
              </h3>
              <p className="mt-1 max-w-2xl text-[11px] leading-5 text-muted">
                These controls call the backend’s Admin-only user APIs. Claims
                Officers are denied by both this page and the API.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              setCreateError(null);
              setCreateOpen(true);
            }}
            className="inline-flex h-9 shrink-0 items-center justify-center gap-2 rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white transition hover:bg-[#117a73]"
          >
            <UserPlus size={14} />
            Create account
          </button>
        </div>
      </section>

      {notice ? (
        <p
          role="status"
          className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-[11px] font-medium text-emerald-800"
        >
          <CheckCircle2 size={14} />
          {notice}
        </p>
      ) : null}

      <section className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_1px_2px_rgba(16,35,58,0.03)]">
        <div className="flex flex-col justify-between gap-3 border-b border-line px-5 py-5 sm:flex-row sm:items-center sm:px-6">
          <div className="flex items-center gap-3">
            <span className="flex size-9 items-center justify-center rounded-lg bg-[#edf2f7] text-slate-600">
              <Users size={17} />
            </span>
            <div>
              <h3 className="text-sm font-semibold text-ink">Accounts</h3>
              <p className="mt-0.5 text-[10px] text-muted" aria-live="polite">
                {listLoading ? "Loading accounts…" : `${users.length} total`}
              </p>
            </div>
          </div>
          <label className="flex h-9 w-full items-center gap-2 rounded-lg border border-line bg-[#f9fafc] px-3 text-muted focus-within:border-teal/50 focus-within:bg-white sm:max-w-[300px]">
            <span className="sr-only">Filter accounts</span>
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Filter by username, role, status..."
              className="min-w-0 flex-1 bg-transparent text-xs text-ink outline-none placeholder:text-muted"
            />
          </label>
        </div>

        {listLoading ? (
          <UserTableLoading />
        ) : users.length === 0 ? (
          <div className="px-6 py-12 text-center">
            <Users size={21} className="mx-auto text-slate-400" />
            <h3 className="mt-3 text-sm font-semibold text-ink">
              No user accounts
            </h3>
            <p className="mt-1 text-xs text-muted">
              Create an Admin or Claims Officer account to get started.
            </p>
          </div>
        ) : visibleUsers.length === 0 ? (
          <div className="px-6 py-12 text-center text-xs text-muted">
            No accounts match this filter.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] border-collapse text-left">
              <thead>
                <tr className="bg-[#fafbfd] text-[10px] font-semibold uppercase tracking-[0.08em] text-[#8794a5]">
                  <th className="px-6 py-3.5">Username</th>
                  <th className="px-4 py-3.5">Role</th>
                  <th className="px-4 py-3.5">Account status</th>
                  <th className="px-4 py-3.5">Created</th>
                  <th className="px-6 py-3.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {visibleUsers.map((account) => (
                  <tr
                    key={account.user_id}
                    className="transition hover:bg-[#fbfcfd]"
                  >
                    <td className="px-6 py-4 text-xs font-semibold text-ink">
                      {account.username}
                      {account.user_id === user.user_id ? (
                        <span className="ml-2 text-[9px] font-medium text-muted">
                          You
                        </span>
                      ) : null}
                    </td>
                    <td className="px-4 py-4">
                      <RoleBadge role={account.role} />
                    </td>
                    <td className="px-4 py-4">
                      <AccountStatusBadge isActive={account.is_active} />
                    </td>
                    <td className="whitespace-nowrap px-4 py-4 text-[11px] text-muted">
                      {formatTimestamp(account.created_at)}
                    </td>
                    <td className="px-6 py-4">
                      <div className="flex justify-end gap-1.5">
                        <button
                          type="button"
                          title={`Change ${account.username}'s role`}
                          aria-label={`Change ${account.username}'s role`}
                          onClick={() => {
                            setActionError(null);
                            setPendingAction({
                              type: "role",
                              user: account,
                              role:
                                account.role === "admin"
                                  ? "claims_officer"
                                  : "admin",
                            });
                          }}
                          className="rounded-lg border border-line p-2 text-slate-500 hover:bg-slate-50 hover:text-ink"
                        >
                          <ShieldCheck size={14} />
                        </button>
                        <button
                          type="button"
                          title={
                            account.is_active
                              ? `Deactivate ${account.username}`
                              : `Reactivate ${account.username}`
                          }
                          aria-label={
                            account.is_active
                              ? `Deactivate ${account.username}`
                              : `Reactivate ${account.username}`
                          }
                          onClick={() => {
                            setActionError(null);
                            setPendingAction({
                              type: "active",
                              user: account,
                              isActive: !account.is_active,
                            });
                          }}
                          className="rounded-lg border border-line p-2 text-slate-500 hover:bg-slate-50 hover:text-ink"
                        >
                          {account.is_active ? (
                            <UserRoundX size={14} />
                          ) : (
                            <UserRoundCheck size={14} />
                          )}
                        </button>
                        <button
                          type="button"
                          title={`Reset ${account.username}'s password`}
                          aria-label={`Reset ${account.username}'s password`}
                          onClick={() => {
                            setPasswordError(null);
                            setNewPassword("");
                            setNewPasswordConfirm("");
                            setPasswordUser(account);
                          }}
                          className="rounded-lg border border-line p-2 text-slate-500 hover:bg-slate-50 hover:text-ink"
                        >
                          <KeyRound size={14} />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {createOpen ? (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/45 p-4">
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="create-user-title"
            className="w-full max-w-md rounded-xl border border-line bg-white p-5 shadow-2xl"
          >
            <DialogHeading
              id="create-user-title"
              title="Create account"
              description="Create an Admin or Claims Officer login."
              onClose={closeCreateDialog}
              disabled={operationBusy}
            />
            <form onSubmit={(event) => void submitCreate(event)}>
              <label className="mt-4 block text-xs font-semibold text-slate-700">
                Username
                <input
                  autoFocus
                  required
                  minLength={3}
                  maxLength={128}
                  autoComplete="off"
                  value={createUsername}
                  onChange={(event) => setCreateUsername(event.target.value)}
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line px-3 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
              <label className="mt-3 block text-xs font-semibold text-slate-700">
                Role
                <select
                  value={createRole}
                  onChange={(event) =>
                    setCreateRole(
                      event.target.value === "admin"
                        ? "admin"
                        : "claims_officer",
                    )
                  }
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line bg-white px-3 text-xs font-normal text-ink"
                >
                  <option value="claims_officer">Claims Officer</option>
                  <option value="admin">Admin</option>
                </select>
              </label>
              <label className="mt-3 block text-xs font-semibold text-slate-700">
                Temporary password
                <input
                  required
                  type="password"
                  minLength={12}
                  maxLength={1024}
                  autoComplete="new-password"
                  value={createPassword}
                  onChange={(event) => setCreatePassword(event.target.value)}
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line px-3 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
              <label className="mt-3 block text-xs font-semibold text-slate-700">
                Confirm password
                <input
                  required
                  type="password"
                  minLength={12}
                  maxLength={1024}
                  autoComplete="new-password"
                  value={createPasswordConfirm}
                  onChange={(event) =>
                    setCreatePasswordConfirm(event.target.value)
                  }
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line px-3 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
              <p className="mt-2 text-[10px] leading-4 text-muted">
                Passwords must contain at least 12 characters. Passwords are
                sent only to the backend account API.
              </p>
              {createError ? (
                <InlineErrorMessage message={createError} />
              ) : null}
              <DialogActions
                busy={operationBusy}
                confirmLabel="Create account"
                onCancel={closeCreateDialog}
              />
            </form>
          </section>
        </div>
      ) : null}

      {pendingAction ? (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/45 p-4">
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="confirm-user-action"
            className="w-full max-w-md rounded-xl border border-line bg-white p-5 shadow-2xl"
          >
            <DialogHeading
              id="confirm-user-action"
              title="Confirm account change"
              description="This change takes effect immediately."
              onClose={() => setPendingAction(null)}
              disabled={operationBusy}
            />
            <div className="mt-4 rounded-lg bg-slate-50 p-3 text-xs leading-5 text-slate-700">
              {pendingAction.type === "role" ? (
                <>
                  Change{" "}
                  <strong>{pendingAction.user.username}</strong> from{" "}
                  <strong>{roleLabels[pendingAction.user.role]}</strong> to{" "}
                  <strong>{roleLabels[pendingAction.role]}</strong>?
                </>
              ) : (
                <>
                  {pendingAction.isActive ? "Reactivate" : "Deactivate"}{" "}
                  <strong>{pendingAction.user.username}</strong>
                  {pendingAction.isActive
                    ? " and allow sign-in again?"
                    : " and prevent future sign-ins?"}
                </>
              )}
            </div>
            {actionError ? (
              <div className="mt-3">
                <InlineErrorMessage
                  message={errorMessage(
                    actionError,
                    "The account change could not be saved.",
                  )}
                />
              </div>
            ) : null}
            <DialogActions
              busy={operationBusy}
              confirmLabel="Confirm change"
              onCancel={() => setPendingAction(null)}
              onConfirm={() => void confirmUserAction()}
            />
          </section>
        </div>
      ) : null}

      {passwordUser ? (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/45 p-4">
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="reset-user-password"
            className="w-full max-w-md rounded-xl border border-line bg-white p-5 shadow-2xl"
          >
            <DialogHeading
              id="reset-user-password"
              title="Reset password"
              description={`Set a new password for ${passwordUser.username}.`}
              onClose={closePasswordDialog}
              disabled={operationBusy}
            />
            <form onSubmit={(event) => void submitPasswordReset(event)}>
              <label className="mt-4 block text-xs font-semibold text-slate-700">
                New password
                <input
                  autoFocus
                  required
                  type="password"
                  minLength={12}
                  maxLength={1024}
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line px-3 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
              <label className="mt-3 block text-xs font-semibold text-slate-700">
                Confirm password
                <input
                  required
                  type="password"
                  minLength={12}
                  maxLength={1024}
                  autoComplete="new-password"
                  value={newPasswordConfirm}
                  onChange={(event) =>
                    setNewPasswordConfirm(event.target.value)
                  }
                  className="mt-1.5 block h-10 w-full rounded-lg border border-line px-3 text-xs font-normal text-ink outline-none focus:border-teal"
                />
              </label>
              {passwordError ? (
                <InlineErrorMessage message={passwordError} />
              ) : null}
              <DialogActions
                busy={operationBusy}
                confirmLabel="Reset password"
                onCancel={closePasswordDialog}
              />
            </form>
          </section>
        </div>
      ) : null}
    </div>
  );
}

function RoleBadge({ role }: { role: UserRole }) {
  return (
    <span
      className={`rounded-full px-2.5 py-1 text-[10px] font-semibold ${
        role === "admin"
          ? "bg-[#edf8f6] text-[#177e76]"
          : "bg-[#edf2f7] text-slate-600"
      }`}
    >
      {roleLabels[role]}
    </span>
  );
}

function AccountStatusBadge({ isActive }: { isActive: boolean }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[10px] font-semibold ${
        isActive
          ? "bg-[#e8f5ec] text-[#348252]"
          : "bg-slate-100 text-slate-500"
      }`}
    >
      <span className="size-1.5 rounded-full bg-current" />
      {isActive ? "Active" : "Inactive"}
    </span>
  );
}

function DialogHeading({
  id,
  title,
  description,
  onClose,
  disabled,
}: {
  id: string;
  title: string;
  description: string;
  onClose: () => void;
  disabled: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div>
        <h2 id={id} className="text-base font-semibold text-ink">
          {title}
        </h2>
        <p className="mt-1 text-xs text-muted">{description}</p>
      </div>
      <button
        type="button"
        aria-label="Close dialog"
        onClick={onClose}
        disabled={disabled}
        className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 disabled:opacity-50"
      >
        <X size={17} />
      </button>
    </div>
  );
}

function DialogActions({
  busy,
  confirmLabel,
  onCancel,
  onConfirm,
}: {
  busy: boolean;
  confirmLabel: string;
  onCancel: () => void;
  onConfirm?: () => void;
}) {
  return (
    <div className="mt-5 flex justify-end gap-2">
      <button
        type="button"
        onClick={onCancel}
        disabled={busy}
        className="h-9 rounded-lg border border-line px-3 text-xs font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-50"
      >
        Cancel
      </button>
      <button
        type={onConfirm ? "button" : "submit"}
        onClick={onConfirm}
        disabled={busy}
        className="h-9 rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-50"
      >
        {busy ? "Saving…" : confirmLabel}
      </button>
    </div>
  );
}

function InlineErrorMessage({ message }: { message: string }) {
  return (
    <p
      role="alert"
      className="mt-3 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] leading-5 text-rose-800"
    >
      <AlertCircle size={14} className="mt-0.5 shrink-0" />
      {message}
    </p>
  );
}

function AccessState({
  title,
  message,
  action,
}: {
  title: string;
  message: string;
  action?: React.ReactNode;
}) {
  return (
    <section className="flex min-h-[360px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center shadow-sm">
      <span className="flex size-11 items-center justify-center rounded-full bg-amber-50 text-amber-700">
        <ShieldCheck size={20} />
      </span>
      <h1 className="mt-4 text-base font-semibold text-ink">{title}</h1>
      <p className="mt-2 max-w-md text-xs leading-5 text-muted">{message}</p>
      {action ? <div className="mt-5">{action}</div> : null}
    </section>
  );
}

function PageLoading() {
  return (
    <div className="space-y-5" aria-label="Checking administrator access">
      <div className="h-10 w-48 animate-pulse rounded bg-slate-200" />
      <div className="h-28 animate-pulse rounded-xl bg-slate-200" />
      <div className="h-72 animate-pulse rounded-xl bg-slate-200" />
    </div>
  );
}

function UserTableLoading() {
  return (
    <div
      aria-label="Loading user accounts"
      aria-live="polite"
      className="divide-y divide-line px-6"
    >
      {Array.from({ length: 5 }, (_, index) => (
        <div key={index} className="flex h-14 items-center gap-5">
          {Array.from({ length: 5 }, (_, cell) => (
            <span
              key={cell}
              className="h-3 w-28 animate-pulse rounded bg-[#edf1f5]"
            />
          ))}
        </div>
      ))}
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

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
