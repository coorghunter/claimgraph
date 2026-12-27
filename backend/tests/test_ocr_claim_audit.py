import subprocess
import sys
from pathlib import Path

from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    PageProcessingResult,
)
from scripts.ocr_claim_audit import summarize_claim


PROJECT_ROOT = Path(__file__).parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"


def test_audit_aggregates_text_errors_and_confidence() -> None:
    result = ClaimProcessingResult(
        claim_id="CLM003",
        documents=[
            DocumentProcessingResult(
                filename="scan.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="embedded",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    ),
                    PageProcessingResult(
                        page_number=2,
                        text="ocr text",
                        extraction_method=ExtractionMethod.OCR,
                        confidence=0.8,
                    ),
                    PageProcessingResult(
                        page_number=3,
                        text=None,
                        extraction_method=ExtractionMethod.OCR,
                        error="OCRRuntimeError",
                    ),
                ],
            ),
            DocumentProcessingResult(
                filename="corrupt.pdf",
                pages=[],
                error="FileDataError",
            ),
        ],
    )

    summary = summarize_claim(result)

    assert summary.claim_id == "CLM003"
    assert summary.documents == 2
    assert summary.pages_processed == 3
    assert summary.pages_with_text == 2
    assert summary.pages_with_ocr_errors == 1
    assert summary.document_errors == 1
    assert summary.character_count == len("embedded") + len("ocr text")
    assert summary.average_confidence == 0.8


def test_audit_aggregates_document_and_page_errors_without_raising() -> None:
    result = ClaimProcessingResult(
        claim_id="CLM003",
        documents=[
            DocumentProcessingResult(
                filename="corrupt.pdf",
                pages=[],
                error="FileDataError",
            ),
            DocumentProcessingResult(
                filename="scan.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text=None,
                        extraction_method=ExtractionMethod.OCR,
                        error="OCRInitializationError",
                    )
                ],
            ),
        ],
    )

    summary = summarize_claim(result)

    assert summary.pages_processed == 1
    assert summary.pages_with_text == 0
    assert summary.pages_with_ocr_errors == 1
    assert summary.document_errors == 1
    assert summary.character_count == 0
    assert summary.average_confidence is None


def test_audit_script_runs_from_backend_directory() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/ocr_claim_audit.py", "--help"],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "claim_id" in result.stdout


def test_audit_script_runs_from_project_root() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "backend/scripts/ocr_claim_audit.py",
            "--help",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "claim_id" in result.stdout
