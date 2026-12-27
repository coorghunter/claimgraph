import type { Metadata } from "next";
import { ClaimReviewWorkspace } from "@/components/claim-review-workspace";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Claim review" };

export default async function ClaimReviewPage({
  params,
}: {
  params: Promise<{ claimId: string }>;
}) {
  const { claimId } = await params;
  return (
    <WorkspaceAuthGate>
      <ClaimReviewWorkspace key={claimId} claimId={claimId} />
    </WorkspaceAuthGate>
  );
}
