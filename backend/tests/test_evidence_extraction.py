from decimal import Decimal

import pytest

from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    OCRTextLine,
    PageProcessingResult,
)
from app.evidence import EvidenceExtractor, EvidenceField
from app.evidence.extractors import extract_policy_numbers


def _claim(
    text: str,
    *,
    confidence: float | None = None,
    method: ExtractionMethod = ExtractionMethod.OCR,
    filename: str = "document.pdf",
    page_number: int = 1,
) -> ClaimProcessingResult:
    return ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename=filename,
                pages=[
                    PageProcessingResult(
                        page_number=page_number,
                        text=text,
                        extraction_method=method,
                        confidence=confidence,
                    )
                ],
            )
        ],
    )


def test_extracts_supported_scalar_fields_and_provenance() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Patient Name: Riya Sharma",
                    "Patient Age: 42 years",
                    "Hospital Name: Starr Medical Centre",
                    "Admission Date: 21/11/2026",
                    "Discharge Date: 27-11-2026",
                    "Diagnosis: Dengue fever",
                    "Doctor Name: Dr. A. Mehta",
                    "Invoice Number: INV-123",
                    "Policy Number: POL-DOC-123",
                ]
            ),
            confidence=0.91,
        )
    )

    assert result.patient_names[0].extracted_value == "Riya Sharma"
    assert result.patient_ages[0].extracted_value == "42"
    assert result.patient_ages[0].field_name is EvidenceField.PATIENT_AGE
    assert result.patient_ages[0].source_filename == "document.pdf"
    assert result.patient_ages[0].page_number == 1
    assert result.patient_ages[0].supporting_text == "Patient Age: 42 years"
    assert result.patient_ages[0].extraction_method is ExtractionMethod.OCR
    assert result.patient_ages[0].confidence == 0.91
    assert result.hospital_names[0].extracted_value == "Starr Medical Centre"
    assert result.admission_dates[0].extracted_value == "2026-11-21"
    assert result.discharge_dates[0].extracted_value == "2026-11-27"
    assert result.diagnoses[0].extracted_value == "Dengue fever"
    assert result.doctor_names[0].extracted_value == "Dr. A. Mehta"
    assert result.invoice_numbers[0].extracted_value == "INV-123"
    assert result.policy_numbers[0].extracted_value == "POL-DOC-123"
    assert result.policy_numbers[0].field_name is EvidenceField.POLICY_NUMBER
    assert result.policy_numbers[0].source_filename == "document.pdf"
    assert result.policy_numbers[0].page_number == 1
    assert result.policy_numbers[0].supporting_text == (
        "Policy Number: POL-DOC-123"
    )
    assert result.patient_names[0].source_filename == "document.pdf"
    assert result.patient_names[0].page_number == 1
    assert result.patient_names[0].supporting_text == (
        "Patient Name: Riya Sharma"
    )
    assert result.patient_names[0].extraction_method is ExtractionMethod.OCR
    assert result.patient_names[0].confidence == 0.91


def test_ignores_ambiguous_patient_age_text() -> None:
    result = EvidenceExtractor().extract(
        _claim("Patient Name: Synthetic Person\nAge: about 42")
    )

    assert result.patient_ages is None


@pytest.mark.parametrize(
    ("text", "method", "expected"),
    [
        (
            "Starr Smart Health: Policy Wording",
            ExtractionMethod.PDF_TEXT,
            "Starr Smart Health",
        ),
        (
            "Plan: FAMILY FLOATER",
            ExtractionMethod.OCR,
            "Starr Family Floater",
        ),
    ],
)
def test_extracts_supported_policy_product_with_page_provenance(
    text: str,
    method: ExtractionMethod,
    expected: str,
) -> None:
    result = EvidenceExtractor().extract(
        _claim(
            text,
            method=method,
            confidence=0.93,
            filename="member-policy.pdf",
            page_number=2,
        )
    )

    assert result.policy_products is not None
    candidate = result.policy_products[0]
    assert candidate.field_name is EvidenceField.POLICY_PRODUCT
    assert candidate.extracted_value == expected
    assert candidate.source_filename == "member-policy.pdf"
    assert candidate.page_number == 2
    assert candidate.extraction_method is method
    assert candidate.confidence == 0.93
    assert candidate.supporting_text == text


def test_multiple_policy_products_are_preserved_and_flagged_as_conflicting() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "Starr Smart Health: Policy Wording\n"
            "Starr Senior Care: Policy Wording",
            method=ExtractionMethod.PDF_TEXT,
        )
    )

    assert result.policy_products is not None
    assert [
        candidate.extracted_value for candidate in result.policy_products
    ] == ["Starr Smart Health", "Starr Senior Care"]
    assert EvidenceField.POLICY_PRODUCT in result.conflicting_fields


def test_unsupported_plan_name_is_not_guessed() -> None:
    result = EvidenceExtractor().extract(_claim("Plan: Premium Plus"))

    assert result.policy_products is None
    assert EvidenceField.POLICY_PRODUCT not in result.conflicting_fields


def test_conflicting_policy_numbers_are_preserved_with_provenance() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "Policy Number: POL-DOC-123\n"
            "Policy Number: POL-DOC-456",
            filename="member-card.pdf",
            page_number=2,
        )
    )

    assert result.policy_numbers is not None
    assert [
        candidate.extracted_value for candidate in result.policy_numbers
    ] == ["POL-DOC-123", "POL-DOC-456"]
    assert all(
        candidate.source_filename == "member-card.pdf"
        and candidate.page_number == 2
        for candidate in result.policy_numbers
    )
    assert EvidenceField.POLICY_NUMBER in result.conflicting_fields


def test_extracts_policy_no_across_same_split_and_ocr_segmented_lines() -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="same-line.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Policy No: STH2402257",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="split-line.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Policy No:\nSTH 2402257",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="ocr-segmented.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Policy\nNo:\nSTH\n2402257",
                        extraction_method=ExtractionMethod.OCR,
                    )
                ],
            ),
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert result.policy_numbers is not None
    assert [
        candidate.extracted_value for candidate in result.policy_numbers
    ] == ["STH2402257", "STH2402257", "STH2402257"]
    assert [
        candidate.source_filename for candidate in result.policy_numbers
    ] == ["same-line.pdf", "split-line.pdf", "ocr-segmented.jpg"]
    assert EvidenceField.POLICY_NUMBER not in result.conflicting_fields


@pytest.mark.parametrize(
    ("text", "layout", "expected"),
    [
        (
            "STH2402257 Member ID: MEM-81 Policy No: "
            "Date: 2026-01-02",
            [
                OCRTextLine(text="STH2402257", x0=190, y0=10, x1=270, y1=20),
                OCRTextLine(text="Member ID:", x0=300, y0=10, x1=370, y1=20),
                OCRTextLine(text="MEM-81", x0=390, y0=10, x1=450, y1=20),
                OCRTextLine(text="Policy No:", x0=20, y0=10, x1=85, y1=20),
                OCRTextLine(text="Date:", x0=20, y0=35, x1=60, y1=45),
                OCRTextLine(
                    text="2026-01-02",
                    x0=75,
                    y0=35,
                    x1=150,
                    y1=45,
                ),
            ],
            ["STH2402257"],
        ),
        (
            "98765 ABC Policy Number: 2402257 STH "
            "Member ID: MEM-42 Date of Birth 2020-01-01",
            [
                OCRTextLine(
                    text="Policy Number:",
                    x0=10,
                    y0=10,
                    x1=100,
                    y1=20,
                ),
                OCRTextLine(
                    text="Policy Number:",
                    x0=230,
                    y0=10,
                    x1=320,
                    y1=20,
                ),
                OCRTextLine(text="STH", x0=10, y0=30, x1=35, y1=40),
                OCRTextLine(
                    text="2402257",
                    x0=40,
                    y0=30,
                    x1=95,
                    y1=40,
                ),
                OCRTextLine(text="ABC", x0=230, y0=30, x1=260, y1=40),
                OCRTextLine(
                    text="98765",
                    x0=265,
                    y0=30,
                    x1=310,
                    y1=40,
                ),
                OCRTextLine(text="Member ID:", x0=10, y0=50, x1=80, y1=60),
                OCRTextLine(text="MEM-42", x0=10, y0=70, x1=70, y1=80),
                OCRTextLine(
                    text="Date of Birth",
                    x0=230,
                    y0=50,
                    x1=310,
                    y1=60,
                ),
                OCRTextLine(
                    text="2020-01-01",
                    x0=230,
                    y0=70,
                    x1=305,
                    y1=80,
                ),
            ],
            ["STH2402257", "ABC98765"],
        ),
        (
            "STH2402257 No: Policy",
            [
                OCRTextLine(text="Policy", x0=20, y0=10, x1=65, y1=20),
                OCRTextLine(text="No:", x0=68, y0=10, x1=90, y1=20),
                OCRTextLine(
                    text="STH2402257",
                    x0=100,
                    y0=10,
                    x1=180,
                    y1=20,
                ),
            ],
            ["STH2402257"],
        ),
    ],
)
def test_policy_number_layout_association_preserves_provenance(
    text: str,
    layout: list[OCRTextLine],
    expected: list[str],
) -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="layout-policy.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=2,
                        text=text,
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.94,
                        layout=layout,
                    )
                ],
            )
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert result.policy_numbers is not None
    assert [
        candidate.extracted_value for candidate in result.policy_numbers
    ] == expected
    assert all(
        candidate.source_filename == "layout-policy.jpg"
        and candidate.page_number == 2
        and candidate.extraction_method is ExtractionMethod.OCR
        and candidate.confidence == 0.94
        for candidate in result.policy_numbers
    )
    assert all(
        "Policy" in candidate.supporting_text
        for candidate in result.policy_numbers
    )
    assert (
        EvidenceField.POLICY_NUMBER in result.conflicting_fields
    ) is (len(expected) > 1)


def test_layout_policy_numbers_aggregate_across_document_sources() -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="first-policy.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="STH2402257 Policy No:",
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.91,
                        layout=[
                            OCRTextLine(
                                text="Policy No:",
                                x0=10,
                                y0=10,
                                x1=75,
                                y1=20,
                            ),
                            OCRTextLine(
                                text="STH2402257",
                                x0=100,
                                y0=10,
                                x1=180,
                                y1=20,
                            ),
                        ],
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="second-policy.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=3,
                        text="Policy Number\nSTH2402257",
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.88,
                        layout=[
                            OCRTextLine(
                                text="Policy Number",
                                x0=30,
                                y0=10,
                                x1=110,
                                y1=20,
                            ),
                            OCRTextLine(
                                text="STH2402257",
                                x0=30,
                                y0=30,
                                x1=110,
                                y1=40,
                            ),
                        ],
                    )
                ],
            ),
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert result.policy_numbers is not None
    assert [
        candidate.extracted_value for candidate in result.policy_numbers
    ] == ["STH2402257", "STH2402257"]
    assert [
        candidate.source_filename for candidate in result.policy_numbers
    ] == ["first-policy.jpg", "second-policy.jpg"]
    assert [
        candidate.page_number for candidate in result.policy_numbers
    ] == [1, 3]
    assert [
        candidate.confidence for candidate in result.policy_numbers
    ] == [0.91, 0.88]
    assert EvidenceField.POLICY_NUMBER not in result.conflicting_fields


def test_same_normalized_policy_number_across_documents_is_not_conflict() -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="first.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Policy Number: POL-DOC-123",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="second.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Policy Number:   pol-doc-123   ",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert result.policy_numbers is not None
    assert [
        candidate.extracted_value for candidate in result.policy_numbers
    ] == ["POL-DOC-123", "pol-doc-123"]
    assert [
        candidate.normalized_value for candidate in result.policy_numbers
    ] == ["pol-doc-123", "pol-doc-123"]
    assert [
        candidate.source_filename for candidate in result.policy_numbers
    ] == ["first.pdf", "second.pdf"]
    assert EvidenceField.POLICY_NUMBER not in result.conflicting_fields


def test_product_mention_without_policy_or_plan_context_is_ignored() -> None:
    result = EvidenceExtractor().extract(
        _claim("The patient previously used Starr Smart Health services.")
    )

    assert result.policy_products is None


def test_product_and_plan_label_can_be_on_separate_lines_of_member_page() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "Policy\nPlan\n\nMember details\nFamily Floater",
            method=ExtractionMethod.OCR,
            filename="member-id.jpg",
        )
    )

    assert result.policy_products is not None
    assert result.policy_products[0].extracted_value == (
        "Starr Family Floater"
    )
    assert result.policy_products[0].source_filename == "member-id.jpg"


def test_normalizes_multiple_date_formats() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Admission Date: 2026-11-21",
                    "Discharge Date: 27 Nov 2026",
                    "Patient Name: Riya Sharma",
                ]
            )
        )
    )

    assert result.admission_dates[0].extracted_value == "2026-11-21"
    assert result.discharge_dates[0].extracted_value == "2026-11-27"
    assert result.admission_dates[0].original_text == "2026-11-21"


def test_normalizes_indian_currency_and_preserves_original() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Total Billed: Rs. 1,23,456.78",
                    "Room charges: ₹ 45,000",
                    "Consultation INR 12,500",
                ]
            )
        )
    )

    assert result.total_billed[0].extracted_value == "123456.78"
    assert result.total_billed[0].original_text == "Rs. 1,23,456.78"
    assert result.bill_line_items[0].amount == Decimal("45000")
    assert result.bill_line_items[1].amount == Decimal("12500")
    assert result.bill_line_items[0].field_name is EvidenceField.BILL_LINE_ITEMS


def test_extracts_labeled_policy_number_for_registration_preview() -> None:
    candidates = extract_policy_numbers(
        "Policy Number: POL-2027-001\nPolicy ID: ABC123"
    )

    assert candidates == [
        ("POL-2027-001", "POL-2027-001", "Policy Number: POL-2027-001"),
        ("ABC123", "ABC123", "Policy ID: ABC123"),
    ]


@pytest.mark.parametrize(
    ("text", "expected", "supporting_text"),
    [
        (
            "Policy Number: POL-2027-001",
            "POL-2027-001",
            "Policy Number: POL-2027-001",
        ),
        ("Policy No. POL-2027-002", "POL-2027-002", "Policy No. POL-2027-002"),
        ("Policy # POL-2027-003", "POL-2027-003", "Policy # POL-2027-003"),
        (
            "Insurance Policy Number = POL-2027-004",
            "POL-2027-004",
            "Insurance Policy Number = POL-2027-004",
        ),
        (
            "P0licy Nurnber - POL-2027-005",
            "POL-2027-005",
            "P0licy Nurnber - POL-2027-005",
        ),
        (
            "Policy\nNumber:\nPOL-2027-006",
            "POL-2027-006",
            "Policy Number: POL-2027-006",
        ),
        (
            "Policy Number\nPOL-2027-007",
            "POL-2027-007",
            "Policy Number POL-2027-007",
        ),
        (
            "Policy Number | Plan | Member ID\n"
            "POL-2027-008 | Senior Care | MEM-008",
            "POL-2027-008",
            "Policy Number POL-2027-008",
        ),
    ],
)
def test_extracts_policy_number_from_supported_labels_and_layouts(
    text: str,
    expected: str,
    supporting_text: str,
) -> None:
    candidates = extract_policy_numbers(text)

    assert candidates == [(expected, expected, supporting_text)]


def test_policy_extractor_excludes_plan_product_policy_type_and_member_id() -> None:
    candidates = extract_policy_numbers(
        "Plan: POL-PLAN-001\n"
        "Product: POL-PRODUCT-001\n"
        "Policy Type: POL-TYPE-001\n"
        "Member ID: POL-MEMBER-001\n"
        "Policy ID: Family Floater\n"
        "Policy Number: Individual"
    )

    assert candidates == []


def test_policy_extractor_does_not_read_non_policy_table_column() -> None:
    candidates = extract_policy_numbers(
        "Plan | Policy Type | Member ID\n"
        "Family Floater | Individual | MEM-123"
    )

    assert candidates == []


def test_policy_evidence_retains_source_text_page_and_confidence() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "Policy Number\nPOL-2027-009",
            confidence=0.87,
            filename="member-card.jpg",
            page_number=3,
        )
    )

    assert result.policy_numbers is not None
    candidate = result.policy_numbers[0]
    assert candidate.extracted_value == "POL-2027-009"
    assert candidate.original_text == "POL-2027-009"
    assert candidate.supporting_text == "Policy Number POL-2027-009"
    assert candidate.source_filename == "member-card.jpg"
    assert candidate.page_number == 3
    assert candidate.confidence == 0.87


def test_missing_fields_remain_null() -> None:
    result = EvidenceExtractor().extract(_claim("Unrelated document text"))

    assert result.patient_names is None
    assert result.hospital_names is None
    assert result.admission_dates is None
    assert result.discharge_dates is None
    assert result.diagnoses is None
    assert result.doctor_names is None
    assert result.bill_line_items is None
    assert result.total_billed is None
    assert result.invoice_numbers is None


def test_preserves_multiple_candidates_and_flags_conflicts() -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="first.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Patient Name: Riya Sharma\n"
                        "Admission Date: 21/11/2026",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="second.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=2,
                        text="Patient Name: Riya Patel\n"
                        "Admission Date: 22/11/2026",
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.88,
                    )
                ],
            ),
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert [item.extracted_value for item in result.patient_names] == [
        "Riya Sharma",
        "Riya Patel",
    ]
    assert [item.extracted_value for item in result.admission_dates] == [
        "2026-11-21",
        "2026-11-22",
    ]
    assert EvidenceField.PATIENT_NAME in result.conflicting_fields
    assert EvidenceField.ADMISSION_DATE in result.conflicting_fields
    assert result.patient_names[1].source_filename == "second.jpg"
    assert result.patient_names[1].page_number == 2
    assert result.patient_names[1].confidence == 0.88


def test_bill_total_mismatch_is_flagged() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Room charges: 45,000",
                    "Consultation: 12,500",
                    "Total Billed: ₹ 60,000",
                ]
            )
        )
    )

    assert result.bill_line_items is not None
    assert result.financial_validations[0].line_item_sum == Decimal("57500")
    assert result.financial_validations[0].total_billed == Decimal("60000")
    assert result.financial_validations[0].difference == Decimal("-2500")
    assert result.financial_validations[0].has_discrepancy is True


def test_matching_bill_total_is_not_discrepant() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Room charges: 45,000",
                    "Consultation: 12,500",
                    "Total Billed: ₹ 57,500",
                ]
            )
        )
    )

    assert result.financial_validations[0].has_discrepancy is False
    assert result.financial_validations[0].difference == Decimal("0")


def test_ocr_confidence_is_propagated_to_each_candidate() -> None:
    result = EvidenceExtractor().extract(
        _claim("Patient Name: Riya Sharma", confidence=0.73)
    )

    assert result.patient_names[0].confidence == 0.73


def test_total_without_line_items_is_not_a_mismatch() -> None:
    result = EvidenceExtractor().extract(
        _claim("Total Billed: ₹ 60,000")
    )

    assert result.financial_validations == []



def test_patient_name_stops_before_following_labeled_field_and_keeps_provenance() -> None:
    result = EvidenceExtractor().extract(
        _claim("Patient: Venkat Pillai Collected: 2026-11-21")
    )

    candidate = result.patient_names[0]
    assert candidate.extracted_value == "Venkat Pillai"
    assert candidate.original_text == "Venkat Pillai"
    assert candidate.supporting_text == (
        "Patient: Venkat Pillai"
    )
    assert candidate.source_filename == "document.pdf"
    assert candidate.page_number == 1

def test_same_normalized_patient_name_across_documents_is_not_conflict() -> None:
    claim = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="first.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Patient Name:  Venkat   Pillai.",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            ),
            DocumentProcessingResult(
                filename="second.jpg",
                pages=[
                    PageProcessingResult(
                        page_number=2,
                        text="Patient: Venkat, Pillai!",
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.88,
                    )
                ],
            ),
        ],
    )

    result = EvidenceExtractor().extract(claim)

    assert [candidate.extracted_value for candidate in result.patient_names] == [
        "Venkat Pillai",
        "Venkat Pillai",
    ]
    assert [candidate.source_filename for candidate in result.patient_names] == [
        "first.pdf",
        "second.jpg",
    ]
    assert [candidate.page_number for candidate in result.patient_names] == [1, 2]
    assert result.patient_names[1].confidence == 0.88
    assert EvidenceField.PATIENT_NAME not in result.conflicting_fields

def test_patient_name_extraction_skips_empty_names_and_ignores_other_labels() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "Hospital Name: Example Clinic\n"
            "Patient Name: :; ...\n"
            "Collected: 2026-11-21"
        )
    )

    assert result.patient_names is None


def test_extracts_hospital_name_from_document_header_context() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Apollo Lite Clinic",
                    "DISCHARGE SUMMARY",
                    "Patient: Riya Sharma",
                ]
            )
        )
    )

    assert result.hospital_names[0].extracted_value == "Apollo Lite Clinic"
    assert result.hospital_names[0].source_filename == "document.pdf"

def test_hospital_header_requires_document_context() -> None:
    result = EvidenceExtractor().extract(
        _claim("Apollo Lite Clinic\nWelcome to our portal")
    )

    assert result.hospital_names is None

def test_extracts_unlabeled_admission_date_from_bill_context() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "FINAL BILL / INVOICE",
                    "Bill No: 123",
                    "Bill Date: 2026-11-27",
                    "Patient: Riya Sharma",
                    "2026-11-21",
                    "Discharged: 2026-11-27",
                ]
            )
        )
    )

    assert [item.extracted_value for item in result.admission_dates] == [
        "2026-11-21"
    ]
    assert result.admission_dates[0].original_text == "2026-11-21"

def test_lab_collection_and_prescription_dates_are_not_admission_dates() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Precision Diagnostics Lab",
                    "Patient: Riya Sharma Collected: 2026-11-21",
                    "Rx Tab Paracetamol",
                    "Date: 2026-11-27",
                ]
            )
        )
    )

    assert result.admission_dates is None

def test_admission_date_missing_when_context_is_insufficient() -> None:
    result = EvidenceExtractor().extract(_claim("2026-11-21"))

    assert result.admission_dates is None

def test_extracts_treating_doctor_only() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Treating doctor: Dr. P. Sinha",
                    "Authorised signatory: Dr. Q. Rao",
                    "Dr. A. Me MS",
                ]
            )
        )
    )

    assert [item.extracted_value for item in result.doctor_names] == [
        "Dr. P. Sinha"
    ]

def test_recognizes_explicit_bill_total_line() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Room rent 108,000.00",
                    "TOTAL 139,300.00",
                ]
            )
        )
    )

    assert result.total_billed[0].extracted_value == "139300.00"
    assert result.total_billed[0].original_text == "139,300.00"

def test_no_total_when_only_arbitrary_amounts_present() -> None:
    result = EvidenceExtractor().extract(
        _claim("Room rent 108,000.00\nNursing 4,800.00")
    )

    assert result.total_billed is None

def test_bill_line_items_exclude_unrelated_numbers_and_total() -> None:
    result = EvidenceExtractor().extract(
        _claim(
            "\n".join(
                [
                    "Sum insured: Rs 1,000,000",
                    "DOB: 1976-04-23",
                    "Policy No: 1234567890",
                    "Room: Single room @ Rs 18,000/day x 6",
                    "Room rent 108,000.00",
                    "Nursing charges 4,800.00",
                    "TOTAL 139,300.00",
                ]
            )
        )
    )

    assert [item.amount for item in result.bill_line_items] == [
        Decimal("108000.00"),
        Decimal("4800.00"),
    ]
    validation = result.financial_validations[0]
    assert validation.line_item_sum == Decimal("112800.00")
    assert validation.total_billed == Decimal("139300.00")

def test_invoice_number_cleans_leading_ocr_punctuation() -> None:
    result = EvidenceExtractor().extract(_claim("Bill No: ‘APO/2026/31199"))

    assert result.invoice_numbers[0].extracted_value == "APO/2026/31199"
    assert result.invoice_numbers[0].supporting_text == (
        "Bill No: ‘APO/2026/31199"
    )
