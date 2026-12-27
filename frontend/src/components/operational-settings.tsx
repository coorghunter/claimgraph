"use client";

import Link from "next/link";
import { AlertCircle, Settings2, ShieldCheck } from "lucide-react";
import { useAuth } from "@/lib/auth/auth-provider";

export function OperationalSettings() {
  const { user, isLoading } = useAuth();

  if (isLoading) {
    return (
      <div className="space-y-5" aria-label="Checking administrator access">
        <div className="h-10 w-48 animate-pulse rounded bg-slate-200" />
        <div className="h-48 animate-pulse rounded-xl bg-slate-200" />
      </div>
    );
  }

  if (!user || user.role !== "admin") {
    return (
      <section className="flex min-h-[320px] flex-col items-center justify-center rounded-xl border border-line bg-white px-6 text-center">
        <AlertCircle size={22} className="text-amber-700" />
        <h2 className="mt-3 text-sm font-semibold text-ink">
          {user ? "Administrator access required" : "Sign in required"}
        </h2>
        <p className="mt-2 max-w-md text-xs leading-5 text-muted">
          {user
            ? "Operational administration is restricted to Admin accounts."
            : "Sign in with an Admin account to access operational settings."}
        </p>
        {!user ? (
          <Link
            href="/login"
            className="mt-5 inline-flex h-9 items-center rounded-lg bg-[#168c84] px-3.5 text-xs font-semibold text-white hover:bg-[#117a73]"
          >
            Sign in
          </Link>
        ) : null}
      </section>
    );
  }

  return (
    <div className="space-y-6">
      <header>
        <div className="mb-2 flex items-center gap-2">
          <span className="rounded-full border border-[#d6ebe8] bg-[#edf8f6] px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.1em] text-[#27857e]">
            Admin only · read-only
          </span>
          <span className="text-[11px] text-muted">
            Runtime configuration visibility
          </span>
        </div>
        <h2 className="text-[27px] font-semibold tracking-[-0.04em] text-ink sm:text-[30px]">
          Operational settings
        </h2>
        <p className="mt-1 text-sm text-muted">
          View backend-exposed operational configuration without changing
          deployment settings.
        </p>
      </header>

      <section className="rounded-xl border border-[#d9e8e7] bg-[#f7fbfa] p-5 sm:p-6">
        <div className="flex items-start gap-3">
          <span className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-white text-[#27857e]">
            <ShieldCheck size={19} />
          </span>
          <div>
            <h3 className="text-sm font-semibold text-ink">
              Protected configuration view
            </h3>
            <p className="mt-1 max-w-3xl text-[11px] leading-5 text-muted">
              This area is restricted to Admin accounts. Configuration values
              and secrets are not exposed through the current backend API, so
              this screen does not invent defaults, reveal environment
              variables, or offer unsupported edits.
            </p>
          </div>
        </div>
      </section>

      <section className="flex min-h-[260px] flex-col items-center justify-center rounded-xl border border-dashed border-line bg-white px-6 text-center">
        <span className="flex size-11 items-center justify-center rounded-full bg-[#edf2f7] text-slate-500">
          <Settings2 size={21} />
        </span>
        <h3 className="mt-4 text-sm font-semibold text-ink">
          No operational settings exposed
        </h3>
        <p className="mt-2 max-w-lg text-xs leading-5 text-muted">
          The backend currently exposes no operational configuration values for
          this screen. There are no editable settings or save actions. When a
          safe, supported read-only configuration API is available, values can
          be displayed with their source.
        </p>
      </section>

      <p className="text-[10px] leading-5 text-muted">
        No changes have been submitted. Since this screen is read-only, no
        change-confirmation prompt is applicable.
      </p>
    </div>
  );
}
