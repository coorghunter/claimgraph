"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, KeyRound, ShieldCheck } from "lucide-react";
import { FormEvent, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/auth-provider";

export default function LoginPage() {
  const router = useRouter();
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setIsSubmitting(true);
    try {
      await login(username.trim(), password);
      router.replace("/");
    } catch (error) {
      setErrorMessage(
        error instanceof ApiError
          ? error.message
          : "Unable to connect to ClaimGraph. Check the API connection and try again.",
      );
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#f3f6fa] px-4 py-10">
      <div className="grid w-full max-w-[920px] overflow-hidden rounded-2xl border border-[#e1e8ef] bg-white shadow-[0_24px_70px_rgba(16,35,58,0.12)] md:grid-cols-[1fr_1.05fr]">
        <section className="relative hidden min-h-[560px] flex-col justify-between overflow-hidden bg-navy p-10 text-white md:flex">
          <div className="absolute -right-20 -top-20 size-72 rounded-full border border-white/[0.07]" />
          <div className="absolute -right-5 -top-5 size-44 rounded-full border border-white/[0.07]" />
          <div className="absolute -bottom-28 -left-20 size-72 rounded-full bg-teal/10 blur-2xl" />
          <Link href="/" className="relative flex items-center gap-3">
            <span className="flex size-10 items-center justify-center rounded-xl bg-teal">
              <ShieldCheck size={23} />
            </span>
            <span className="text-lg font-semibold tracking-tight">
              ClaimGraph
            </span>
          </Link>
          <div className="relative">
            <span className="mb-5 inline-flex size-10 items-center justify-center rounded-xl border border-white/10 bg-white/[0.06] text-[#78d2c9]">
              <KeyRound size={19} />
            </span>
            <h1 className="max-w-xs text-[32px] font-semibold leading-[1.14] tracking-[-0.04em]">
              A clearer view of every claim.
            </h1>
            <p className="mt-4 max-w-xs text-sm leading-6 text-slate-300">
              Sign in with your Claims Officer or Admin account to access
              authorized claim work.
            </p>
          </div>
          <p className="relative text-[10px] text-slate-500">
            ClaimGraph · Claims operations workspace
          </p>
        </section>

        <section className="flex min-h-[560px] flex-col justify-center px-6 py-10 sm:px-12">
          <Link
            href="/"
            className="mb-10 inline-flex w-fit items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-ink"
          >
            <ArrowLeft size={14} />
            Return to workspace
          </Link>
          <div className="mb-7 md:hidden">
            <span className="flex size-10 items-center justify-center rounded-xl bg-teal text-white">
              <ShieldCheck size={22} />
            </span>
          </div>
          <div>
            <p className="text-[11px] font-bold uppercase tracking-[0.13em] text-[#168c84]">
              Secure sign in
            </p>
            <h2 className="mt-2 text-[26px] font-semibold tracking-[-0.04em] text-ink">
              Welcome back
            </h2>
            <p className="mt-2 text-sm text-muted">
              Enter your account details to continue.
            </p>
          </div>

          <form onSubmit={handleSubmit} className="mt-8 space-y-5">
            <label className="block">
              <span className="mb-2 block text-xs font-semibold text-slate-700">
                Username
              </span>
              <input
                autoComplete="username"
                required
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                className="h-11 w-full rounded-lg border border-[#dce3eb] bg-white px-3.5 text-sm text-ink outline-none transition placeholder:text-[#a0aab7] focus:border-[#55aaa2] focus:ring-4 focus:ring-[#1b9a91]/10"
                placeholder="Your username"
              />
            </label>
            <label className="block">
              <span className="mb-2 block text-xs font-semibold text-slate-700">
                Password
              </span>
              <input
                autoComplete="current-password"
                required
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className="h-11 w-full rounded-lg border border-[#dce3eb] bg-white px-3.5 text-sm text-ink outline-none transition placeholder:text-[#a0aab7] focus:border-[#55aaa2] focus:ring-4 focus:ring-[#1b9a91]/10"
                placeholder="Enter your password"
              />
            </label>

            {errorMessage && (
              <p
                role="alert"
                className="rounded-lg border border-[#f1d4d7] bg-[#fff5f5] px-3.5 py-3 text-xs leading-5 text-[#a8434b]"
              >
                {errorMessage}
              </p>
            )}

            <button
              disabled={isSubmitting}
              className="flex h-11 w-full items-center justify-center rounded-lg bg-[#168c84] text-sm font-semibold text-white shadow-sm shadow-teal/20 transition hover:bg-[#117a73] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isSubmitting ? "Signing in..." : "Sign in"}
            </button>
          </form>

          <p className="mt-7 text-center text-[11px] leading-5 text-muted">
            Need access? Contact your ClaimGraph administrator.
            <br />
            Session tokens stay in memory and are cleared when you sign out.
          </p>
        </section>
      </div>
    </main>
  );
}
