"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BookOpenText,
  BriefcaseMedical,
  ChartNoAxesCombined,
  ChevronDown,
  ClipboardCheck,
  LayoutDashboard,
  LogOut,
  Menu,
  Settings,
  ShieldCheck,
  ClipboardList,
  X,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useAuth } from "@/lib/auth/auth-provider";

const primaryNavigation = [
  { label: "Overview", href: "/", icon: LayoutDashboard },
  { label: "Claims", href: "/claims", icon: BriefcaseMedical },
  { label: "Review queue", href: "/reviews", icon: ClipboardCheck },
  { label: "Policies", href: "/policies", icon: BookOpenText },
];

const secondaryNavigation = [
  { label: "Analytics", href: "/analytics", icon: ChartNoAxesCombined },
];

const adminNavigation = [
  { label: "Global audit", href: "/audit", icon: ClipboardList },
  { label: "User management", href: "/settings", icon: ShieldCheck },
  { label: "Operational settings", href: "/settings/operations", icon: Settings },
];

const sectionTitles: Record<string, string> = {
  "/": "Overview",
  "/claims": "Claims",
  "/reviews": "Review queue",
  "/policies": "Policies",
  "/analytics": "Analytics",
  "/audit": "Global audit",
  "/settings": "User management",
  "/settings/operations": "Operational settings",
};

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { user, isLoading, logout } = useAuth();
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [accountError, setAccountError] = useState<string | null>(null);
  const title =
    pathname.startsWith("/claims/") && pathname !== "/claims"
      ? "Claim review"
      : (sectionTitles[pathname] ?? "Workspace");

  async function handleLogout() {
    setAccountMenuOpen(false);
    setAccountError(null);
    try {
      await logout();
    } catch {
      setAccountError(
        "The local session was cleared, but the API could not confirm sign out.",
      );
    }
  }

  return (
    <div className="min-h-screen bg-page text-ink">
      {mobileNavigationOpen && (
        <button
          aria-label="Close navigation"
          className="fixed inset-0 z-40 bg-slate-950/45 lg:hidden"
          onClick={() => setMobileNavigationOpen(false)}
        />
      )}

      <aside
        className={`fixed inset-y-0 left-0 z-50 flex w-[264px] flex-col bg-navy text-white transition-transform duration-200 lg:translate-x-0 ${
          mobileNavigationOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex h-[76px] items-center justify-between border-b border-white/10 px-6">
          <Link
            href="/"
            className="flex items-center gap-3"
            onClick={() => setMobileNavigationOpen(false)}
          >
            <span className="flex size-10 items-center justify-center rounded-xl bg-teal text-white shadow-lg shadow-teal/20">
              <ShieldCheck size={23} strokeWidth={2.2} />
            </span>
            <span>
              <span className="block text-[17px] font-semibold tracking-tight">
                ClaimGraph
              </span>
              <span className="block text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-400">
                Claims workspace
              </span>
            </span>
          </Link>
          <button
            aria-label="Close navigation"
            className="rounded-lg p-2 text-slate-300 hover:bg-white/10 lg:hidden"
            onClick={() => setMobileNavigationOpen(false)}
          >
            <X size={18} />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-4 py-6 scrollbar-subtle">
          <p className="mb-3 px-3 text-[10px] font-bold uppercase tracking-[0.16em] text-slate-500">
            Workspace
          </p>
          <nav aria-label="Primary navigation" className="space-y-1">
            {primaryNavigation.map((item) => (
              <NavigationItem
                key={item.href}
                {...item}
                active={
                  pathname === item.href ||
                  (item.href === "/claims" && pathname.startsWith("/claims/"))
                }
                onNavigate={() => setMobileNavigationOpen(false)}
              />
            ))}
          </nav>

          <p className="mb-3 mt-9 px-3 text-[10px] font-bold uppercase tracking-[0.16em] text-slate-500">
            Insights &amp; admin
          </p>
          <nav aria-label="Insights and administration" className="space-y-1">
            {secondaryNavigation.map((item) => (
              <NavigationItem
                key={item.href}
                {...item}
                active={pathname === item.href}
                onNavigate={() => setMobileNavigationOpen(false)}
              />
            ))}
            {user?.role === "admin"
              ? adminNavigation.map((item) => (
                  <NavigationItem
                    key={item.href}
                    {...item}
                    active={pathname === item.href}
                    onNavigate={() => setMobileNavigationOpen(false)}
                  />
                ))
              : null}
          </nav>
        </div>

        <div className="border-t border-white/10 p-4">
          <div className="rounded-xl border border-white/10 bg-white/[0.04] p-3">
            <div className="flex items-center gap-3">
              <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-[#314a66] text-xs font-bold text-white">
                {user ? getInitials(user.username) : "CG"}
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium">
                  {user?.username ?? "Guest"}
                </p>
                <p className="mt-0.5 truncate text-xs text-slate-400">
                  {user ? roleLabel(user.role) : "No active session"}
                </p>
              </div>
              <Activity size={15} className="text-teal" />
            </div>
            <div className="mt-3 flex items-center gap-2 text-[10px] font-medium text-slate-400">
              <span className="size-1.5 rounded-full bg-teal" />
              {user ? "Authenticated session" : "Sign in to continue"}
            </div>
          </div>
        </div>
      </aside>

      <div className="min-h-screen lg:pl-[264px]">
        <header className="sticky top-0 z-30 flex h-[76px] items-center justify-between border-b border-line bg-white/95 px-4 backdrop-blur md:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <button
              aria-label="Open navigation"
              aria-expanded={mobileNavigationOpen}
              className="rounded-lg border border-line p-2 text-slate-600 hover:bg-slate-50 lg:hidden"
              onClick={() => setMobileNavigationOpen(true)}
            >
              <Menu size={19} />
            </button>
            <div className="hidden items-center gap-2 text-xs text-muted sm:flex">
              <span>Workspace</span>
              <span className="text-slate-300">/</span>
              <span className="font-semibold text-ink">{title}</span>
            </div>
            <h1 className="truncate text-sm font-semibold text-ink sm:hidden">
              {title}
            </h1>
          </div>

          <div className="flex items-center gap-2 sm:gap-4">
            <div className="relative">
              <button
                aria-expanded={accountMenuOpen}
                aria-label="Account menu"
                className="flex items-center gap-2 rounded-lg py-1 pl-1 pr-1.5 hover:bg-slate-50"
                onClick={() => setAccountMenuOpen((open) => !open)}
              >
                <span className="flex size-8 items-center justify-center rounded-full bg-[#e8f1f3] text-[11px] font-bold text-[#267b79]">
                  {user ? getInitials(user.username) : "CG"}
                </span>
                <span className="hidden max-w-[110px] truncate text-left text-xs font-semibold text-ink xl:block">
                  {isLoading ? "Loading..." : (user?.username ?? "Guest")}
                </span>
                <ChevronDown
                  size={14}
                  className="hidden text-slate-400 xl:block"
                />
              </button>
              {accountMenuOpen && (
                <div className="absolute right-0 top-12 z-50 w-48 rounded-xl border border-line bg-white p-1.5 shadow-xl shadow-slate-900/10">
                  {user ? (
                    <button
                      className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-slate-600 hover:bg-slate-50 hover:text-ink"
                      onClick={() => void handleLogout()}
                    >
                      <LogOut size={15} />
                      Sign out
                    </button>
                  ) : (
                    <Link
                      href="/login"
                      className="block rounded-lg px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 hover:text-ink"
                      onClick={() => setAccountMenuOpen(false)}
                    >
                      Sign in
                    </Link>
                  )}
                  <div className="my-1 border-t border-line" />
                  <p className="px-3 py-2 text-[11px] leading-5 text-muted">
                    Access is managed by your ClaimGraph administrator.
                  </p>
                </div>
              )}
            </div>
          </div>
        </header>

        {accountError && (
          <p
            role="status"
            className="border-b border-[#f1d4d7] bg-[#fff5f5] px-4 py-2 text-center text-xs text-[#a8434b] md:px-8"
          >
            {accountError}
          </p>
        )}

        <main className="mx-auto max-w-[1600px] px-4 py-6 md:px-8 md:py-8">
          {children}
        </main>
      </div>
    </div>
  );
}

function NavigationItem({
  label,
  href,
  icon: Icon,
  count,
  active,
  onNavigate,
}: {
  label: string;
  href: string;
  icon: typeof LayoutDashboard;
  count?: string;
  active: boolean;
  onNavigate: () => void;
}) {
  return (
    <Link
      href={href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      className={`group flex h-10 items-center gap-3 rounded-lg px-3 text-[13px] font-medium transition ${
        active
          ? "bg-[#1d3a56] text-white shadow-sm shadow-slate-950/10"
          : "text-slate-300 hover:bg-white/[0.07] hover:text-white"
      }`}
    >
      <Icon
        size={17}
        strokeWidth={active ? 2.2 : 1.8}
        className={active ? "text-[#60c8be]" : "text-slate-400"}
      />
      <span className="flex-1">{label}</span>
      {count && (
        <span
          className={`rounded-md px-1.5 py-0.5 text-[10px] ${
            active
              ? "bg-white/10 text-slate-200"
              : "bg-white/[0.06] text-slate-400"
          }`}
        >
          {count}
        </span>
      )}
    </Link>
  );
}

function getInitials(username: string): string {
  const words = username
    .trim()
    .split(/[ ._-]+/)
    .filter(Boolean);
  return words
    .slice(0, 2)
    .map((word) => word[0]?.toUpperCase() ?? "")
    .join("");
}

function roleLabel(role: string): string {
  return role === "admin" ? "Administrator" : "Claims Officer";
}
