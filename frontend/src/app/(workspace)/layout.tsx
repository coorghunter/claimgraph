import { Suspense } from "react";
import type { ReactNode } from "react";
import { AppShell } from "@/components/app-shell";

export default function WorkspaceLayout({
  children,
}: Readonly<{
  children: ReactNode;
}>) {
  return (
    <Suspense
      fallback={
        <div
          className="min-h-screen bg-page px-6 py-8 text-sm text-muted"
          role="status"
        >
          Loading ClaimGraph workspace…
        </div>
      }
    >
      <AppShell>{children}</AppShell>
    </Suspense>
  );
}
