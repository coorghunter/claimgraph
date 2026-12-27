import time
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.adjudication import (
    AdjudicationContext,
    AdjudicationResult,
    Decision,
    PolicyProduct,
)
from app.claim_adjudication import ClaimAdjudicationOutcome
from app.claims_officer_review import (
    OfficerDecision,
    ReviewAuditQuery,
    ReviewAuditRecord,
)
from app.core_decisions import DecisionSubmission
from app.document_processing import (
    ExtractionMethod,
    PageClassification,
    PageDocumentType,
)
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.fraud_signals import (
    FraudSignal,
    FraudSignalReport,
    FraudSignalType,
    SignalClassification,
    SignalProvenance,
    SignalSeverity,
)
from app.jobs import (
    ClaimJobResult,
    ClaimJobService,
    InMemoryJobQueue,
    InMemoryJobStore,
    JobState,
)
from app.persistence import (
    SQLAlchemyDecisionSubmissionStore,
    SQLAlchemyJobStore,
    SQLAlchemyReviewAuditStore,
    create_test_schema,
)
from app.rules import RulesVersion
from app.policy_context import PolicyContextResolution, PolicyContextStatus
from app.policy_reasoning import (
    ClauseReasoning,
    PolicyReasoningResult,
    PolicyReasoningStatus,
    SupportingEvidence,
)
from app.rules import ClaimType
from app.schemas import ClaimEvaluationRequest
from app.starr_soap import CoreDecision


def _result() -> ClaimJobResult:
    patient_age = EvidenceCandidate(
        field_name=EvidenceField.PATIENT_AGE,
        extracted_value="42",
        normalized_value="42",
        original_text="Patient Age: 42",
        supporting_text="Patient Age: 42",
        source_filename="discharge.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    line_item = BillLineItemEvidence(
        description="Treatment charges",
        amount=Decimal("100.25"),
        original_text="Treatment charges 100.25",
        supporting_text="Treatment charges 100.25",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    total = EvidenceCandidate(
        field_name=EvidenceField.TOTAL_BILLED,
        extracted_value="100.25",
        normalized_value="100.25",
        original_text="Total: 100.25",
        supporting_text="Total: 100.25",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    policy_number = EvidenceCandidate(
        field_name=EvidenceField.POLICY_NUMBER,
        extracted_value="POL-DOCUMENT-VERIFIED",
        normalized_value="pol-document-verified",
        original_text="Policy Number: POL-DOCUMENT-VERIFIED",
        supporting_text="Policy Number: POL-DOCUMENT-VERIFIED",
        source_filename="member-card.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    evidence = EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=None,
        patient_ages=[patient_age],
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=[line_item],
        total_billed=[total],
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
        policy_numbers=[policy_number],
    )
    fraud_signals = FraudSignalReport(
        claim_id="CLM001",
        signals=(
            FraudSignal(
                signal_type=FraudSignalType.FINANCIAL_DISCREPANCY,
                severity=SignalSeverity.MEDIUM,
                classification=SignalClassification.POSSIBLE_ANOMALY,
                reason="Verify the extracted financial values.",
                supporting_evidence=(
                    SignalProvenance(
                        source_filename="bill.pdf",
                        claim_id="CLM001",
                        field_name=EvidenceField.BILL_LINE_ITEMS,
                        page_number=1,
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    ),
                ),
            ),
        ),
    )
    policy_context = PolicyContextResolution(
        status=PolicyContextStatus.COMPLETE,
        context=AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER
        ),
        confirmed_missing_fields=(),
        unavailable_fields=(),
        review_reasons=(),
        lookup_failure_code="http_error",
        lookup_operation="GetPolicy",
        lookup_http_status=503,
    )
    adjudication_result = AdjudicationResult(
        policy_product=PolicyProduct.FAMILY_FLOATER,
        decision=Decision.PAYABLE,
        payable_amount=Decimal("100.25"),
        deductions=(),
        explanations=("The extracted total is payable.",),
        review_reasons=(),
        fraud_flags=(),
        source_evidence=evidence,
    )
    adjudication = ClaimAdjudicationOutcome(
        decision=Decision.PAYABLE,
        adjudication_result=adjudication_result,
        source_evidence=evidence,
        policy_context=policy_context,
        review_reasons=(),
    )
    support = SupportingEvidence(
        evidence_id="E1",
        claim_id="CLM001",
        field_name="bill_line_items",
        value="Treatment charges: 100.25",
        source_filename="bill.pdf",
        source_page=1,
        quotation="Treatment charges 100.25",
        extraction_method="pdf_text",
        confidence=None,
    )
    reasoning = PolicyReasoningResult(
        status=PolicyReasoningStatus.ANSWERED,
        reasoning="The source clause lists the relevant bill item.",
        citations=(
            ClauseReasoning(
                clause_id="5.1",
                product_name="Starr Family Floater",
                source_document="family_policy_wording.pdf",
                source_page=1,
                policy_fact="The item is not payable.",
                quotation="The item is not payable.",
                model_interpretation="The clause may be relevant to this item.",
                supporting_evidence=(support,),
            ),
        ),
        review_reasons=(),
        provider_name="openai_compatible",
        model_name="test-model",
        uncertainty=None,
        review_recommended=False,
    )
    failed_reasoning = PolicyReasoningResult(
        status=PolicyReasoningStatus.NEEDS_REVIEW,
        reasoning=None,
        citations=(),
        review_reasons=("The reasoning provider timed out.",),
        provider_name="openai_compatible",
        model_name="test-model",
        review_recommended=True,
        failure_code="timeout",
        diagnostic_code="timeout",
    )
    return ClaimJobResult(
        evidence=evidence,
        fraud_signals=fraud_signals,
        adjudication=adjudication,
        policy_reasoning=(reasoning, failed_reasoning),
        claim_type=ClaimType.DAY_CARE,
        page_classifications=(
            PageClassification(
                source_filename="bill.pdf",
                page_number=1,
                document_type=PageDocumentType.BILL,
                classification_confidence=0.95,
                extraction_method=ExtractionMethod.PDF_TEXT,
                extraction_confidence=None,
                uncertain=False,
                review_reason=None,
            ),
        ),
    )


def _request(
    *,
    policy_number: str | None = "POL-001",
) -> ClaimEvaluationRequest:
    return ClaimEvaluationRequest(
        claim_id="CLM001",
        policy_number=policy_number,
        files=["bill.pdf"],
        network=False,
    )


def test_job_and_all_result_components_survive_store_recreation(
    tmp_path,
) -> None:
    database_path = tmp_path / "claimgraph.sqlite"
    first_engine = create_engine(f"sqlite:///{database_path}")
    create_test_schema(first_engine)
    first_store = SQLAlchemyJobStore(first_engine)
    service = ClaimJobService(first_store, InMemoryJobQueue())

    queued = service.submit(
        _request(policy_number="POL-MANUAL-IGNORED"),
        rules_version=RulesVersion.M7,
    )
    service.mark_processing(queued.job_id)
    completed = service.mark_ready(queued.job_id, _result())
    with first_engine.connect() as connection:
        stored_policy_number = connection.execute(
            text(
                "SELECT policy_number FROM claim_jobs WHERE job_id = :job_id"
            ),
            {"job_id": queued.job_id},
        ).scalar_one()
    assert stored_policy_number == "POL-DOCUMENT-VERIFIED"
    first_engine.dispose()

    second_engine = create_engine(f"sqlite:///{database_path}")
    second_store = SQLAlchemyJobStore(second_engine)
    restored = second_store.get(queued.job_id)

    assert restored is not None
    assert second_store.latest_for_claim("CLM001") == restored
    assert restored.state is JobState.READY
    assert restored.request == queued.request
    assert restored.rules_version is RulesVersion.M7
    assert restored.result == completed.result
    assert restored.result is not None
    assert restored.result.evidence.bill_line_items[0].amount == Decimal(
        "100.25"
    )
    assert restored.result.evidence.patient_ages[0].extracted_value == "42"
    assert (
        restored.result.evidence.policy_numbers[0].extracted_value
        == "POL-DOCUMENT-VERIFIED"
    )
    assert (
        restored.result.evidence.policy_numbers[0].supporting_text
        == "Policy Number: POL-DOCUMENT-VERIFIED"
    )
    assert restored.result.fraud_signals.signals[0].signal_type is (
        FraudSignalType.FINANCIAL_DISCREPANCY
    )
    assert restored.result.adjudication.payable_amount == Decimal("100.25")
    assert restored.result.policy_reasoning[0].citations[0].source_page == 1
    assert restored.result.page_classifications[0].document_type is (
        PageDocumentType.BILL
    )
    assert restored.attempt_count == 1
    assert restored.progress_stage == "complete"
    assert restored.progress_completed == restored.progress_total
    assert restored.result.policy_reasoning[0].provider_name == (
        "openai_compatible"
    )
    assert restored.result.policy_reasoning[0].model_name == "test-model"
    assert restored.result.policy_reasoning[1].failure_code == "timeout"
    assert restored.result.policy_reasoning[1].diagnostic_code == "timeout"
    assert restored.result.adjudication.policy_context.lookup_failure_code == (
        "http_error"
    )
    assert restored.result.adjudication.policy_context.lookup_operation == (
        "GetPolicy"
    )
    assert restored.result.adjudication.policy_context.lookup_http_status == 503
    assert restored.result.claim_type is ClaimType.DAY_CARE
    assert restored.created_at.tzinfo == timezone.utc
    assert restored.started_at is not None
    assert restored.completed_at is not None
    assert restored.started_at <= restored.completed_at

    newer = ClaimJobService(
        second_store,
        InMemoryJobQueue(),
    ).submit(_request(), job_id="newer-job-for-same-claim")
    assert second_store.list_latest_jobs() == (newer,)
    assert second_store.list_latest_jobs(set()) == ()
    second_engine.dispose()


def test_processing_error_and_failure_timestamp_are_persisted(
    tmp_path,
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'failed.sqlite'}")
    create_test_schema(engine)
    store = SQLAlchemyJobStore(engine)
    service = ClaimJobService(store, InMemoryJobQueue())
    queued = service.submit(_request())

    service.mark_processing(queued.job_id)
    failed = service.mark_failed(
        queued.job_id,
        "DocumentProcessingError: unreadable source",
    )

    restored = SQLAlchemyJobStore(engine).get(queued.job_id)
    assert failed.state is JobState.FAILED
    assert restored is not None
    assert restored.state is JobState.FAILED
    assert restored.processing_error == (
        "DocumentProcessingError: unreadable source"
    )
    assert restored.attempt_count == 1
    assert restored.progress_stage == "failed"
    assert restored.completed_at is not None
    engine.dispose()


def test_job_lease_claim_renewal_expiry_and_fencing(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'leases.sqlite'}")
    create_test_schema(engine)
    store = SQLAlchemyJobStore(engine)
    service = ClaimJobService(store, InMemoryJobQueue())
    queued = service.submit(
        _request(),
        rules_version=RulesVersion.M7,
    )

    first_claim = service.claim_for_processing(
        queued.job_id,
        "worker-one",
        1,
    )
    assert first_claim is not None
    assert first_claim.state is JobState.PROCESSING
    assert first_claim.rules_version is RulesVersion.M7
    assert first_claim.lease_token is not None
    assert service.claim_for_processing(
        queued.job_id,
        "worker-two",
        1,
    ) is None

    assert service.renew_processing_lease(
        queued.job_id,
        first_claim.lease_token,
        0.05,
    )
    time.sleep(0.08)
    assert queued.job_id in service.recoverable_job_ids()

    restarted_service = ClaimJobService(
        SQLAlchemyJobStore(engine),
        InMemoryJobQueue(),
    )
    second_claim = restarted_service.claim_for_processing(
        queued.job_id,
        "worker-two",
        1,
    )
    assert second_claim is not None
    assert second_claim.rules_version is RulesVersion.M7
    assert second_claim.attempt_count == 2
    assert second_claim.progress_stage == "processing"
    assert second_claim.lease_token != first_claim.lease_token
    assert restarted_service.mark_claimed_ready(
        queued.job_id,
        first_claim.lease_token,
        _result(),
    ) is None
    failed = restarted_service.mark_claimed_failed(
        queued.job_id,
        second_claim.lease_token,
        "simulated worker failure",
    )
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.lease_token is None
    engine.dispose()


def test_retry_claimed_requeues_atomically_with_original_rules_version(
    tmp_path,
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'retry.sqlite'}")
    create_test_schema(engine)
    service = ClaimJobService(
        SQLAlchemyJobStore(engine),
        InMemoryJobQueue(),
    )
    queued = service.submit(
        _request(),
        rules_version=RulesVersion.M7,
    )
    first_claim = service.claim_for_processing(
        queued.job_id,
        "worker-one",
        5,
    )
    assert first_claim is not None

    retry = service.retry_claimed(
        queued.job_id,
        first_claim.lease_token,
        "TransientDocumentProcessingError",
    )
    assert retry is not None
    assert retry.state is JobState.QUEUED
    assert retry.rules_version is RulesVersion.M7
    assert retry.attempt_count == 1
    assert retry.lease_token is None
    assert retry.processing_error == "TransientDocumentProcessingError"

    second_claim = service.claim_for_processing(
        queued.job_id,
        "worker-two",
        5,
    )
    assert second_claim is not None
    assert second_claim.rules_version is RulesVersion.M7
    assert second_claim.attempt_count == 2
    assert second_claim.lease_token != first_claim.lease_token
    assert service.retry_claimed(
        queued.job_id,
        first_claim.lease_token,
        "stale retry",
    ) is None
    engine.dispose()


def test_in_memory_store_rejects_duplicate_job_id_without_changing_version() -> None:
    service = ClaimJobService(InMemoryJobStore(), InMemoryJobQueue())
    queued = service.submit(_request(), job_id="stable-job-id")

    with pytest.raises(ValueError, match="Duplicate job"):
        service.submit(
            _request(),
            rules_version=RulesVersion.M7,
            job_id="stable-job-id",
        )

    restored = service.get(queued.job_id)
    assert restored is not None
    assert restored.rules_version is RulesVersion.UNRESOLVED


def test_audit_history_is_durable_and_database_rejects_mutation(
    tmp_path,
) -> None:
    database_path = tmp_path / "audit.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")
    create_test_schema(engine)
    store = SQLAlchemyReviewAuditStore(engine)
    record = ReviewAuditRecord(
        record_id="audit-001",
        claim_id="CLM001",
        reviewer_id="officer-1",
        timestamp=datetime.now(timezone.utc),
        decision=OfficerDecision.REJECT,
        reason="Verified a material inconsistency.",
        automated_recommendation=OfficerDecision.APPROVE,
        overrides_automated_recommendation=True,
        policy_reasoning=_result().policy_reasoning,
    )
    store.append(record)
    engine.dispose()

    reopened_engine = create_engine(f"sqlite:///{database_path}")
    reopened_store = SQLAlchemyReviewAuditStore(reopened_engine)
    assert reopened_store.history("CLM001") == (record,)
    events, total = reopened_store.list_events(
        ReviewAuditQuery(
            claim_id="clm00",
            reviewer_id="OFFICER",
            decision=OfficerDecision.REJECT,
            overrides_only=True,
            limit=1,
        )
    )
    assert total == 1
    assert events == (record,)

    with pytest.raises(IntegrityError, match="append-only"):
        with reopened_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE claim_review_audit SET reason = 'changed' "
                    "WHERE record_id = 'audit-001'"
                )
            )

    with pytest.raises(IntegrityError):
        reopened_store.append(record)
    assert reopened_store.history("CLM001") == (record,)
    reopened_engine.dispose()


def test_core_decision_outbox_persists_request_id_and_lease_state(
    tmp_path,
) -> None:
    database_path = tmp_path / "core-decisions.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")
    create_test_schema(engine)
    audit_record = ReviewAuditRecord(
        record_id=str(uuid4()),
        claim_id="CLM-CORE",
        reviewer_id="officer-1",
        timestamp=datetime.now(timezone.utc),
        decision=OfficerDecision.APPROVE,
        reason=None,
        automated_recommendation=OfficerDecision.APPROVE,
        overrides_automated_recommendation=False,
    )
    SQLAlchemyReviewAuditStore(engine).append(audit_record)
    store = SQLAlchemyDecisionSubmissionStore(engine)
    queued = DecisionSubmission(
        submission_id=str(uuid4()),
        audit_record_id=audit_record.record_id,
        request_id=uuid4(),
        claim_id="CLM-CORE",
        decision=CoreDecision.APPROVE,
        payable_amount=Decimal("100.00"),
        remarks="Reviewed",
        status="queued",
        reconciliation_required=False,
        attempts=0,
    )
    saved = store.create(queued)
    assert saved.created_at is not None
    assert saved.updated_at is not None
    assert store.list_for_claim("CLM-CORE") == (saved,)
    assert store.list_for_claim("CLM-NOT-FOUND") == ()
    claimed = store.claim(saved.submission_id, "worker-one", 5)

    assert claimed is not None
    assert claimed.lease_token is not None
    assert store.claim(saved.submission_id, "worker-two", 5) is None
    assert store.begin_submission(
        saved.submission_id,
        claimed.lease_token,
    )
    assert store.mark_retry(saved.submission_id, claimed.lease_token)
    retryable = store.get(saved.submission_id)
    assert retryable is not None
    assert retryable.request_id == queued.request_id
    assert retryable.reconciliation_required
    assert retryable.status == "queued"
    assert saved.submission_id in store.recoverable_ids()
    engine.dispose()

    reopened = create_engine(f"sqlite:///{database_path}")
    recovered_store = SQLAlchemyDecisionSubmissionStore(reopened)
    recovered = recovered_store.get(saved.submission_id)
    assert recovered is not None
    assert recovered.request_id == queued.request_id
    assert recovered.audit_record_id == queued.audit_record_id
    assert recovered.payable_amount == Decimal("100.00")
    assert recovered.reconciliation_required
    assert recovered.created_at == saved.created_at
    assert recovered.updated_at is not None
    reopened.dispose()
