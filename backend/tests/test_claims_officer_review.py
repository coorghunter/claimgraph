from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.adjudication import (
    AdjudicationContext,
    AdjudicationResult,
    Decision,
    PolicyProduct,
)
from app.claim_adjudication import ClaimAdjudicationOutcome
from app.claims_officer_review import (
    ClaimsOfficerReviewService,
    OfficerDecision,
)
from app.document_processing import ExtractionMethod
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
    FinancialValidation,
)
from app.fraud_signals import (
    FraudSignal,
    FraudSignalReport,
    FraudSignalService,
    FraudSignalType,
    SignalClassification,
    SignalProvenance,
    SignalSeverity,
)
from app.policy_context import PolicyContextResolution, PolicyContextStatus


def _evidence() -> EvidenceExtractionResult:
    patient = EvidenceCandidate(
        field_name=EvidenceField.PATIENT_NAME,
        extracted_value="Riya Sharma",
        normalized_value="riya sharma",
        original_text="Patient: Riya Sharma",
        supporting_text="Patient: Riya Sharma",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    policy_product = EvidenceCandidate(
        field_name=EvidenceField.POLICY_PRODUCT,
        extracted_value="Starr Family Floater",
        normalized_value="starr family floater",
        original_text="Starr Family Floater",
        supporting_text="Starr Family Floater: Policy Wording",
        source_filename="family_policy_wording.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
        confidence=0.98,
    )
    line_item = BillLineItemEvidence(
        description="Treatment charges",
        amount=Decimal("1000"),
        original_text="Treatment charges 1000",
        supporting_text="Treatment charges 1000",
        source_filename="bill.pdf",
        page_number=2,
        extraction_method=ExtractionMethod.OCR,
    )
    validation = FinancialValidation(
        line_item_sum=Decimal("1000"),
        total_billed=Decimal("1100"),
        difference=Decimal("100"),
        has_discrepancy=True,
        total_source_filename="bill.pdf",
        total_page_number=2,
    )
    return EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=[patient],
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=[line_item],
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[EvidenceField.PATIENT_NAME],
        financial_validations=[validation],
        policy_products=[policy_product],
    )


def _fraud_signals() -> FraudSignalReport:
    provenance = SignalProvenance(
        source_filename="bill.pdf",
        claim_id="CLM001",
        field_name=EvidenceField.PATIENT_NAME,
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    return FraudSignalReport(
        claim_id="CLM001",
        signals=(
            FraudSignal(
                signal_type=FraudSignalType.PATIENT_DETAIL_CONFLICT,
                severity=SignalSeverity.MEDIUM,
                classification=SignalClassification.POSSIBLE_ANOMALY,
                reason="Patient candidates conflict.",
                supporting_evidence=(provenance,),
            ),
        ),
    )


def _adjudication(
    evidence: EvidenceExtractionResult,
    decision: Decision = Decision.PAYABLE,
) -> ClaimAdjudicationOutcome:
    result = AdjudicationResult(
        policy_product=PolicyProduct.FAMILY_FLOATER,
        decision=decision,
        payable_amount=Decimal("900.00"),
        deductions=(),
        explanations=("Applied the verified policy rules.",),
        review_reasons=("Check the extracted patient conflict.",),
        fraud_flags=(),
        source_evidence=evidence,
    )
    policy_context = PolicyContextResolution(
        status=PolicyContextStatus.COMPLETE,
        context=AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER
        ),
        confirmed_missing_fields=(),
        unavailable_fields=(),
        review_reasons=(),
    )
    return ClaimAdjudicationOutcome(
        decision=decision,
        adjudication_result=result,
        source_evidence=evidence,
        policy_context=policy_context,
        review_reasons=result.review_reasons,
    )


def _packet(
    service: ClaimsOfficerReviewService,
    decision: Decision = Decision.PAYABLE,
):
    evidence = _evidence()
    return service.present_claim(
        evidence,
        _fraud_signals(),
        _adjudication(evidence, decision),
    )


def test_review_packet_preserves_evidence_provenance_and_explanations() -> None:
    service = ClaimsOfficerReviewService()
    evidence = _evidence()
    fraud_signals = _fraud_signals()
    adjudication = _adjudication(evidence)

    packet = service.present_claim(evidence, fraud_signals, adjudication)

    assert packet.evidence is evidence
    assert packet.evidence_provenance[0] is evidence.patient_names[0]
    assert packet.evidence_provenance[1] is evidence.bill_line_items[0]
    assert packet.evidence_provenance[2] is evidence.financial_validations[0]
    assert evidence.policy_products is not None
    assert evidence.policy_products[0] in packet.evidence_provenance
    assert packet.conflicts == (EvidenceField.PATIENT_NAME,)
    assert packet.fraud_signals is fraud_signals
    assert packet.adjudication is adjudication
    assert packet.adjudication_explanations == (
        "Applied the verified policy rules.",
        "Check the extracted patient conflict.",
    )
    assert packet.automated_recommendation is OfficerDecision.APPROVE


def test_age_signal_is_presented_without_automatic_rejection() -> None:
    age_candidates = [
        EvidenceCandidate(
            field_name=EvidenceField.PATIENT_AGE,
            extracted_value=value,
            normalized_value=value,
            original_text=source_text,
            supporting_text=source_text,
            source_filename=filename,
            page_number=1,
            extraction_method=ExtractionMethod.PDF_TEXT,
        )
        for value, source_text, filename in (
            ("42", "Patient Age: 42", "bill.pdf"),
            ("43", "Age: 43", "discharge.pdf"),
        )
    ]
    evidence = _evidence().model_copy(
        update={
            "patient_ages": age_candidates,
            "conflicting_fields": [
                EvidenceField.PATIENT_NAME,
                EvidenceField.PATIENT_AGE,
            ],
        }
    )
    signals = FraudSignalService().analyze(evidence)
    packet = ClaimsOfficerReviewService().present_claim(
        evidence,
        signals,
        _adjudication(evidence),
    )

    age_signal = next(
        signal
        for signal in packet.fraud_signals.signals
        if signal.signal_type is FraudSignalType.PATIENT_DETAIL_CONFLICT
    )
    assert age_signal.classification is SignalClassification.POSSIBLE_ANOMALY
    assert {
        source.field_name for source in age_signal.supporting_evidence
    } == {EvidenceField.PATIENT_AGE}
    assert {
        source.source_filename for source in age_signal.supporting_evidence
    } == {"bill.pdf", "discharge.pdf"}
    assert all(
        candidate in packet.evidence_provenance
        for candidate in age_candidates
    )
    assert EvidenceField.PATIENT_AGE in packet.conflicts
    assert packet.adjudication.decision is Decision.PAYABLE
    assert packet.adjudication.adjudication_result is not None
    assert packet.adjudication.adjudication_result.fraud_flags == ()
    assert packet.automated_recommendation is OfficerDecision.APPROVE


def test_review_packet_exposes_bill_uncertainty_and_adjustment_provenance() -> None:
    service = ClaimsOfficerReviewService()
    discount = EvidenceCandidate(
        field_name=EvidenceField.BILL_DISCOUNT,
        extracted_value="100",
        normalized_value="100",
        original_text="Rs. 100",
        supporting_text="Discount: Rs. 100",
        source_filename="bill.pdf",
        page_number=3,
        extraction_method=ExtractionMethod.OCR,
        candidate_confidence=0.82,
    )
    evidence = _evidence().model_copy(
        update={
            "bill_discounts": [discount],
            "bill_review_required": True,
            "bill_review_reasons": [
                "Conflicting final totals need officer review."
            ],
        }
    )
    packet = service.present_claim(
        evidence,
        _fraud_signals(),
        _adjudication(evidence, Decision.REVIEW),
    )

    assert discount in packet.evidence_provenance
    assert packet.unresolved_reasons == (
        "Check the extracted patient conflict.",
        "Conflicting final totals need officer review.",
    )


def test_review_packet_rejects_adjudication_for_different_evidence() -> None:
    evidence = _evidence()
    changed_evidence = evidence.model_copy(update={"patient_names": None})

    with pytest.raises(ValueError, match="reviewed evidence"):
        ClaimsOfficerReviewService().present_claim(
            evidence,
            _fraud_signals(),
            _adjudication(changed_evidence),
        )


@pytest.mark.parametrize(
    ("decision", "automated", "overrides"),
    [
        (OfficerDecision.APPROVE, Decision.PAYABLE, False),
        (OfficerDecision.PARTIAL, Decision.PAYABLE, True),
        (OfficerDecision.REJECT, Decision.NOT_PAYABLE, False),
        (OfficerDecision.QUERY, Decision.REVIEW, False),
    ],
)
def test_officer_decisions_are_supported(
    decision: OfficerDecision,
    automated: Decision,
    overrides: bool,
) -> None:
    service = ClaimsOfficerReviewService()
    packet = _packet(service, automated)
    reason = "Officer decision differs from the automated recommendation."

    record = service.record_decision(
        packet,
        reviewer_id="officer-17",
        decision=decision,
        reason=reason if overrides else None,
    )

    assert record.decision is decision
    assert record.overrides_automated_recommendation is overrides
    assert record.reviewer_id == "officer-17"
    assert record.reason == (reason if overrides else None)


def test_override_requires_reason_and_does_not_change_review_inputs() -> None:
    service = ClaimsOfficerReviewService()
    packet = _packet(service)
    evidence_before = packet.evidence.model_dump(mode="json")
    adjudication_before = packet.adjudication

    with pytest.raises(ValueError, match="reason is required"):
        service.record_decision(
            packet,
            reviewer_id="officer-17",
            decision=OfficerDecision.REJECT,
        )

    record = service.record_decision(
        packet,
        reviewer_id="officer-17",
        decision=OfficerDecision.REJECT,
        reason="Invoice conflict confirmed by the source document.",
    )

    assert record.overrides_automated_recommendation
    assert packet.evidence.model_dump(mode="json") == evidence_before
    assert packet.adjudication is adjudication_before
    assert service.history(packet.claim_id) == (record,)


def test_audit_history_is_append_only_and_records_utc_timestamp() -> None:
    service = ClaimsOfficerReviewService()
    packet = _packet(service)

    first = service.record_decision(
        packet,
        reviewer_id="officer-17",
        decision=OfficerDecision.APPROVE,
    )
    second = service.record_decision(
        packet,
        reviewer_id="officer-22",
        decision=OfficerDecision.REJECT,
        reason="Verified a material inconsistency.",
    )

    history = service.history("CLM001")
    assert history == (first, second)
    assert first.timestamp.tzinfo == timezone.utc
    assert second.timestamp.tzinfo == timezone.utc
    assert first.timestamp <= datetime.now(timezone.utc)
    assert history[0] is first
    assert history[1] is second
    assert service.history("CLM404") == ()
