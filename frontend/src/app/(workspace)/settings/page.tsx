import type { Metadata } from "next";
import { UserManagement } from "@/components/user-management";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "User management" };

export default function SettingsPage() {
  return (
    <WorkspaceAuthGate>
      <UserManagement />
    </WorkspaceAuthGate>
  );
}
