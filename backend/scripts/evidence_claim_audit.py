import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings
from app.dataset.models import ClaimManifest
from app.dataset.service import DatasetService
from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessor,
    create_ocr_adapter,
)
from app.evidence import EvidenceExtractor, EvidenceField
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
)


PROJECT_ROOT = BACKEND_ROOT.parent
DATA_ROOT = PROJECT_ROOT / "data"
SUPPORTED_FIELDS = tuple(
    field
    for field in EvidenceField
    if field is not EvidenceField.POLICY_PRODUCT
)
MAX_DISPLAY_VALUE_LENGTH = 80
# Extractors capture to the end of the OCR line, so a value may be followed by
# another labelled field ("Name Collected: ..."), a table cell or an ID/phone.
_TRAILING_LABEL = re.compile(r"(?:^|\s+)[^\W\d_][^\W\d_./]*\s*:|\s*\|")
_LONG_NUMBER = re.compile(r"\+?\d(?:[ \-]?\d){5,}")
_ANY_DIGIT = re.compile(r"\d")
_PERSON_FIELDS = {EvidenceField.PATIENT_NAME, EvidenceField.DOCTOR_NAME}
_FREE_TEXT_FIELDS = {EvidenceField.HOSPITAL_NAME, EvidenceField.DIAGNOSIS}


@dataclass(frozen=True)
class ClaimAuditReport:
    claim_id: str
    documents: int
    pages_processed: int
    fields_with_candidates: int
    missing_fields: int
    conflicting_fields: int
    bill_line_items: int
    total_billed_found: bool
    financial_discrepancies: int
    extraction_errors: int
    field_coverage: dict[EvidenceField, bool]


@dataclass(frozen=True)
class AggregateAuditReport:
    claims_processed: int
    field_coverage: dict[EvidenceField, int]
    claims_with_patient_name: int
    claims_with_admission_date: int
    claims_with_discharge_date: int
    claims_with_diagnosis: int
    claims_with_total_billed: int
    claims_with_conflicts: int
    claims_with_financial_discrepancies: int
    processing_failures: int


def summarize_claim(
    processing_result: ClaimProcessingResult,
    evidence_result: EvidenceExtractionResult,
) -> ClaimAuditReport:
    field_candidates = _field_candidates(evidence_result)
    fields_with_candidates = sum(
        bool(candidates) for candidates in field_candidates.values()
    )
    return ClaimAuditReport(
        claim_id=processing_result.claim_id,
        documents=len(processing_result.documents),
        pages_processed=sum(
            len(document.pages) for document in processing_result.documents
        ),
        fields_with_candidates=fields_with_candidates,
        missing_fields=len(SUPPORTED_FIELDS) - fields_with_candidates,
        conflicting_fields=len(evidence_result.conflicting_fields),
        bill_line_items=len(evidence_result.bill_line_items or []),
        total_billed_found=bool(evidence_result.total_billed),
        financial_discrepancies=sum(
            validation.has_discrepancy
            for validation in evidence_result.financial_validations
        ),
        extraction_errors=sum(
            document.error is not None
            for document in processing_result.documents
        )
        + sum(
            page.error is not None
            for document in processing_result.documents
            for page in document.pages
        ),
        field_coverage={
            field: bool(candidates)
            for field, candidates in field_candidates.items()
        },
    )


def aggregate_reports(
    reports: list[ClaimAuditReport],
    processing_failures: int,
) -> AggregateAuditReport:
    field_coverage = {
        field: sum(
            report.field_coverage[field]
            for report in reports
        )
        for field in SUPPORTED_FIELDS
    }
    return AggregateAuditReport(
        claims_processed=len(reports),
        field_coverage=field_coverage,
        claims_with_patient_name=field_coverage[
            EvidenceField.PATIENT_NAME
        ],
        claims_with_admission_date=field_coverage[
            EvidenceField.ADMISSION_DATE
        ],
        claims_with_discharge_date=field_coverage[
            EvidenceField.DISCHARGE_DATE
        ],
        claims_with_diagnosis=field_coverage[EvidenceField.DIAGNOSIS],
        claims_with_total_billed=field_coverage[EvidenceField.TOTAL_BILLED],
        claims_with_conflicts=sum(
            report.conflicting_fields > 0 for report in reports
        ),
        claims_with_financial_discrepancies=sum(
            report.financial_discrepancies > 0 for report in reports
        ),
        processing_failures=processing_failures,
    )


def audit_claims(
    claims: list[ClaimManifest],
    processor: DocumentProcessor,
    extractor: EvidenceExtractor,
) -> tuple[list[ClaimAuditReport], int]:
    reports: list[ClaimAuditReport] = []
    processing_failures = 0
    for claim in claims:
        try:
            processing_result = processor.process_claim(claim)
            evidence_result = extractor.extract(processing_result)
            reports.append(summarize_claim(processing_result, evidence_result))
        except Exception:
            processing_failures += 1
    return reports, processing_failures


def process_claim_evidence(
    claim: ClaimManifest,
    processor: DocumentProcessor,
    extractor: EvidenceExtractor,
) -> tuple[ClaimAuditReport, EvidenceExtractionResult]:
    processing_result = processor.process_claim(claim)
    evidence_result = extractor.extract(processing_result)
    return (
        summarize_claim(processing_result, evidence_result),
        evidence_result,
    )


def _field_candidates(
    evidence: EvidenceExtractionResult,
) -> dict[EvidenceField, list[Any]]:
    return {
        EvidenceField.PATIENT_NAME: evidence.patient_names or [],
        EvidenceField.PATIENT_AGE: evidence.patient_ages or [],
        EvidenceField.HOSPITAL_NAME: evidence.hospital_names or [],
        EvidenceField.ADMISSION_DATE: evidence.admission_dates or [],
        EvidenceField.DISCHARGE_DATE: evidence.discharge_dates or [],
        EvidenceField.DIAGNOSIS: evidence.diagnoses or [],
        EvidenceField.DOCTOR_NAME: evidence.doctor_names or [],
        EvidenceField.BILL_LINE_ITEMS: evidence.bill_line_items or [],
        EvidenceField.TOTAL_BILLED: evidence.total_billed or [],
        EvidenceField.BILL_SUBTOTAL: evidence.bill_subtotals or [],
        EvidenceField.BILL_DISCOUNT: evidence.bill_discounts or [],
        EvidenceField.BILL_TAX: evidence.bill_taxes or [],
        EvidenceField.BILL_ADVANCE: evidence.bill_advances or [],
        EvidenceField.INVOICE_NUMBER: evidence.invoice_numbers or [],
        EvidenceField.POLICY_NUMBER: evidence.policy_numbers or [],
    }


def _print_claim_report(report: ClaimAuditReport) -> None:
    print(
        f"claim={report.claim_id}",
        f"documents={report.documents}",
        f"pages_processed={report.pages_processed}",
        f"fields_with_candidates={report.fields_with_candidates}",
        f"missing_fields={report.missing_fields}",
        f"conflicting_fields={report.conflicting_fields}",
        f"bill_line_items={report.bill_line_items}",
        f"total_billed_found={'yes' if report.total_billed_found else 'no'}",
        f"financial_discrepancies={report.financial_discrepancies}",
        f"extraction_errors={report.extraction_errors}",
    )


def _print_aggregate_report(report: AggregateAuditReport) -> None:
    print(
        f"claims_processed={report.claims_processed}",
        f"claims_with_patient_name={report.claims_with_patient_name}",
        f"claims_with_admission_date={report.claims_with_admission_date}",
        f"claims_with_discharge_date={report.claims_with_discharge_date}",
        f"claims_with_diagnosis={report.claims_with_diagnosis}",
        f"claims_with_total_billed={report.claims_with_total_billed}",
        f"claims_with_conflicts={report.claims_with_conflicts}",
        f"claims_with_financial_discrepancies="
        f"{report.claims_with_financial_discrepancies}",
        f"processing_failures={report.processing_failures}",
    )
    for field in SUPPORTED_FIELDS:
        print(f"field_coverage.{field.value}={report.field_coverage[field]}")


def _safe_display_value(field: EvidenceField, value: str) -> tuple[str, bool]:
    """Return a bounded display value and whether any text was withheld."""
    cleaned = " ".join(value.split())
    patterns = [_TRAILING_LABEL]
    if field in _PERSON_FIELDS:
        patterns.append(_ANY_DIGIT)
    elif field in _FREE_TEXT_FIELDS:
        patterns.append(_LONG_NUMBER)
    end = min(
        [len(cleaned), MAX_DISPLAY_VALUE_LENGTH]
        + [match.start() for p in patterns if (match := p.search(cleaned))]
    )
    return cleaned[:end].rstrip() or "[withheld]", end < len(cleaned)


def _print_candidates(evidence: EvidenceExtractionResult) -> None:
    field_candidates = _field_candidates(evidence)
    conflict_fields = set(evidence.conflicting_fields)
    for field in SUPPORTED_FIELDS:
        for candidate in field_candidates[field]:
            if isinstance(candidate, BillLineItemEvidence):
                value, truncated = str(candidate.amount), False
            elif isinstance(candidate, EvidenceCandidate):
                value, truncated = _safe_display_value(
                    field, candidate.extracted_value
                )
            else:
                continue
            print(
                f"candidate field={field.value}",
                f"value={value}",
                f"source={candidate.source_filename}",
                f"page={candidate.page_number}",
                f"method={candidate.extraction_method.value}",
                f"confidence="
                f"{candidate.confidence if candidate.confidence is not None else 'n/a'}",
                f"conflict={'yes' if field in conflict_fields else 'no'}",
                *(["value_truncated=yes"] if truncated else []),
            )


def _print_ocr_text(processing_result: ClaimProcessingResult) -> None:
    for document in processing_result.documents:
        for page in document.pages:
            if page.text is None:
                continue
            print(
                f"ocr_text source={document.filename} page={page.page_number} "
                f"method={page.extraction_method.value}"
            )
            print(page.text, end="" if page.text.endswith("\n") else "\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit structured evidence extraction for ClaimGraph."
    )
    parser.add_argument("claim_id", nargs="?")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Audit every claim in the dataset.",
    )
    parser.add_argument(
        "--show-candidates",
        action="store_true",
        help="Show safe candidate metadata for one claim.",
    )
    parser.add_argument(
        "--show-ocr-text",
        action="store_true",
        help="Show processed page text for one claim.",
    )
    args = parser.parse_args()
    if args.show_ocr_text and args.all:
        parser.error("--show-ocr-text cannot be used with --all.")
    if bool(args.claim_id) == args.all:
        parser.error("Provide a claim ID or --all, but not both.")
    if args.show_candidates and not args.claim_id:
        parser.error("--show-candidates requires a single claim ID.")
    if args.show_ocr_text and not args.claim_id:
        parser.error("--show-ocr-text requires a single claim ID.")

    dataset = DatasetService(DATA_ROOT)
    claims = dataset.load_claims().claims
    if args.claim_id:
        claims = [
            claim for claim in claims if claim.claim_id == args.claim_id
        ]
        if not claims:
            parser.error(f"Claim not found: {args.claim_id}")

    settings = Settings(ocr_engine="tesseract")
    processor = DocumentProcessor(create_ocr_adapter(settings))
    extractor = EvidenceExtractor()
    if args.show_candidates or args.show_ocr_text:
        try:
            processing_result = processor.process_claim(claims[0])
            evidence = extractor.extract(processing_result)
            report = summarize_claim(processing_result, evidence)
        except Exception as exc:
            print(
                f"claim={args.claim_id}",
                "processing_failure=yes",
                f"error={type(exc).__name__}",
            )
            return
        _print_claim_report(report)
        if args.show_candidates:
            _print_candidates(evidence)
        if args.show_ocr_text:
            _print_ocr_text(processing_result)
        aggregate = aggregate_reports([report], processing_failures=0)
        _print_aggregate_report(aggregate)
        return

    reports, failures = audit_claims(claims, processor, extractor)

    for report in reports:
        _print_claim_report(report)
    aggregate = aggregate_reports(reports, failures)
    _print_aggregate_report(aggregate)


if __name__ == "__main__":
    main()
