import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.document_processing import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    PageProcessingResult,
)
from app.evidence import EvidenceExtractor, EvidenceField
from scripts import evidence_claim_audit
from scripts.evidence_claim_audit import (
    _safe_display_value,
    aggregate_reports,
    audit_claims,
    _print_candidates,
    summarize_claim,
)


PROJECT_ROOT = Path(__file__).parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"


def _processing_result(claim_id: str = "CLM001") -> ClaimProcessingResult:
    return ClaimProcessingResult(
        claim_id=claim_id,
        documents=[
            DocumentProcessingResult(
                filename="document.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Patient Name: Riya Sharma\n"
                        "Admission Date: 21/11/2026\n"
                        "Discharge Date: 27/11/2026\n"
                        "Diagnosis: Dengue fever\n"
                        "Total Billed: ₹ 10,000",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            )
        ],
    )


def test_summarize_claim_reports_metadata_only() -> None:
    processing = _processing_result()
    evidence = EvidenceExtractor().extract(processing)

    report = summarize_claim(processing, evidence)

    assert report.claim_id == "CLM001"
    assert report.documents == 1
    assert report.pages_processed == 1
    assert report.fields_with_candidates == 5
    assert report.missing_fields == 4
    assert report.conflicting_fields == 0
    assert report.bill_line_items == 0
    assert report.total_billed_found is True
    assert report.financial_discrepancies == 0
    assert report.extraction_errors == 0


def test_aggregate_reports_field_coverage_and_counts() -> None:
    processing = _processing_result()
    evidence = EvidenceExtractor().extract(processing)
    report = summarize_claim(processing, evidence)

    aggregate = aggregate_reports([report], processing_failures=1)

    assert aggregate.claims_processed == 1
    assert aggregate.field_coverage[EvidenceField.PATIENT_NAME] == 1
    assert aggregate.field_coverage[EvidenceField.ADMISSION_DATE] == 1
    assert aggregate.field_coverage[EvidenceField.DISCHARGE_DATE] == 1
    assert aggregate.field_coverage[EvidenceField.DIAGNOSIS] == 1
    assert aggregate.field_coverage[EvidenceField.TOTAL_BILLED] == 1
    assert aggregate.claims_with_patient_name == 1
    assert aggregate.claims_with_admission_date == 1
    assert aggregate.claims_with_discharge_date == 1
    assert aggregate.claims_with_diagnosis == 1
    assert aggregate.claims_with_total_billed == 1
    assert aggregate.processing_failures == 1


def test_audit_claims_continues_after_individual_failure() -> None:
    class Processor:
        def process_claim(self, claim: object) -> ClaimProcessingResult:
            if claim.claim_id == "bad":
                raise RuntimeError("failed")
            return _processing_result(claim.claim_id)

    class Claim:
        claim_id: str

        def __init__(self, claim_id: str) -> None:
            self.claim_id = claim_id

    reports, failures = audit_claims(
        [Claim("bad"), Claim("good")],
        Processor(),
        EvidenceExtractor(),
    )

    assert [report.claim_id for report in reports] == ["good"]
    assert failures == 1


def test_audit_script_runs_from_backend_directory() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/evidence_claim_audit.py", "--help"],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--all" in result.stdout
    assert "--show-ocr-text" in result.stdout


def test_audit_script_runs_from_project_root() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "backend/scripts/evidence_claim_audit.py",
            "--help",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--all" in result.stdout
    assert "--show-ocr-text" in result.stdout


def test_show_candidates_prints_only_safe_candidate_metadata(
    capsys: object,
) -> None:
    processing = _processing_result()
    evidence = EvidenceExtractor().extract(processing)

    _print_candidates(evidence)

    output = capsys.readouterr().out
    assert "candidate field=patient_name" in output
    assert "value=Riya Sharma" in output
    assert "source=document.pdf" in output
    assert "page=1" in output
    assert "method=pdf_text" in output
    assert "confidence=n/a" in output
    assert "conflict=no" in output
    assert "supporting_text" not in output
    assert "original_text" not in output
    assert "Patient Name: Riya Sharma" not in output
    assert "Admission Date: 21/11/2026" not in output


def test_show_candidates_requires_one_claim() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "scripts/evidence_claim_audit.py",
            "--all",
            "--show-candidates",
        ],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "--show-candidates requires a single claim ID" in result.stderr


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (EvidenceField.PATIENT_NAME, "Riya Sharma", ("Riya Sharma", False)),
        (
            EvidenceField.PATIENT_NAME,
            "Riya Sharma Collected: 2026-11-21",
            ("Riya Sharma", True),
        ),
        (
            EvidenceField.PATIENT_NAME,
            "Riya Sharma 9876543210",
            ("Riya Sharma", True),
        ),
        (EvidenceField.PATIENT_NAME, "Phone: 98765", ("[withheld]", True)),
        (
            EvidenceField.DIAGNOSIS,
            "Dengue fever (A90)",
            ("Dengue fever (A90)", False),
        ),
        (
            EvidenceField.DIAGNOSIS,
            "Dengue fever 98765 43210",
            ("Dengue fever", True),
        ),
        (EvidenceField.DIAGNOSIS, "x" * 200, ("x" * 80, True)),
        (
            EvidenceField.INVOICE_NUMBER,
            "APO/2026/31199",
            ("APO/2026/31199", False),
        ),
        (EvidenceField.ADMISSION_DATE, "2026-11-21", ("2026-11-21", False)),
        (EvidenceField.TOTAL_BILLED, "12345678.00", ("12345678.00", False)),
    ],
)
def test_safe_display_value(
    field: EvidenceField, value: str, expected: tuple[str, bool]
) -> None:
    assert _safe_display_value(field, value) == expected


def _run_main(
    monkeypatch: pytest.MonkeyPatch, text: str, *args: str
) -> None:
    class Processor:
        def __init__(self, adapter: object) -> None:
            pass

        def process_claim(self, claim: object) -> ClaimProcessingResult:
            result = _processing_result(claim.claim_id)
            result.documents[0].pages[0].text = text
            return result

    class Dataset:
        def __init__(self, root: Path) -> None:
            pass

        def load_claims(self) -> SimpleNamespace:
            return SimpleNamespace(claims=[SimpleNamespace(claim_id="CLM001")])

    monkeypatch.setattr(evidence_claim_audit, "DatasetService", Dataset)
    monkeypatch.setattr(evidence_claim_audit, "DocumentProcessor", Processor)
    monkeypatch.setattr(
        evidence_claim_audit, "create_ocr_adapter", lambda settings: None
    )
    monkeypatch.setattr(sys, "argv", ["evidence_claim_audit.py", *args])
    evidence_claim_audit.main()


CLI_TEXT = (
    "Patient Name: Riya Sharma Phone: 9876543210\n"
    "Patient Name: Riya Patel\n"
    "Room charges: 45,000\n"
    "Home address 12 Hidden Street"
)


def test_cli_show_candidates_withholds_unrelated_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_main(monkeypatch, CLI_TEXT, "CLM001", "--show-candidates")

    output = capsys.readouterr().out
    lines = [
        line for line in output.splitlines() if line.startswith("candidate ")
    ]
    assert lines == [
        "candidate field=patient_name value=Riya Sharma source=document.pdf "
        "page=1 method=pdf_text confidence=n/a conflict=yes",
        "candidate field=patient_name value=Riya Patel source=document.pdf "
        "page=1 method=pdf_text confidence=n/a conflict=yes",
        "candidate field=bill_line_items value=45000 source=document.pdf "
        "page=1 method=pdf_text confidence=n/a conflict=no",
    ]
    for private in ("9876543210", "Phone", "Hidden Street", "Room charges"):
        assert private not in output


@pytest.mark.parametrize("target", ["CLM001", "--all"])
def test_cli_default_output_is_unchanged(
    target: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _run_main(monkeypatch, CLI_TEXT, target)

    assert capsys.readouterr().out.splitlines() == [
        "claim=CLM001 documents=1 pages_processed=1 fields_with_candidates=2 "
        "missing_fields=7 conflicting_fields=1 bill_line_items=1 "
        "total_billed_found=no financial_discrepancies=0 extraction_errors=0",
        "claims_processed=1 claims_with_patient_name=1 "
        "claims_with_admission_date=0 claims_with_discharge_date=0 "
        "claims_with_diagnosis=0 claims_with_total_billed=0 "
        "claims_with_conflicts=1 claims_with_financial_discrepancies=0 "
        "processing_failures=0",
        "field_coverage.patient_name=1",
        "field_coverage.hospital_name=0",
        "field_coverage.admission_date=0",
        "field_coverage.discharge_date=0",
        "field_coverage.diagnosis=0",
        "field_coverage.doctor_name=0",
        "field_coverage.bill_line_items=1",
        "field_coverage.total_billed=0",
        "field_coverage.invoice_number=0",
    ]


@pytest.mark.parametrize("args", [["--all", "--show-ocr-text"], ["--show-ocr-text", "--all"]])
def test_show_ocr_text_is_incompatible_with_all(args: list[str]) -> None:
    result = subprocess.run(
        [sys.executable, "scripts/evidence_claim_audit.py", *args],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "--show-ocr-text cannot be used with --all" in result.stderr


def test_cli_show_ocr_text_groups_pages_and_processes_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    process_calls: list[str] = []

    class Processor:
        def __init__(self, adapter: object) -> None:
            pass

        def process_claim(self, claim: object) -> ClaimProcessingResult:
            process_calls.append(claim.claim_id)
            return ClaimProcessingResult(
                claim_id=claim.claim_id,
                documents=[
                    DocumentProcessingResult(
                        filename="first.pdf",
                        pages=[
                            PageProcessingResult(
                                page_number=1,
                                text="first line\nsecond line\n",
                                extraction_method=ExtractionMethod.PDF_TEXT,
                            ),
                            PageProcessingResult(
                                page_number=2,
                                text="third line",
                                extraction_method=ExtractionMethod.OCR,
                            ),
                        ],
                    ),
                    DocumentProcessingResult(
                        filename="second.jpg",
                        pages=[
                            PageProcessingResult(
                                page_number=1,
                                text="fourth line\nfifth line",
                                extraction_method=ExtractionMethod.OCR,
                            )
                        ],
                    ),
                ],
            )

    class Dataset:
        def __init__(self, root: Path) -> None:
            pass

        def load_claims(self) -> SimpleNamespace:
            return SimpleNamespace(claims=[SimpleNamespace(claim_id="CLM001")])

    monkeypatch.setattr(evidence_claim_audit, "DatasetService", Dataset)
    monkeypatch.setattr(evidence_claim_audit, "DocumentProcessor", Processor)
    monkeypatch.setattr(
        evidence_claim_audit, "create_ocr_adapter", lambda settings: None
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["evidence_claim_audit.py", "CLM001", "--show-ocr-text"],
    )

    evidence_claim_audit.main()

    output = capsys.readouterr().out
    assert process_calls == ["CLM001"]
    assert (
        "ocr_text source=first.pdf page=1 method=pdf_text\n"
        "first line\nsecond line\n"
        "ocr_text source=first.pdf page=2 method=ocr\n"
        "third line\n"
        "ocr_text source=second.jpg page=1 method=ocr\n"
        "fourth line\nfifth line\n"
    ) in output
