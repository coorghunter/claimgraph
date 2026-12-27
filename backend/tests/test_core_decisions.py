import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from threading import Event, Thread
import time
from uuid import uuid4

from app.adjudication import (
    AdjudicationContext,
    AdjudicationResult,
    Decision,
    PolicyProduct,
)
from app.claim_adjudication import (
    ClaimAdjudicationOutcome,
    ClaimAdjudicationService,
)
from app.claims_officer_review import (
    ClaimReviewPacket,
    ClaimsOfficerReviewService,
    OfficerDecision,
)
from app.core_decisions import (
    CoreDecisionSubmissionService,
    InMemoryDecisionSubmissionStore,
)
from app.dataset.service import DatasetService
from app.document_processing.processor import DocumentProcessor
from app.evidence.models import EvidenceExtractionResult
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalReport, FraudSignalService
from app.jobs import ClaimJobService, InMemoryJobQueue, InMemoryJobStore
from app.policy_context import (
    PolicyContextResolution,
    PolicyContextResolver,
    PolicyContextStatus,
    UnavailableMemberPolicyLookup,
)
from app.starr_soap import (
    CoreDecision,
    StarrClaimStatus,
    StarrConnectionError,
    StarrDecisionSubmission,
    StarrDecisionSubmissionResult,
)
from app.policy_reasoning import PolicyClauseReasoningService
from app.worker import ClaimProcessingWorker


def _review_packet(
    *,
    adjudication_decision: Decision = Decision.PAYABLE,
) -> tuple[ClaimsOfficerReviewService, ClaimReviewPacket]:
    evidence = EvidenceExtractionResult(
        claim_id="CLM-CORE-1",
        patient_names=None,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=None,
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )
    adjudication_result = (
        AdjudicationResult(
            policy_product=PolicyProduct.FAMILY_FLOATER,
            decision=adjudication_decision,
            payable_amount=Decimal("900.00"),
            deductions=(),
            explanations=(),
            review_reasons=(),
            fraud_flags=(),
            source_evidence=evidence,
        )
        if adjudication_decision is not Decision.REVIEW
        else None
    )
    context = PolicyContextResolution(
        status=PolicyContextStatus.COMPLETE,
        context=AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER
        ),
        confirmed_missing_fields=(),
        unavailable_fields=(),
        review_reasons=(),
    )
    outcome = ClaimAdjudicationOutcome(
        decision=adjudication_decision,
        adjudication_result=adjudication_result,
        source_evidence=evidence,
        policy_context=context,
        review_reasons=(),
    )
    review_service = ClaimsOfficerReviewService()
    packet = review_service.present_claim(
        evidence,
        FraudSignalReport(claim_id=evidence.claim_id, signals=()),
        outcome,
    )
    return review_service, packet


class FakeCore:
    def __init__(
        self,
        submit_results: list[object],
        status_results: list[object] | None = None,
    ) -> None:
        self.submit_results = list(submit_results)
        self.status_results = list(status_results or [])
        self.submissions: list[StarrDecisionSubmission] = []
        self.status_queries: list[str] = []
        self.submit_started = Event()
        self.allow_submit = Event()

    def submit_claim_decision(
        self,
        submission: StarrDecisionSubmission,
    ) -> StarrDecisionSubmissionResult:
        self.submissions.append(submission)
        self.submit_started.set()
        if not self.allow_submit.is_set():
            self.allow_submit.set()
        result = self.submit_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get_claim_status(self, claim_id: str) -> StarrClaimStatus:
        self.status_queries.append(claim_id)
        result = self.status_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _record(
    service: ClaimsOfficerReviewService,
    packet,
    decision: OfficerDecision = OfficerDecision.APPROVE,
):
    reason = (
        "Officer decision differs from the automated recommendation."
        if decision is not packet.automated_recommendation
        else None
    )
    return service.record_decision(
        packet,
        reviewer_id="officer-1",
        decision=decision,
        reason=reason,
    )


def test_submission_persists_stable_request_id_and_core_result() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    store = InMemoryDecisionSubmissionStore()
    core = FakeCore(
        [
            StarrDecisionSubmissionResult(
                reference_number="CORE-REF-1",
                status="ACCEPTED",
            )
        ]
    )
    service = CoreDecisionSubmissionService(store, core)
    queued = service.enqueue(packet, record)

    assert queued.status == "queued"
    assert queued.request_id
    service.process(queued.submission_id)
    completed = service.get(queued.submission_id)

    assert completed is not None
    assert completed.status == "submitted"
    assert completed.request_id == queued.request_id
    assert completed.core_reference_number == "CORE-REF-1"
    assert completed.core_status == "ACCEPTED"
    assert completed.core_payable_amount is None
    assert core.submissions[0].request_id == queued.request_id
    assert core.submissions[0].payable_amount == Decimal("900.00")


def test_ambiguous_submission_reconciles_without_duplicate_submit() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    store = InMemoryDecisionSubmissionStore()
    core = FakeCore(
        [StarrDecisionSubmissionResult("UNUSED", "ACCEPTED")],
        [
            StarrClaimStatus(
                status="ACCEPTED",
                reference_number="RECONCILED-1",
                payable_amount=Decimal("875.00"),
            )
        ],
    )
    service = CoreDecisionSubmissionService(store, core)
    queued = service.enqueue(packet, record)
    token_holder = store.claim(queued.submission_id, "stopped-worker", 0.01)
    assert token_holder is not None and token_holder.lease_token is not None
    assert store.begin_submission(
        queued.submission_id,
        token_holder.lease_token,
    )
    time.sleep(0.02)

    restarted_service = CoreDecisionSubmissionService(store, core)
    restarted_service.process(queued.submission_id)
    completed = restarted_service.get(queued.submission_id)

    assert completed is not None
    assert completed.status == "submitted"
    assert completed.core_reference_number == "RECONCILED-1"
    assert completed.core_status == "ACCEPTED"
    assert completed.core_payable_amount == Decimal("875.00")
    assert core.status_queries == ["CLM-CORE-1"]
    assert core.submissions == []


def test_recovery_reuses_request_id_after_no_remote_reference() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    store = InMemoryDecisionSubmissionStore()
    core = FakeCore(
        [
            StarrConnectionError(),
            StarrDecisionSubmissionResult("RETRY-REF", "ACCEPTED"),
        ],
        [
            StarrClaimStatus(
                status="NOT_RECORDED",
                reference_number=None,
                payable_amount=None,
            )
        ],
    )
    first_worker = CoreDecisionSubmissionService(store, core)
    queued = first_worker.enqueue(packet, record)
    first_worker.process(queued.submission_id)
    retryable = first_worker.get(queued.submission_id)
    assert retryable is not None
    assert retryable.status == "queued"
    assert retryable.reconciliation_required
    original_request_id = retryable.request_id

    restarted_worker = CoreDecisionSubmissionService(store, core)
    restarted_worker.process(queued.submission_id)
    completed = restarted_worker.get(queued.submission_id)

    assert completed is not None
    assert completed.status == "submitted"
    assert len(core.submissions) == 2
    assert {
        submission.request_id for submission in core.submissions
    } == {original_request_id}
    assert core.status_queries == ["CLM-CORE-1"]


def test_duplicate_enqueue_for_same_audit_record_is_idempotent() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    core = FakeCore([StarrDecisionSubmissionResult("REF", "ACCEPTED")])
    service = CoreDecisionSubmissionService(
        InMemoryDecisionSubmissionStore(),
        core,
    )

    first = service.enqueue(packet, record)
    duplicate = service.enqueue(packet, record)

    assert duplicate.submission_id == first.submission_id
    assert duplicate.request_id == first.request_id


def test_concurrent_workers_cannot_submit_same_outbox_item_twice() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    store = InMemoryDecisionSubmissionStore()

    class BlockingCore(FakeCore):
        def submit_claim_decision(
            self,
            submission: StarrDecisionSubmission,
        ) -> StarrDecisionSubmissionResult:
            self.submissions.append(submission)
            self.submit_started.set()
            self.allow_submit.wait(timeout=2)
            return StarrDecisionSubmissionResult("REF", "ACCEPTED")

    core = BlockingCore([])
    service_one = CoreDecisionSubmissionService(store, core, lease_seconds=5)
    service_two = CoreDecisionSubmissionService(store, core, lease_seconds=5)
    queued = service_one.enqueue(packet, record)
    thread = Thread(target=service_one.process, args=(queued.submission_id,))
    thread.start()
    assert core.submit_started.wait(timeout=2)
    service_two.process(queued.submission_id)
    core.allow_submit.set()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert len(core.submissions) == 1
    stored = service_two.get(queued.submission_id)
    assert stored is not None and stored.status == "submitted"


def test_unavailable_payable_amount_blocks_approval_submission() -> None:
    review_service, packet = _review_packet(
        adjudication_decision=Decision.REVIEW
    )
    record = _record(review_service, packet, OfficerDecision.APPROVE)
    store = InMemoryDecisionSubmissionStore()
    core = FakeCore([])
    service = CoreDecisionSubmissionService(store, core)

    blocked = service.enqueue(packet, record)
    service.process(blocked.submission_id)

    assert blocked.status == "blocked"
    assert blocked.error_code == "PAYABLE_AMOUNT_UNAVAILABLE"
    assert blocked.request_id
    assert core.submissions == []


def test_invalid_audit_identity_or_decision_is_rejected() -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    invalid = record.__class__(
        **{
            **record.__dict__,
            "reviewer_id": " ",
            "timestamp": datetime.now(timezone.utc),
        }
    )
    service = CoreDecisionSubmissionService(
        InMemoryDecisionSubmissionStore(),
        FakeCore([]),
    )

    try:
        service.enqueue(packet, invalid)
    except ValueError as exc:
        assert "authorized review" in str(exc)
    else:
        raise AssertionError("Invalid reviewer identity was accepted")


def test_worker_runs_core_decision_delivery_off_the_api_task(
    tmp_path,
) -> None:
    review_service, packet = _review_packet()
    record = _record(review_service, packet)
    core = FakeCore(
        [StarrDecisionSubmissionResult("WORKER-REF", "ACCEPTED")]
    )
    decision_service = CoreDecisionSubmissionService(
        InMemoryDecisionSubmissionStore(),
        core,
    )
    queued = decision_service.enqueue(packet, record)
    job_queue = InMemoryJobQueue()
    worker = ClaimProcessingWorker(
        job_service=ClaimJobService(InMemoryJobStore(), job_queue),
        queue=job_queue,
        dataset_service=DatasetService(tmp_path),
        document_processor=DocumentProcessor(),
        evidence_extractor=EvidenceExtractor(),
        fraud_signal_service=FraudSignalService(),
        policy_context_resolver=PolicyContextResolver(
            UnavailableMemberPolicyLookup()
        ),
        claim_adjudication_service=ClaimAdjudicationService(),
        policy_reasoning_service=PolicyClauseReasoningService(),
        decision_submission_service=decision_service,
    )

    async def run() -> None:
        await worker.process_decision_submission_background(
            queued.submission_id
        )
        await worker.shutdown(0)

    asyncio.run(run())

    completed = decision_service.get(queued.submission_id)
    assert completed is not None
    assert completed.status == "submitted"
    assert completed.core_reference_number == "WORKER-REF"
