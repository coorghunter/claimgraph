import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings
from app.dataset.models import ClaimManifest
from app.dataset.service import DatasetService
from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    DocumentProcessor,
    create_ocr_adapter,
)


PROJECT_ROOT = BACKEND_ROOT.parent
DATA_ROOT = PROJECT_ROOT / "data"


@dataclass(frozen=True)
class DocumentAuditSummary:
    filename: str
    pages_processed: int
    pages_with_text: int
    pages_with_ocr_errors: int
    character_count: int
    average_confidence: float | None
    document_error: bool


@dataclass(frozen=True)
class ClaimAuditSummary:
    claim_id: str
    documents: int
    pages_processed: int
    pages_with_text: int
    pages_with_ocr_errors: int
    document_errors: int
    character_count: int
    average_confidence: float | None


def summarize_claim(result: ClaimProcessingResult) -> ClaimAuditSummary:
    document_summaries = [
        summarize_document(document)
        for document in result.documents
    ]
    confidences = [
        page.confidence
        for document in result.documents
        for page in document.pages
        if page.confidence is not None
    ]
    return ClaimAuditSummary(
        claim_id=result.claim_id,
        documents=len(document_summaries),
        pages_processed=sum(
            document.pages_processed for document in document_summaries
        ),
        pages_with_text=sum(
            document.pages_with_text for document in document_summaries
        ),
        pages_with_ocr_errors=sum(
            document.pages_with_ocr_errors
            for document in document_summaries
        ),
        document_errors=sum(
            document.document_error for document in document_summaries
        ),
        character_count=sum(
            document.character_count for document in document_summaries
        ),
        average_confidence=_average(confidences),
    )


def summarize_document(
    document: DocumentProcessingResult,
) -> DocumentAuditSummary:
    pages = document.pages
    text_pages = [
        page
        for page in pages
        if page.text is not None and bool(page.text.strip())
    ]
    confidences = [
        page.confidence
        for page in pages
        if page.confidence is not None
    ]
    return DocumentAuditSummary(
        filename=document.filename,
        pages_processed=len(pages),
        pages_with_text=len(text_pages),
        pages_with_ocr_errors=sum(
            page.error is not None for page in pages
        ),
        character_count=sum(len(page.text or "") for page in pages),
        average_confidence=_average(confidences),
        document_error=document.error is not None,
    )


def audit_claim(
    claim: ClaimManifest,
    processor: DocumentProcessor,
) -> ClaimAuditSummary:
    return summarize_claim(processor.process_claim(claim))


def _average(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _format_confidence(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _print_summary(summary: ClaimAuditSummary) -> None:
    print(
        f"claim={summary.claim_id}",
        f"documents={summary.documents}",
        f"pages_processed={summary.pages_processed}",
        f"pages_with_text={summary.pages_with_text}",
        f"pages_with_ocr_errors={summary.pages_with_ocr_errors}",
        f"document_errors={summary.document_errors}",
        f"character_count={summary.character_count}",
        f"average_confidence={_format_confidence(summary.average_confidence)}",
    )


def _print_document_summaries(result: ClaimProcessingResult) -> None:
    for document in result.documents:
        summary = summarize_document(document)
        print(
            f"document={summary.filename}",
            f"pages_processed={summary.pages_processed}",
            f"pages_with_text={summary.pages_with_text}",
            f"pages_with_ocr_errors={summary.pages_with_ocr_errors}",
            f"character_count={summary.character_count}",
            f"average_confidence="
            f"{_format_confidence(summary.average_confidence)}",
            f"document_error={'yes' if summary.document_error else 'no'}",
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit OCR extraction for one ClaimGraph claim."
    )
    parser.add_argument("claim_id")
    args = parser.parse_args()

    dataset = DatasetService(DATA_ROOT)
    claims = dataset.load_claims()
    claim = next(
        (claim for claim in claims.claims if claim.claim_id == args.claim_id),
        None,
    )
    if claim is None:
        parser.error(f"Claim not found: {args.claim_id}")

    settings = Settings(ocr_engine="tesseract")
    processor = DocumentProcessor(create_ocr_adapter(settings))
    result = processor.process_claim(claim)

    _print_document_summaries(result)
    _print_summary(summarize_claim(result))


if __name__ == "__main__":
    main()
