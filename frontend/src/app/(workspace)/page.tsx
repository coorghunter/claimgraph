import { DashboardOverview } from "@/components/dashboard-overview";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const instant = false;

export default function DashboardPage() {
  return (
    <WorkspaceAuthGate>
      <DashboardOverview />
    </WorkspaceAuthGate>
  );
}
