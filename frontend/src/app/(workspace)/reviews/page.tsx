import type { Metadata } from "next";
import { ReviewsQueue } from "@/components/reviews-queue";
import { WorkspaceAuthGate } from "@/components/workspace-auth-gate";

export const metadata: Metadata = { title: "Review queue" };

export default function ReviewsPage() {
  return (
    <WorkspaceAuthGate>
      <ReviewsQueue />
    </WorkspaceAuthGate>
  );
}
