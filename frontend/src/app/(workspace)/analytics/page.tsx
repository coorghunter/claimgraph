import type { Metadata } from "next";
import { AnalyticsDashboard } from "@/components/analytics-dashboard";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Analytics" };

export default function AnalyticsPage() {
  return (
    <WorkspaceAuthGate>
      <AnalyticsDashboard />
    </WorkspaceAuthGate>
  );
}
