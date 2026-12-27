from datetime import date
from decimal import Decimal

import pytest

from app.adjudication import (
    AdjudicationContext,
    Decision,
    PolicyProduct,
    adjudicate_claim,
)
from app.document_processing import ExtractionMethod
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)


def _candidate(
    field: EvidenceField,
    value: str,
    source: str = "bill.pdf",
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
    text = f"{description} {amount}"
    return BillLineItemEvidence(
        description=description,
        amount=Decimal(amount),
        original_text=text,
        supporting_text=text,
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
) -> EvidenceExtractionResult:
    return EvidenceExtractionResult(
        claim_id="test-claim",
        patient_names=None,
        hospital_names=None,
        admission_dates=(
            [_candidate(EvidenceField.ADMISSION_DATE, admission_date)]
            if admission_date
            else None
        ),
        discharge_dates=None,
        diagnoses=[_candidate(EvidenceField.DIAGNOSIS, diagnosis)],
        doctor_names=None,
        bill_line_items=items or None,
        total_billed=[_candidate(EvidenceField.TOTAL_BILLED, total)],
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )


def _context(
    product: PolicyProduct,
    **overrides: object,
) -> AdjudicationContext:
    values: dict[str, object] = {
        "policy_product": product,
        "hospitalization_hours": Decimal("24"),
        "is_day_care": False,
        "is_accident": True,
        "room_days": Decimal("1"),
        "admission_age": 60,
        "remaining_annual_limit": Decimal("1000000"),
    }
    values.update(overrides)
    return AdjudicationContext(**values)


@pytest.mark.parametrize(
    ("product", "age", "expected"),
    [
        (PolicyProduct.SENIOR_CARE, 60, Decimal("800.00")),
        (PolicyProduct.FAMILY_FLOATER, 60, Decimal("1000.00")),
        (PolicyProduct.SMART_HEALTH, 61, Decimal("900.00")),
    ],
)
def test_product_copay_rates_apply_after_other_deductions(
    product: PolicyProduct,
    age: int,
    expected: Decimal,
) -> None:
    evidence = _evidence("1000", [_line("Treatment charges", "1000")])

    result = adjudicate_claim(
        evidence,
        _context(product, admission_age=age),
    )

    assert result.decision == Decision.PAYABLE
    assert result.payable_amount == expected
    assert result.source_evidence is evidence


def test_payable_below_remaining_annual_limit_is_not_capped() -> None:
    evidence = _evidence("1000", [_line("Treatment charges", "1000")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            remaining_annual_limit=Decimal("1200"),
        ),
    )

    assert result.decision == Decision.PAYABLE
    assert result.payable_amount == Decimal("1000.00")
    assert not any(
        deduction.clause_reference.endswith("1.3")
        for deduction in result.deductions
    )


def test_payable_above_remaining_annual_limit_is_capped() -> None:
    evidence = _evidence("1000", [_line("Treatment charges", "1000")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.SENIOR_CARE,
            remaining_annual_limit=Decimal("600"),
        ),
    )

    annual_cap = next(
        deduction
        for deduction in result.deductions
        if deduction.clause_reference.endswith("1.3")
    )
    copayment = next(
        deduction
        for deduction in result.deductions
        if deduction.clause_reference.endswith("6.1")
    )
    assert result.decision == Decision.PAYABLE
    assert result.payable_amount == Decimal("600.00")
    assert copayment.amount == Decimal("200.00")
    assert annual_cap.amount == Decimal("200.00")


def test_missing_remaining_annual_limit_requires_review() -> None:
    evidence = _evidence("1000", [_line("Treatment charges", "1000")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            remaining_annual_limit=None,
        ),
    )

    assert result.decision == Decision.REVIEW
    assert result.payable_amount is None
    assert any(
        "remaining annual limit" in reason.casefold()
        for reason in result.review_reasons
    )


def test_smart_room_percent_uses_sum_insured_not_remaining_annual_limit() -> None:
    evidence = _evidence(
        "10000",
        [
            _line("Room rent", "8000"),
            _line("Treatment charges", "2000"),
        ],
    )

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.SMART_HEALTH,
            admission_age=65,
            sum_insured=Decimal("1000000"),
            remaining_annual_limit=Decimal("500000"),
        ),
    )

    assert result.decision == Decision.PAYABLE
    assert result.payable_amount == Decimal("9000.00")
    assert not any(
        deduction.clause_reference.endswith("4.1")
        for deduction in result.deductions
    )


def test_nonpayable_bill_item_is_deducted_with_its_source_evidence() -> None:
    gloves = _line("Gloves", "10")
    evidence = _evidence(
        "100",
        [gloves, _line("Treatment charges", "90")],
    )

    result = adjudicate_claim(
        evidence,
        _context(PolicyProduct.FAMILY_FLOATER),
    )

    deduction = next(item for item in result.deductions if item.clause_reference.endswith("5.1"))
    assert deduction.amount == Decimal("10.00")
    assert deduction.source_evidence == (gloves,)
    assert result.payable_amount == Decimal("90.00")


def test_room_limit_and_proportionate_deduction_precede_copay() -> None:
    evidence = _evidence(
        "9000",
        [
            _line("Room rent", "6000"),
            _line("Nursing charges", "2000"),
            _line("Pharmacy", "1000"),
        ],
    )

    result = adjudicate_claim(
        evidence,
        _context(PolicyProduct.SENIOR_CARE),
    )

    room_deduction = next(
        item for item in result.deductions if item.clause_reference.endswith("4.1")
    )
    proportionate = next(
        item for item in result.deductions if item.clause_reference.endswith("4.2")
    )
    assert room_deduction.amount == Decimal("1000.00")
    assert proportionate.amount == Decimal("333.33")
    assert not any(
        deduction.source_evidence
        and deduction.source_evidence[0].description == "Pharmacy"
        for deduction in result.deductions
    )
    assert result.payable_amount == Decimal("6133.34")


@pytest.mark.parametrize(
    ("product", "bill_total", "limit", "expected"),
    [
        (
            PolicyProduct.SENIOR_CARE,
            "33000",
            Decimal("30000"),
            Decimal("24000.00"),
        ),
        (
            PolicyProduct.FAMILY_FLOATER,
            "38000",
            Decimal("35000"),
            Decimal("35000.00"),
        ),
        (
            PolicyProduct.SMART_HEALTH,
            "43000",
            Decimal("40000"),
            Decimal("40000.00"),
        ),
    ],
)
def test_product_cataract_sublimit_and_waiting_period(
    product: PolicyProduct,
    bill_total: str,
    limit: Decimal,
    expected: Decimal,
) -> None:
    surgery_amount = Decimal(bill_total) - Decimal("2000")
    surgery = _line("Cataract surgery package", str(surgery_amount))
    admission_kit = _line("Admission kit", "2000")
    evidence = _evidence(
        bill_total,
        [surgery, admission_kit],
        diagnosis="Cataract",
        admission_date="2022-01-01",
    )

    result = adjudicate_claim(
        evidence,
        _context(
            product,
            first_policy_start_date=date(2020, 1, 1),
            continuous_coverage_confirmed=True,
            cataract_eye_count=1,
            cataract_charge_items=(surgery,),
        ),
    )

    assert result.decision == Decision.PAYABLE
    assert result.payable_amount == expected
    cataract_deduction = next(
        (item for item in result.deductions if item.clause_reference.endswith("4.3")),
        None,
    )
    assert (
        cataract_deduction.amount if cataract_deduction else Decimal("0")
    ) == surgery_amount - limit
    assert any(
        deduction.clause_reference.endswith("5.1")
        for deduction in result.deductions
    )


def test_smart_room_limit_without_sum_insured_requires_review() -> None:
    evidence = _evidence("1000", [_line("Room rent", "1000")])

    missing_sum_insured = adjudicate_claim(
        evidence,
        _context(PolicyProduct.SMART_HEALTH, admission_age=60),
    )
    missing_age = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.SMART_HEALTH,
            admission_age=None,
            sum_insured=Decimal("100000"),
        ),
    )

    assert missing_sum_insured.decision == Decision.REVIEW
    assert missing_sum_insured.payable_amount is None
    assert any(
        "sum insured" in reason.casefold()
        for reason in missing_sum_insured.review_reasons
    )
    assert missing_age.decision == Decision.REVIEW
    assert any(
        "admission age" in reason.casefold()
        for reason in missing_age.review_reasons
    )


def test_daycare_exception_and_missing_policy_start_require_review() -> None:
    evidence = _evidence("100", [_line("Treatment charges", "100")])
    daycare_result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            hospitalization_hours=Decimal("8"),
            is_day_care=True,
        ),
    )
    waiting_result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            is_accident=False,
            illness_contracted_date=date(2026, 1, 2),
            first_policy_start_date=None,
        ),
    )

    assert daycare_result.decision == Decision.REVIEW
    assert any("Annexure II" in reason for reason in daycare_result.review_reasons)
    assert waiting_result.decision == Decision.REVIEW
    assert any("policy start date" in reason for reason in waiting_result.review_reasons)


def test_illness_in_initial_waiting_period_is_not_payable() -> None:
    evidence = _evidence("100", [_line("Treatment charges", "100")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            is_accident=False,
            first_policy_start_date=date(2026, 1, 1),
            illness_contracted_date=date(2026, 1, 10),
        ),
    )

    assert result.decision == Decision.NOT_PAYABLE
    assert result.payable_amount == Decimal("0")
    assert any("clause 3.1" in explanation for explanation in result.explanations)


def test_cataract_before_24_months_is_not_payable() -> None:
    surgery = _line("Cataract surgery package", "20000")
    evidence = _evidence(
        "20000",
        [surgery],
        diagnosis="Cataract",
        admission_date="2021-12-31",
    )

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            first_policy_start_date=date(2020, 1, 1),
            continuous_coverage_confirmed=True,
            cataract_eye_count=1,
            cataract_charge_items=(surgery,),
        ),
    )

    assert result.decision == Decision.NOT_PAYABLE
    assert result.payable_amount == Decimal("0")
    assert any("clause 3.2" in explanation for explanation in result.explanations)


def test_short_non_daycare_stay_is_not_payable() -> None:
    evidence = _evidence("100", [_line("Treatment charges", "100")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            hospitalization_hours=Decimal("12"),
            is_day_care=False,
        ),
    )

    assert result.decision == Decision.NOT_PAYABLE
    assert result.payable_amount == Decimal("0")


def test_fraud_flag_is_preserved_and_requires_review_not_rejection() -> None:
    evidence = _evidence("100", [_line("Treatment charges", "100")])

    result = adjudicate_claim(
        evidence,
        _context(
            PolicyProduct.FAMILY_FLOATER,
            fraud_flags=("document mismatch",),
        ),
    )

    assert result.decision == Decision.REVIEW
    assert result.payable_amount is None
    assert result.fraud_flags == ("document mismatch",)
    assert not any(
        "document mismatch" in explanation and "denied" in explanation
        for explanation in result.explanations
    )
