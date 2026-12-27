import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    OCRTextLine,
    PageDocumentType,
    PageProcessingResult,
)
from app.evidence import EvidenceExtractor, EvidenceField


_DATASET = (
    Path(__file__).parent
    / "fixtures"
    / "hospital_bill_extraction.json"
)


def _read_dataset() -> dict[str, object]:
    return json.loads(_DATASET.read_text(encoding="utf-8"))


def _make_claim(case: dict[str, object]) -> ClaimProcessingResult:
    pages = []
    for page_number, page in enumerate(case["pages"], start=1):
        document_type = PageDocumentType(
            page.get("document_type", PageDocumentType.BILL.value)
        )
        layout = [
            OCRTextLine.model_validate(line)
            for line in page.get("layout", [])
        ]
        pages.append(
            PageProcessingResult(
                page_number=page_number,
                text=page["text"],
                extraction_method=ExtractionMethod.OCR,
                confidence=0.96,
                source_filename=f"{case['id']}.pdf",
                document_type=document_type,
                classification_confidence=0.95,
                layout=layout,
            )
        )
    return ClaimProcessingResult(
        claim_id=case["id"],
        documents=[
            DocumentProcessingResult(
                filename=f"{case['id']}.pdf",
                pages=pages,
            )
        ],
    )


def _counter(values: list[str]) -> Counter[str]:
    return Counter(values)


def _precision_recall(
    expected: Counter[str],
    predicted: Counter[str],
) -> tuple[float, float]:
    true_positives = sum((expected & predicted).values())
    false_positives = sum((predicted - expected).values())
    false_negatives = sum((expected - predicted).values())
    precision = true_positives / (true_positives + false_positives)
    recall = true_positives / (true_positives + false_negatives)
    return precision, recall


def test_hospital_bill_regression_dataset_precision_and_recall() -> None:
    dataset = _read_dataset()
    expected_line_items: Counter[str] = Counter()
    predicted_line_items: Counter[str] = Counter()
    expected_descriptions: Counter[str] = Counter()
    predicted_descriptions: Counter[str] = Counter()
    expected_totals: Counter[str] = Counter()
    predicted_totals: Counter[str] = Counter()

    for case in dataset["cases"]:
        evidence = EvidenceExtractor().extract(_make_claim(case))
        line_items = evidence.bill_line_items or []
        totals = evidence.total_billed or []
        expected_line_items.update(case["line_item_amounts"])
        predicted_line_items.update(str(item.amount) for item in line_items)
        expected_descriptions.update(
            description.casefold()
            for description in case["line_item_descriptions"]
        )
        predicted_descriptions.update(
            " ".join(item.description.casefold().split())
            for item in line_items
        )
        expected_totals.update(case["total_candidates"])
        predicted_totals.update(
            candidate.extracted_value for candidate in totals
        )

        assert evidence.bill_review_required is case["review_required"], (
            case["id"],
            evidence.bill_review_reasons,
        )
        unique_totals = {
            candidate.extracted_value for candidate in totals
        }
        selected_total = (
            next(iter(unique_totals))
            if len(unique_totals) == 1 and not evidence.bill_review_required
            else None
        )
        assert selected_total == case["selected_total"], case["id"]
        if case["id"] == "id-document-with-money-like-values":
            assert evidence.total_billed is None
            assert EvidenceField.TOTAL_BILLED not in evidence.conflicting_fields

    line_precision, line_recall = _precision_recall(
        expected_line_items,
        predicted_line_items,
    )
    total_precision, total_recall = _precision_recall(
        expected_totals,
        predicted_totals,
    )
    description_precision, description_recall = _precision_recall(
        expected_descriptions,
        predicted_descriptions,
    )

    assert line_precision >= 0.95
    assert line_recall >= 0.95
    assert description_precision >= 0.95
    assert description_recall >= 0.95
    assert total_precision >= 0.95
    assert total_recall >= 0.95


def test_bill_total_candidates_retain_page_and_candidate_confidence() -> None:
    case = next(
        case
        for case in _read_dataset()["cases"]
        if case["id"] == "spatial-columns"
    )

    evidence = EvidenceExtractor().extract(_make_claim(case))

    assert evidence.total_billed is not None
    total = evidence.total_billed[0]
    assert total.source_filename == "spatial-columns.pdf"
    assert total.page_number == 1
    assert total.candidate_confidence == 0.95
    assert evidence.bill_line_items is not None
    assert evidence.bill_line_items[0].candidate_confidence == 0.87


def test_reconciles_bill_adjustments_arithmetically() -> None:
    case = next(
        case
        for case in _read_dataset()["cases"]
        if case["id"] == "itemized-adjustments"
    )

    evidence = EvidenceExtractor().extract(_make_claim(case))

    assert evidence.financial_validations
    assert all(
        validation.has_discrepancy is False
        for validation in evidence.financial_validations
    )
    assert any(
        validation.reconciliation_basis == "components_vs_final_total"
        and validation.calculated_total == Decimal("10800")
        for validation in evidence.financial_validations
    )
