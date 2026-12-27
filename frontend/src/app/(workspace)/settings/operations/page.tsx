import type { Metadata } from "next";
import { OperationalSettings } from "@/components/operational-settings";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Operational settings" };

export default function OperationalSettingsPage() {
  return (
    <WorkspaceAuthGate>
      <OperationalSettings />
    </WorkspaceAuthGate>
  );
}
