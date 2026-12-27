from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from threading import Lock
from typing import Protocol, TypeAlias, TypeVar
from uuid import uuid4

from app.adjudication import Decision
from app.claim_adjudication import ClaimAdjudicationOutcome
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
    FinancialValidation,
)
from app.document_processing.models import PageClassification
from app.fraud_signals import FraudSignalReport
from app.policy_reasoning import PolicyReasoningResult
from app.rules import ClaimType, RulesVersion


class OfficerDecision(str, Enum):
    APPROVE = "approve"
    PARTIAL = "partial"
    REJECT = "reject"
    QUERY = "query"


EvidenceProvenance: TypeAlias = (
    EvidenceCandidate | BillLineItemEvidence | FinancialValidation
)


@dataclass(frozen=True)
class ClaimReviewPacket:
    claim_id: str
    evidence: EvidenceExtractionResult
    evidence_provenance: tuple[EvidenceProvenance, ...]
    conflicts: tuple[EvidenceField, ...]
    fraud_signals: FraudSignalReport
    adjudication: ClaimAdjudicationOutcome
    automated_recommendation: OfficerDecision
    adjudication_explanations: tuple[str, ...]
    policy_reasoning: tuple[PolicyReasoningResult, ...] = ()
    claim_type: ClaimType = ClaimType.UNKNOWN
    rules_version: RulesVersion = RulesVersion.UNRESOLVED
    network_status: bool | None = None
    unresolved_reasons: tuple[str, ...] = ()
    page_classifications: tuple[PageClassification, ...] = ()


@dataclass(frozen=True)
class ReviewAuditRecord:
    record_id: str
    claim_id: str
    reviewer_id: str
    timestamp: datetime
    decision: OfficerDecision
    reason: str | None
    automated_recommendation: OfficerDecision
    overrides_automated_recommendation: bool
    policy_reasoning: tuple[PolicyReasoningResult, ...] = ()


@dataclass(frozen=True)
class ReviewAuditQuery:
    search: str | None = None
    claim_id: str | None = None
    reviewer_id: str | None = None
    decision: OfficerDecision | None = None
    overrides_only: bool = False
    start_at: datetime | None = None
    end_before: datetime | None = None
    offset: int = 0
    limit: int = 50


class ReviewAuditStore(Protocol):
    def append(self, record: ReviewAuditRecord) -> None: ...

    def history(self, claim_id: str) -> tuple[ReviewAuditRecord, ...]: ...

    def list_events(
        self,
        query: ReviewAuditQuery,
    ) -> tuple[tuple[ReviewAuditRecord, ...], int]: ...


SubmissionT = TypeVar("SubmissionT")


class DecisionSubmissionBuilder(Protocol[SubmissionT]):
    def prepare(
        self,
        packet: ClaimReviewPacket,
        audit_record: ReviewAuditRecord,
    ) -> SubmissionT: ...

    def persist(self, submission: SubmissionT) -> SubmissionT: ...


class InMemoryReviewAuditStore:
    def __init__(self) -> None:
        self._records: list[ReviewAuditRecord] = []
        self._lock = Lock()

    def append(self, record: ReviewAuditRecord) -> None:
        with self._lock:
            if any(
                existing.record_id == record.record_id
                for existing in self._records
            ):
                raise ValueError(f"Duplicate audit record {record.record_id}")
            self._records.append(record)

    def history(self, claim_id: str) -> tuple[ReviewAuditRecord, ...]:
        with self._lock:
            return tuple(
                record
                for record in self._records
                if record.claim_id == claim_id
            )

    def list_events(
        self,
        query: ReviewAuditQuery,
    ) -> tuple[tuple[ReviewAuditRecord, ...], int]:
        with self._lock:
            records = [
                record
                for record in self._records
                if _matches_audit_query(record, query)
            ]
        records.sort(
            key=lambda record: (
                _utc_timestamp(record.timestamp),
                record.record_id,
            ),
            reverse=True,
        )
        total = len(records)
        return tuple(records[query.offset : query.offset + query.limit]), total


class ClaimsOfficerReviewService:
    """Prepare immutable review snapshots and append officer decisions."""

    def __init__(self, audit_store: ReviewAuditStore | None = None) -> None:
        self._audit_store = (
            audit_store if audit_store is not None else InMemoryReviewAuditStore()
        )

    def present_claim(
        self,
        evidence: EvidenceExtractionResult,
        fraud_signals: FraudSignalReport,
        adjudication: ClaimAdjudicationOutcome,
        policy_reasoning: tuple[PolicyReasoningResult, ...] = (),
        claim_type: ClaimType = ClaimType.UNKNOWN,
        rules_version: RulesVersion = RulesVersion.UNRESOLVED,
        network_status: bool | None = None,
        unresolved_reasons: tuple[str, ...] = (),
        page_classifications: tuple[PageClassification, ...] = (),
    ) -> ClaimReviewPacket:
        claim_id = evidence.claim_id
        if fraud_signals.claim_id != claim_id:
            raise ValueError("Fraud signals must belong to the reviewed claim")
        if adjudication.source_evidence != evidence:
            raise ValueError(
                "Adjudication must reference the reviewed evidence"
            )
        result = adjudication.adjudication_result
        if result is not None and result.source_evidence != evidence:
            raise ValueError(
                "Adjudication result must reference the reviewed evidence"
            )
        if result is not None and result.decision is not adjudication.decision:
            raise ValueError(
                "Adjudication outcome and result decisions must match"
            )
        explanations = (
            (*result.explanations, *adjudication.review_reasons)
            if result is not None
            else adjudication.review_reasons
        )
        return ClaimReviewPacket(
            claim_id=claim_id,
            evidence=evidence,
            evidence_provenance=_evidence_provenance(evidence),
            conflicts=tuple(evidence.conflicting_fields),
            fraud_signals=fraud_signals,
            adjudication=adjudication,
            automated_recommendation=_officer_recommendation(
                adjudication.decision
            ),
            adjudication_explanations=explanations,
            policy_reasoning=policy_reasoning,
            claim_type=claim_type,
            rules_version=rules_version,
            network_status=network_status,
            unresolved_reasons=tuple(
                dict.fromkeys(
                    (
                        *adjudication.review_reasons,
                        *evidence.bill_review_reasons,
                        *unresolved_reasons,
                    )
                )
            ),
            page_classifications=page_classifications,
        )

    def record_decision(
        self,
        packet: ClaimReviewPacket,
        reviewer_id: str,
        decision: OfficerDecision,
        reason: str | None = None,
    ) -> ReviewAuditRecord:
        record = self._build_decision_record(
            packet,
            reviewer_id,
            decision,
            reason,
        )
        self._audit_store.append(record)
        return record

    def record_decision_with_submission(
        self,
        packet: ClaimReviewPacket,
        reviewer_id: str,
        decision: OfficerDecision,
        submission_builder: DecisionSubmissionBuilder[SubmissionT],
        reason: str | None = None,
    ) -> tuple[ReviewAuditRecord, SubmissionT]:
        record = self._build_decision_record(
            packet,
            reviewer_id,
            decision,
            reason,
        )
        submission = submission_builder.prepare(packet, record)
        append_with_submission = getattr(
            self._audit_store,
            "append_with_submission",
            None,
        )
        if callable(append_with_submission):
            append_with_submission(record, submission)
        else:
            self._audit_store.append(record)
            submission = submission_builder.persist(submission)
        return record, submission

    @staticmethod
    def _build_decision_record(
        packet: ClaimReviewPacket,
        reviewer_id: str,
        decision: OfficerDecision,
        reason: str | None,
    ) -> ReviewAuditRecord:
        normalized_reviewer = reviewer_id.strip()
        if not normalized_reviewer:
            raise ValueError("Reviewer identity is required")
        normalized_reason = reason.strip() if reason and reason.strip() else None
        overrides = decision is not packet.automated_recommendation
        if overrides and normalized_reason is None:
            raise ValueError("A reason is required to override the recommendation")

        record = ReviewAuditRecord(
            record_id=str(uuid4()),
            claim_id=packet.claim_id,
            reviewer_id=normalized_reviewer,
            timestamp=datetime.now(timezone.utc),
            decision=decision,
            reason=normalized_reason,
            automated_recommendation=packet.automated_recommendation,
            overrides_automated_recommendation=overrides,
            policy_reasoning=packet.policy_reasoning,
        )
        return record

    def history(self, claim_id: str) -> tuple[ReviewAuditRecord, ...]:
        return self._audit_store.history(claim_id)

    def list_events(
        self,
        query: ReviewAuditQuery,
    ) -> tuple[tuple[ReviewAuditRecord, ...], int]:
        return self._audit_store.list_events(query)


def _officer_recommendation(decision: Decision) -> OfficerDecision:
    return {
        Decision.PAYABLE: OfficerDecision.APPROVE,
        Decision.NOT_PAYABLE: OfficerDecision.REJECT,
        Decision.REVIEW: OfficerDecision.QUERY,
    }[decision]


def _matches_audit_query(
    record: ReviewAuditRecord,
    query: ReviewAuditQuery,
) -> bool:
    timestamp = _utc_timestamp(record.timestamp)
    if query.search:
        normalized_search = query.search.casefold()
        if normalized_search not in (
            f"{record.claim_id} {record.reviewer_id}".casefold()
        ):
            return False
    if query.claim_id and query.claim_id.casefold() not in record.claim_id.casefold():
        return False
    if (
        query.reviewer_id
        and query.reviewer_id.casefold() not in record.reviewer_id.casefold()
    ):
        return False
    if query.decision is not None and record.decision is not query.decision:
        return False
    if query.overrides_only and not record.overrides_automated_recommendation:
        return False
    if query.start_at is not None and timestamp < _utc_timestamp(query.start_at):
        return False
    if (
        query.end_before is not None
        and timestamp >= _utc_timestamp(query.end_before)
    ):
        return False
    return True


def _utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _evidence_provenance(
    evidence: EvidenceExtractionResult,
) -> tuple[EvidenceProvenance, ...]:
    candidates: list[EvidenceProvenance] = []
    for field_candidates in (
        evidence.patient_names,
        evidence.patient_ages,
        evidence.hospital_names,
        evidence.admission_dates,
        evidence.discharge_dates,
        evidence.diagnoses,
        evidence.doctor_names,
        evidence.total_billed,
        evidence.bill_subtotals,
        evidence.bill_discounts,
        evidence.bill_taxes,
        evidence.bill_advances,
        evidence.invoice_numbers,
    ):
        candidates.extend(field_candidates or ())
    candidates.extend(evidence.bill_line_items or ())
    candidates.extend(evidence.financial_validations)
    candidates.extend(evidence.policy_products or ())
    return tuple(candidates)
