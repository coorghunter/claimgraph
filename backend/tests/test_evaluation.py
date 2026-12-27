from decimal import Decimal

from app.document_processing import ExtractionMethod
from app.evaluation import evaluate_claim
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)


def _reference_claim(
    *,
    patient_status: str = "ocr_read",
    line_items: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    values = {
        "patient_name": "Asha Rao",
        "hospital_name": "City Hospital",
        "admission_date": "2026-01-02",
        "discharge_date": "2026-01-05",
        "diagnosis": "Dengue fever",
        "total_billed": Decimal("15.00"),
        "invoice_number": "INV/15",
    }
    return {
        "claim_id": "CLM001",
        "fields": {
            field: {
                "value": value,
                "status": patient_status if field == "patient_name" else "ocr_read",
                "provenance": [{"source": "bill.pdf", "page": 1}],
                "notes": None,
            }
            for field, value in values.items()
        },
        "bill_line_items": line_items or [],
    }


def _prediction(
    *,
    patient_candidates: list[EvidenceCandidate] | None = None,
    line_items: list[BillLineItemEvidence] | None = None,
    invoice_candidates: list[EvidenceCandidate] | None = None,
    total_candidates: list[EvidenceCandidate] | None = None,
) -> EvidenceExtractionResult:
    candidate_lists = {
        EvidenceField.PATIENT_NAME: patient_candidates or [],
        EvidenceField.HOSPITAL_NAME: [],
        EvidenceField.ADMISSION_DATE: [],
        EvidenceField.DISCHARGE_DATE: [],
        EvidenceField.DIAGNOSIS: [],
        EvidenceField.DOCTOR_NAME: [],
        EvidenceField.TOTAL_BILLED: [],
        EvidenceField.INVOICE_NUMBER: [],
    }
    return EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=candidate_lists[EvidenceField.PATIENT_NAME] or None,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=line_items or None,
        total_billed=total_candidates or None,
        invoice_numbers=invoice_candidates or None,
        conflicting_fields=[],
        financial_validations=[],
    )


def _patient_candidate(value: str) -> EvidenceCandidate:
    return EvidenceCandidate(
        field_name=EvidenceField.PATIENT_NAME,
        extracted_value=value,
        normalized_value=value.casefold(),
        original_text=value,
        supporting_text=value,
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )


def _financial_candidate(
    field: EvidenceField,
    value: str,
    source: str,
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


def _bill_item(
    description: str,
    amount: str,
    source: str,
) -> BillLineItemEvidence:
    return BillLineItemEvidence(
        description=description,
        amount=Decimal(amount),
        original_text=f"{description} {amount}",
        supporting_text=f"{description} {amount}",
        source_filename=source,
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )


def test_evaluate_claim_classifies_exact_match() -> None:
    report = evaluate_claim(
        _reference_claim(),
        _prediction(patient_candidates=[_patient_candidate("Asha Rao")]),
    )

    field = report["fields"]["patient_name"]
    assert field["result"] == "exact_match"
    assert field["predictions"][0]["source"] == "bill.pdf"
    assert field["reference"]["verification_status"] == "ocr_read"
    assert field["reference"]["provenance"] == [
        {"source": "bill.pdf", "page": 1}
    ]


def test_evaluate_claim_classifies_mismatch() -> None:
    report = evaluate_claim(
        _reference_claim(),
        _prediction(patient_candidates=[_patient_candidate("Asha Iyer")]),
    )

    assert report["fields"]["patient_name"]["result"] == "mismatch"


def test_evaluate_claim_classifies_missing_prediction() -> None:
    report = evaluate_claim(_reference_claim(), _prediction())

    assert report["fields"]["patient_name"]["result"] == "missing_prediction"


def test_ambiguous_reference_is_not_scored_as_verified_match() -> None:
    report = evaluate_claim(
        _reference_claim(patient_status="ocr_ambiguous"),
        _prediction(patient_candidates=[_patient_candidate("Asha Rao")]),
    )

    field = report["fields"]["patient_name"]
    assert field["result"] == "ambiguous_reference"
    assert field["predictions"][0]["value"] == "Asha Rao"
    assert field["reference"]["verification_status"] == "ocr_ambiguous"


def test_financial_reconciliation_reports_counts_and_aggregate_sums() -> None:
    reference_items = [
        {
            "amount": Decimal("10.00"),
            "description": "Room rent",
            "source": "bill.pdf",
            "page": 1,
            "status": "ocr_read",
        },
        {
            "amount": Decimal("5.00"),
            "description": "Nursing",
            "source": "bill.pdf",
            "page": 1,
            "status": "ocr_ambiguous",
        },
    ]
    predicted_items = [
        BillLineItemEvidence(
            description="Room rent",
            amount=Decimal("10.00"),
            original_text="Room rent 10.00",
            supporting_text="Room rent 10.00",
            source_filename="bill.pdf",
            page_number=1,
            extraction_method=ExtractionMethod.PDF_TEXT,
        )
    ]

    report = evaluate_claim(
        _reference_claim(line_items=reference_items),
        _prediction(line_items=predicted_items),
    )

    financial = report["bill_line_items"]
    assert financial["reference"]["count"] == 2
    assert financial["reference"]["sum"] == Decimal("15.00")
    assert financial["reference"]["verified_count"] == 1
    assert financial["reference"]["verified_sum"] == Decimal("10.00")
    assert financial["reference"]["ambiguous_count"] == 1
    assert financial["reference"]["ambiguous_sum"] == Decimal("5.00")
    assert financial["prediction"]["count"] == 1
    assert financial["prediction"]["sum"] == Decimal("10.00")
    assert financial["reconciliation"]["count_difference"] == -1
    assert financial["reconciliation"]["sum_difference"] == Decimal("-5.00")
    assert "match description and amount" in financial[
        "comparison_scope"
    ]


def test_duplicate_invoice_copies_have_separate_raw_and_deduplicated_results() -> None:
    line_items = [
        {
            "amount": Decimal("12.00"),
            "description": "Room rent",
            "source": "scan_02.pdf",
            "page": 1,
            "status": "ocr_read",
        },
        {
            "amount": Decimal("3.00"),
            "description": "Nursing charges",
            "source": "scan_02.pdf",
            "page": 1,
            "status": "ocr_read",
        },
    ]
    predicted_items = [
        _bill_item("Room rent", "12.00", source)
        for source in ("scan_02.pdf", "scan_03.pdf")
    ] + [
        _bill_item("Nursing charges", "3.00", source)
        for source in ("scan_02.pdf", "scan_03.pdf")
    ]
    invoice_candidates = [
        _financial_candidate(
            EvidenceField.INVOICE_NUMBER,
            "SUN/2026/91722",
            source,
        )
        for source in ("scan_02.pdf", "scan_03.pdf")
    ]
    total_candidates = [
        _financial_candidate(EvidenceField.TOTAL_BILLED, "15.00", source)
        for source in ("scan_02.pdf", "scan_03.pdf")
    ]

    report = evaluate_claim(
        _reference_claim(line_items=line_items),
        _prediction(
            line_items=predicted_items,
            invoice_candidates=invoice_candidates,
            total_candidates=total_candidates,
        ),
    )["bill_line_items"]

    diagnostics = report["diagnostics"]
    assert report["prediction"]["count"] == 4
    assert report["prediction"]["sum"] == Decimal("30.00")
    assert diagnostics["duplicate_invoices"] == [
        {
            "invoice_number": "SUN/2026/91722",
            "sources": ["scan_02.pdf", "scan_03.pdf"],
            "canonical_source": "scan_02.pdf",
            "duplicate_sources": ["scan_03.pdf"],
            "matching_line_item_count": 2,
            "content_match": "exact_description_and_amount_multiset",
            "totals_compatible": True,
        }
    ]
    assert diagnostics["duplicate_copy_prediction"]["count"] == 2
    assert diagnostics["raw"]["prediction_count"] == 4
    assert len(diagnostics["raw"]["extra_predicted_items"]) == 2
    assert diagnostics["duplicate_aware"]["prediction_count"] == 2
    assert diagnostics["duplicate_aware"]["extra_predicted_items"] == []
    assert diagnostics["duplicate_aware"]["missing_reference_items"] == {
        "verified": [],
        "ambiguous": [],
    }


def test_non_invoice_source_is_out_of_scope_not_a_bill_charge() -> None:
    reference_items = [
        {
            "amount": Decimal("9.00"),
            "description": "Room rent",
            "source": "scan_04.pdf",
            "page": 1,
            "status": "ocr_read",
        }
    ]
    predictions = [
        _bill_item("Room rent", "9.00", "scan_04.pdf"),
        _bill_item("Re Tab Paxtoprazole", "40.70", "IMG_4122.jpg"),
    ]

    report = evaluate_claim(
        _reference_claim(line_items=reference_items),
        _prediction(
            line_items=predictions,
            invoice_candidates=[
                _financial_candidate(
                    EvidenceField.INVOICE_NUMBER,
                    "APO/2026/60445",
                    "scan_04.pdf",
                )
            ],
        ),
    )["bill_line_items"]

    diagnostics = report["diagnostics"]
    assert report["prediction"]["count"] == 2
    assert report["prediction"]["sum"] == Decimal("49.70")
    assert diagnostics["out_of_scope_prediction"]["count"] == 1
    assert diagnostics["out_of_scope_prediction"]["sum"] == Decimal("40.70")
    assert diagnostics["out_of_scope_prediction"]["items"] == [
        {
            "amount": Decimal("40.70"),
            "description": "Re Tab Paxtoprazole",
            "source": "IMG_4122.jpg",
            "page": 1,
            "extraction_method": "pdf_text",
            "confidence": None,
            "diagnostic_disposition": "out_of_scope",
        }
    ]
    assert diagnostics["raw"]["prediction_count"] == 1
    assert diagnostics["raw"]["extra_predicted_items"] == []
    assert diagnostics["duplicate_aware"]["prediction_count"] == 1
