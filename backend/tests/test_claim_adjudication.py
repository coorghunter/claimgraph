from datetime import date
from decimal import Decimal

from app.adjudication import AdjudicationContext, Decision, PolicyProduct
from app.claim_adjudication import ClaimAdjudicationService
from app.document_processing import ExtractionMethod
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.policy_context import (
    PolicyContextResolver,
    PolicyContextResolution,
    PolicyContextStatus,
    PolicyFieldValue,
    PolicyMemberLookupData,
)
from app.starr_soap import (
    MemberPolicyLookupRequest,
    StarrConnectionError,
)


class FakeMemberPolicyLookup:
    def __init__(
        self,
        data: PolicyMemberLookupData | None = None,
        error: Exception | None = None,
    ) -> None:
        self.data = data
        self.error = error

    def lookup(
        self,
        request: MemberPolicyLookupRequest,
    ) -> PolicyMemberLookupData:
        if self.error is not None:
            raise self.error
        if self.data is None:
            raise AssertionError("Fake lookup has no configured result")
        return self.data


def _complete_policy_context(
    *,
    document_product: PolicyProduct | None = None,
) -> PolicyContextResolution:
    data = PolicyMemberLookupData(
        policy_product=PolicyFieldValue.verified(
            PolicyProduct.FAMILY_FLOATER
        ),
        admission_age=PolicyFieldValue.verified(42),
        sum_insured=PolicyFieldValue.verified(Decimal("500000")),
        first_policy_start_date=PolicyFieldValue.verified(
            date(2020, 1, 1)
        ),
        remaining_annual_limit=PolicyFieldValue.verified(
            Decimal("125000")
        ),
        continuous_coverage_confirmed=PolicyFieldValue.verified(True),
    )
    return PolicyContextResolver(FakeMemberPolicyLookup(data)).resolve(
        "POL-TEST-1",
        document_product=document_product,
    )


def _evidence() -> EvidenceExtractionResult:
    line = BillLineItemEvidence(
        description="Treatment charges",
        amount=Decimal("1000"),
        original_text="Treatment charges 1000",
        supporting_text="Treatment charges 1000",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    total = EvidenceCandidate(
        field_name=EvidenceField.TOTAL_BILLED,
        extracted_value="1000",
        normalized_value="1000",
        original_text="Total Billed: 1000",
        supporting_text="Total Billed: 1000",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    diagnosis = EvidenceCandidate(
        field_name=EvidenceField.DIAGNOSIS,
        extracted_value="Dengue fever",
        normalized_value="dengue fever",
        original_text="Diagnosis: Dengue fever",
        supporting_text="Diagnosis: Dengue fever",
        source_filename="discharge.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    return EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=None,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=[diagnosis],
        doctor_names=None,
        bill_line_items=[line],
        total_billed=[total],
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )


def test_service_delegates_to_adjudicator_with_resolved_policy_values() -> None:
    evidence = _evidence()
    policy_resolution = _complete_policy_context()
    claim_context = AdjudicationContext(
        policy_product=PolicyProduct.SENIOR_CARE,
        hospitalization_hours=Decimal("24"),
        is_day_care=False,
        is_accident=True,
        room_days=Decimal("1"),
        admission_age=99,
        sum_insured=Decimal("1"),
        remaining_annual_limit=Decimal("1"),
    )

    outcome = ClaimAdjudicationService().adjudicate(
        evidence,
        policy_resolution,
        claim_context,
    )

    assert outcome.decision is Decision.PAYABLE
    assert outcome.payable_amount == Decimal("1000.00")
    assert outcome.adjudication_result is not None
    assert outcome.adjudication_result.policy_product is (
        PolicyProduct.FAMILY_FLOATER
    )
    assert outcome.adjudication_result.source_evidence is evidence
    assert outcome.source_evidence is evidence
    assert outcome.policy_context is policy_resolution


def test_service_returns_review_for_partial_policy_context() -> None:
    policy_data = PolicyMemberLookupData(
        policy_product=PolicyFieldValue.verified(
            PolicyProduct.FAMILY_FLOATER
        )
    )
    policy_resolution = PolicyContextResolver(
        FakeMemberPolicyLookup(policy_data)
    ).resolve("POL-TEST-2")
    evidence = _evidence()

    outcome = ClaimAdjudicationService().adjudicate(
        evidence,
        policy_resolution,
    )

    assert outcome.decision is Decision.REVIEW
    assert outcome.payable_amount is None
    assert outcome.adjudication_result is None
    assert outcome.source_evidence is evidence
    assert outcome.policy_context is policy_resolution
    assert any(
        "remaining_annual_limit" in reason
        for reason in outcome.review_reasons
    )


def test_conflicting_verified_products_block_deterministic_adjudication() -> None:
    policy_resolution = _complete_policy_context(
        document_product=PolicyProduct.SMART_HEALTH
    )
    assert policy_resolution.status is PolicyContextStatus.COMPLETE
    assert policy_resolution.product_conflict

    outcome = ClaimAdjudicationService().adjudicate(
        _evidence(),
        policy_resolution,
    )

    assert outcome.decision is Decision.REVIEW
    assert outcome.adjudication_result is None
    assert any("conflicts" in reason for reason in outcome.review_reasons)


def test_service_returns_review_when_policy_lookup_fails() -> None:
    policy_resolution = PolicyContextResolver(
        FakeMemberPolicyLookup(error=StarrConnectionError())
    ).resolve("POL-TEST-3")
    evidence = _evidence()

    outcome = ClaimAdjudicationService().adjudicate(
        evidence,
        policy_resolution,
    )

    assert outcome.decision is Decision.REVIEW
    assert outcome.payable_amount is None
    assert outcome.adjudication_result is None
    assert outcome.source_evidence is evidence
    assert outcome.policy_context is policy_resolution
    assert any(
        "lookup is unavailable" in reason
        for reason in outcome.review_reasons
    )


def test_unreliable_bill_amount_mandates_review_even_with_total_candidate() -> None:
    evidence = _evidence().model_copy(
        update={
            "bill_review_required": True,
            "bill_review_reasons": [
                "Conflicting final billed-total candidates were found."
            ],
        }
    )
    context = AdjudicationContext(
        policy_product=PolicyProduct.FAMILY_FLOATER,
        hospitalization_hours=Decimal("24"),
        is_day_care=False,
        is_accident=True,
        room_days=Decimal("1"),
    )

    outcome = ClaimAdjudicationService().adjudicate(
        evidence,
        _complete_policy_context(),
        context,
    )

    assert outcome.decision is Decision.REVIEW
    assert outcome.payable_amount is None
    assert "Conflicting final billed-total candidates were found." in (
        outcome.review_reasons
    )
