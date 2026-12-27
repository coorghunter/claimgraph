"use client";

import { useEffect, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth/auth-provider";

export function WorkspaceAuthGate({
  children,
}: Readonly<{ children: ReactNode }>) {
  const router = useRouter();
  const { user, isLoading } = useAuth();

  useEffect(() => {
    if (!isLoading && !user) router.replace("/login");
  }, [isLoading, router, user]);

  if (isLoading || !user) {
    return (
      <div
        className="fixed inset-0 z-[100] min-h-screen bg-page px-6 py-8 text-sm text-muted"
        role="status"
      >
        Checking your ClaimGraph session…
      </div>
    );
  }

  return children;
}
