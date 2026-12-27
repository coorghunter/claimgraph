from dataclasses import dataclass, replace
from decimal import Decimal

from app.adjudication import (
    AdjudicationContext,
    AdjudicationResult,
    Decision,
    adjudicate_claim,
)
from app.evidence.models import EvidenceExtractionResult
from app.policy_context import (
    PolicyContextResolution,
    PolicyContextStatus,
)


@dataclass(frozen=True)
class ClaimAdjudicationOutcome:
    decision: Decision
    adjudication_result: AdjudicationResult | None
    source_evidence: EvidenceExtractionResult
    policy_context: PolicyContextResolution
    review_reasons: tuple[str, ...]

    @property
    def payable_amount(self) -> Decimal | None:
        if self.adjudication_result is None:
            return None
        return self.adjudication_result.payable_amount


class ClaimAdjudicationService:
    """Combine verified policy values with caller-supplied claim facts."""

    def adjudicate(
        self,
        evidence: EvidenceExtractionResult,
        policy_context: PolicyContextResolution,
        claim_context: AdjudicationContext | None = None,
    ) -> ClaimAdjudicationOutcome:
        if (
            policy_context.status is not PolicyContextStatus.COMPLETE
            or policy_context.context is None
            or policy_context.product_conflict
        ):
            return self._review(
                evidence,
                policy_context,
                policy_context.review_reasons
                or ("Verified policy context is unavailable.",),
            )

        resolved_context = policy_context.context
        context = self._build_context(resolved_context, claim_context)
        result = adjudicate_claim(evidence, context)
        return ClaimAdjudicationOutcome(
            decision=result.decision,
            adjudication_result=result,
            source_evidence=evidence,
            policy_context=policy_context,
            review_reasons=result.review_reasons,
        )

    @staticmethod
    def _build_context(
        policy_context: AdjudicationContext,
        claim_context: AdjudicationContext | None,
    ) -> AdjudicationContext:
        """Use claim facts from the caller and policy facts from the resolver."""
        base_context = claim_context or policy_context
        return replace(
            base_context,
            policy_product=policy_context.policy_product,
            admission_age=policy_context.admission_age,
            sum_insured=policy_context.sum_insured,
            first_policy_start_date=policy_context.first_policy_start_date,
            remaining_annual_limit=policy_context.remaining_annual_limit,
            continuous_coverage_confirmed=(
                policy_context.continuous_coverage_confirmed
            ),
        )

    @staticmethod
    def _review(
        evidence: EvidenceExtractionResult,
        policy_context: PolicyContextResolution,
        reasons: tuple[str, ...],
    ) -> ClaimAdjudicationOutcome:
        return ClaimAdjudicationOutcome(
            decision=Decision.REVIEW,
            adjudication_result=None,
            source_evidence=evidence,
            policy_context=policy_context,
            review_reasons=reasons,
        )
