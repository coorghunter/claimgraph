import type { Metadata } from "next";
import { GlobalAudit } from "@/components/global-audit";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Global audit" };

export default function GlobalAuditPage() {
  return (
    <WorkspaceAuthGate>
      <GlobalAudit />
    </WorkspaceAuthGate>
  );
}
