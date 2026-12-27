import type { Metadata } from "next";
import { ClaimsQueue } from "@/components/claims-queue";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Claims" };

export default function ClaimsPage() {
  return (
    <WorkspaceAuthGate>
      <ClaimsQueue />
    </WorkspaceAuthGate>
  );
}
