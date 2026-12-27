from datetime import date
from decimal import Decimal

import pytest

from app.adjudication import (
    AdjudicationContext,
    Decision,
    PolicyProduct,
    adjudicate_claim,
)
from app.document_processing import (
    BillLineItemEvidence,
    ClaimProcessingResult,
    DocumentProcessingResult,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
    ExtractionMethod,
    PageProcessingResult,
)
from app.rules import (
    ClaimType,
    RulesVersion,
    admission_date_from_evidence,
    classify_claim_type,
    classify_claim_type_details,
    select_rules_version,
)
from app.jobs import ClaimJobService, InMemoryJobQueue, InMemoryJobStore
from app.schemas import ClaimEvaluationRequest


def _candidate(
    field: EvidenceField,
    value: str,
    source: str = "discharge.pdf",
) -> EvidenceCandidate:
    return EvidenceCandidate(
        field_name=field,
        extracted_value=value,
        normalized_value=value.casefold(),
        original_text=value,
        supporting_text=value,
        source_filename=source,
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )


def _line(description: str, amount: str) -> BillLineItemEvidence:
    return BillLineItemEvidence(
        description=description,
        amount=Decimal(amount),
        original_text=f"{description}: {amount}",
        supporting_text=f"{description}: {amount}",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )


def _evidence(
    total: str,
    items: list[BillLineItemEvidence],
    *,
    diagnosis: str = "Dengue fever",
    admission_date: str | None = None,
    discharge_date: str | None = None,
) -> EvidenceExtractionResult:
    return EvidenceExtractionResult(
        claim_id="M7-TEST",
        patient_names=None,
        hospital_names=None,
        admission_dates=(
            [_candidate(EvidenceField.ADMISSION_DATE, admission_date)]
            if admission_date
            else None
        ),
        discharge_dates=(
            [_candidate(EvidenceField.DISCHARGE_DATE, discharge_date)]
            if discharge_date
            else None
        ),
        diagnoses=[_candidate(EvidenceField.DIAGNOSIS, diagnosis)],
        doctor_names=None,
        bill_line_items=items or None,
        total_billed=[_candidate(EvidenceField.TOTAL_BILLED, total, "bill.pdf")],
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )


def _context(
    product: PolicyProduct,
    *,
    rules_version: RulesVersion,
    network_hospital: bool,
    admission_age: int = 60,
    is_day_care: bool = False,
    hospitalization_hours: str = "24",
) -> AdjudicationContext:
    return AdjudicationContext(
        policy_product=product,
        hospitalization_hours=Decimal(hospitalization_hours),
        is_day_care=is_day_care,
        is_accident=True,
        room_days=Decimal("1"),
        remaining_annual_limit=Decimal("1000000"),
        admission_age=admission_age,
        rules_version=rules_version,
        network_hospital=network_hospital,
    )


@pytest.mark.parametrize(
    ("admission_date", "expected"),
    [
        (date(2026, 12, 31), RulesVersion.M6),
        (date(2027, 1, 1), RulesVersion.M7),
    ],
)
def test_rules_version_uses_admission_date_boundary(
    admission_date: date,
    expected: RulesVersion,
) -> None:
    assert select_rules_version(admission_date) is expected
    assert select_rules_version(None) is RulesVersion.UNRESOLVED


def test_jobs_without_preflight_are_pinned_to_unresolved() -> None:
    service = ClaimJobService(InMemoryJobStore(), InMemoryJobQueue())
    job = service.submit(
        ClaimEvaluationRequest(
            claim_id="M7-TEST",
            policy_number="POL-TEST",
            files=["bill.pdf"],
            network=False,
        )
    )

    assert job.rules_version is RulesVersion.UNRESOLVED


@pytest.mark.parametrize(
    (
        "name",
        "product",
        "items",
        "total",
        "network",
        "age",
        "day_care",
        "hours",
        "m6_payable",
        "m7_payable",
    ),
    [
        (
            "same-day dialysis day care",
            PolicyProduct.FAMILY_FLOATER,
            [_line("Treatment charges", "50000")],
            "50000",
            True,
            45,
            True,
            "8",
            None,
            Decimal("50000.00"),
        ),
        (
            "day care bypasses room and proportionate deductions",
            PolicyProduct.FAMILY_FLOATER,
            [
                _line("Room rent", "10000"),
                _line("Nursing charges", "5000"),
                _line("Treatment charges", "35000"),
            ],
            "50000",
            True,
            45,
            True,
            "8",
            None,
            Decimal("50000.00"),
        ),
        (
            "family non-network",
            PolicyProduct.FAMILY_FLOATER,
            [_line("Treatment charges", "50000")],
            "50000",
            False,
            45,
            False,
            "24",
            Decimal("50000.00"),
            Decimal("42500.00"),
        ),
        (
            "senior non-network capped after other deductions",
            PolicyProduct.SENIOR_CARE,
            [
                _line("Gloves", "10000"),
                _line("Treatment charges", "50000"),
            ],
            "60000",
            False,
            70,
            False,
            "24",
            Decimal("40000.00"),
            Decimal("35000.00"),
        ),
        (
            "smart age-based and non-network co-pay",
            PolicyProduct.SMART_HEALTH,
            [_line("Treatment charges", "50000")],
            "50000",
            False,
            61,
            False,
            "24",
            Decimal("45000.00"),
            Decimal("37500.00"),
        ),
    ],
)
def test_m7_scenario_evaluation_cases(
    name: str,
    product: PolicyProduct,
    items: list[BillLineItemEvidence],
    total: str,
    network: bool,
    age: int,
    day_care: bool,
    hours: str,
    m6_payable: Decimal | None,
    m7_payable: Decimal,
) -> None:
    evidence = _evidence(total, items)
    m6 = adjudicate_claim(
        evidence,
        _context(
            product,
            rules_version=RulesVersion.M6,
            network_hospital=network,
            admission_age=age,
            is_day_care=day_care,
            hospitalization_hours=hours,
        ),
    )
    m7 = adjudicate_claim(
        evidence,
        _context(
            product,
            rules_version=RulesVersion.M7,
            network_hospital=network,
            admission_age=age,
            is_day_care=day_care,
            hospitalization_hours=hours,
        ),
    )

    assert m7.decision is Decision.PAYABLE, name
    assert m7.payable_amount == m7_payable, name
    assert m6.payable_amount == m6_payable, name


@pytest.mark.parametrize(
    ("product", "age", "network", "expected_rate"),
    [
        (PolicyProduct.SENIOR_CARE, 60, True, Decimal("0.20")),
        (PolicyProduct.SENIOR_CARE, 60, False, Decimal("0.30")),
        (PolicyProduct.FAMILY_FLOATER, 60, True, Decimal("0")),
        (PolicyProduct.FAMILY_FLOATER, 60, False, Decimal("0.15")),
        (PolicyProduct.SMART_HEALTH, 60, False, Decimal("0.15")),
        (PolicyProduct.SMART_HEALTH, 60, True, Decimal("0")),
        (PolicyProduct.SMART_HEALTH, 61, True, Decimal("0.10")),
        (PolicyProduct.SMART_HEALTH, 61, False, Decimal("0.25")),
    ],
)
def test_m7_network_and_plan_copay_combinations(
    product: PolicyProduct,
    age: int,
    network: bool,
    expected_rate: Decimal,
) -> None:
    evidence = _evidence(
        "1000",
        [_line("Treatment charges", "1000")],
    )

    outcome = adjudicate_claim(
        evidence,
        _context(
            product,
            rules_version=RulesVersion.M7,
            network_hospital=network,
            admission_age=age,
        ),
    )

    assert outcome.payable_amount == Decimal("1000") * (
        Decimal("1") - expected_rate
    )


def test_m7_unknown_network_status_requires_officer_review() -> None:
    evidence = _evidence("1000", [_line("Treatment charges", "1000")])

    outcome = adjudicate_claim(
        evidence,
        AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER,
            hospitalization_hours=Decimal("24"),
            is_day_care=False,
            is_accident=True,
            remaining_annual_limit=Decimal("10000"),
            rules_version=RulesVersion.M7,
            network_hospital=None,
        ),
    )

    assert outcome.decision is Decision.REVIEW
    assert outcome.payable_amount is None
    assert any("Network status" in reason for reason in outcome.review_reasons)


def test_senior_non_network_copay_is_capped_after_nonpayable_deductions() -> None:
    evidence = _evidence(
        "60000",
        [_line("Gloves", "10000"), _line("Treatment charges", "50000")],
    )

    outcome = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.SENIOR_CARE,
            rules_version=RulesVersion.M7,
            network_hospital=False,
        ),
    )

    assert outcome.payable_amount == Decimal("35000.00")
    assert any("capped at 30%" in item for item in outcome.explanations)


def test_day_care_keeps_nonpayable_and_cataract_sublimit_deductions() -> None:
    surgery = _line("Cataract surgery package", "40000")
    gloves = _line("Gloves", "10000")
    evidence = _evidence(
        "50000",
        [surgery, gloves],
        diagnosis="Cataract surgery",
        admission_date="2022-01-01",
    )

    outcome = adjudicate_claim(
        evidence,
        AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER,
            hospitalization_hours=Decimal("8"),
            is_day_care=True,
            is_accident=True,
            first_policy_start_date=date(2020, 1, 1),
            admission_age=50,
            remaining_annual_limit=Decimal("100000"),
            continuous_coverage_confirmed=True,
            cataract_eye_count=1,
            cataract_charge_items=(surgery,),
            rules_version=RulesVersion.M7,
            network_hospital=False,
        ),
    )

    assert outcome.payable_amount == Decimal("29750.00")
    assert {deduction.reason for deduction in outcome.deductions} == {
        "Gloves",
        "Cataract sub-limit",
        "Policy co-payment",
    }


def test_m7_day_care_does_not_bypass_initial_waiting_period() -> None:
    evidence = _evidence(
        "100",
        [_line("Dialysis charges", "100")],
        diagnosis="Dialysis",
        admission_date="2027-01-02",
    )

    outcome = adjudicate_claim(
        evidence,
        AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER,
            hospitalization_hours=Decimal("8"),
            is_day_care=True,
            is_accident=False,
            illness_contracted_date=date(2026, 1, 10),
            first_policy_start_date=date(2026, 1, 1),
            remaining_annual_limit=Decimal("10000"),
            rules_version=RulesVersion.M7,
            network_hospital=True,
        ),
    )

    assert outcome.decision is Decision.NOT_PAYABLE
    assert outcome.payable_amount == Decimal("0")
    assert any("clause 3.1" in item for item in outcome.explanations)


def test_day_care_classification_uses_eligible_procedure_and_evidence() -> None:
    evidence = _evidence(
        "100",
        [_line("Dialysis charges", "100")],
        diagnosis="Dialysis",
        admission_date="2027-01-02",
        discharge_date="2027-01-03",
    )
    processing = ClaimProcessingResult(
        claim_id="M7-TEST",
        documents=[
            DocumentProcessingResult(
                filename="discharge.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text=(
                            "Discharge Summary\n"
                            "Diagnosis: Dialysis\n"
                            "Treatment: Day-care dialysis"
                        ),
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            )
        ],
    )

    assert classify_claim_type(processing, evidence) is ClaimType.DAY_CARE


@pytest.mark.parametrize(
    "procedure",
    [
        "Cataract surgery",
        "Dialysis",
        "Chemotherapy",
        "Lithotripsy",
        "Tonsillectomy",
        "Endoscopy",
    ],
)
def test_all_supported_procedure_categories_classify_same_day_as_day_care(
    procedure: str,
) -> None:
    evidence = _evidence(
        "100",
        [_line(f"{procedure} charges", "100")],
        diagnosis=procedure,
        admission_date="2027-01-02",
        discharge_date="2027-01-02",
    )
    processing = ClaimProcessingResult(claim_id="M7-TEST", documents=[])

    assert classify_claim_type(processing, evidence) is ClaimType.DAY_CARE


def test_same_day_discharge_classifies_eligible_procedure_as_day_care() -> None:
    evidence = _evidence(
        "100",
        [_line("Tonsillectomy charges", "100")],
        diagnosis="Tonsillectomy",
        admission_date="2027-01-02",
        discharge_date="2027-01-02",
    )
    processing = ClaimProcessingResult(claim_id="M7-TEST", documents=[])

    assert classify_claim_type(processing, evidence) is ClaimType.DAY_CARE


def test_same_day_is_day_care_only_for_an_eligible_procedure() -> None:
    evidence = _evidence(
        "100",
        [_line("Treatment charges", "100")],
        diagnosis="Dengue fever",
        admission_date="2027-01-02",
        discharge_date="2027-01-02",
    )
    processing = ClaimProcessingResult(claim_id="M7-TEST", documents=[])

    assert classify_claim_type(processing, evidence) is ClaimType.HOSPITALIZATION


def test_conflicting_day_care_and_inpatient_wording_requires_review() -> None:
    evidence = _evidence(
        "100",
        [_line("Dialysis charges", "100")],
        diagnosis="Dialysis",
        admission_date="2027-01-02",
        discharge_date="2027-01-02",
    )
    processing = ClaimProcessingResult(
        claim_id="M7-TEST",
        documents=[
            DocumentProcessingResult(
                filename="discharge.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text=(
                            "Discharge Summary\n"
                            "Day-care dialysis\n"
                            "Inpatient hospitalization"
                        ),
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            )
        ],
    )

    classification = classify_claim_type_details(processing, evidence)

    assert classification.claim_type is ClaimType.UNKNOWN
    assert classification.review_reasons


def test_ambiguous_discharge_dates_require_day_care_review() -> None:
    evidence = _evidence(
        "100",
        [_line("Dialysis charges", "100")],
        diagnosis="Dialysis",
        admission_date="2027-01-02",
        discharge_date="2027-01-02",
    ).model_copy(
        update={
            "discharge_dates": [
                _candidate(EvidenceField.DISCHARGE_DATE, "2027-01-02"),
                _candidate(
                    EvidenceField.DISCHARGE_DATE,
                    "2027-01-03",
                    "second.pdf",
                ),
            ]
        }
    )
    processing = ClaimProcessingResult(claim_id="M7-TEST", documents=[])

    classification = classify_claim_type_details(processing, evidence)

    assert classification.claim_type is ClaimType.UNKNOWN
    assert any("ambiguous" in reason for reason in classification.review_reasons)


def test_ambiguous_admission_dates_do_not_select_a_rules_version() -> None:
    evidence = _evidence(
        "100",
        [_line("Treatment charges", "100")],
        admission_date="2026-12-31",
    ).model_copy(
        update={
            "admission_dates": [
                _candidate(EvidenceField.ADMISSION_DATE, "2026-12-31"),
                _candidate(
                    EvidenceField.ADMISSION_DATE,
                    "2027-01-01",
                    "second.pdf",
                ),
            ]
        }
    )

    assert admission_date_from_evidence(evidence) is None
    assert select_rules_version(admission_date_from_evidence(evidence)) is (
        RulesVersion.UNRESOLVED
    )
