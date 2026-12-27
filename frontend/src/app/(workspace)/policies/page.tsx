import type { Metadata } from "next";
import { PolicyBrowser } from "@/components/policy-browser";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Policies" };

export default function PoliciesPage() {
  return (
    <WorkspaceAuthGate>
      <PolicyBrowser />
    </WorkspaceAuthGate>
  );
}
