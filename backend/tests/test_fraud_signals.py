import hashlib
from pathlib import Path

from app.dataset.models import (
    ClaimManifest,
    DatasetManifest,
    DocumentManifest,
    DocumentReference,
)
from app.document_processing.models import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    PageProcessingResult,
)
from app.evidence.models import EvidenceExtractionResult, EvidenceField
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import (
    FraudSignalService,
    FraudSignalType,
    SignalClassification,
    SignalSeverity,
)


def _extract(documents: list[tuple[str, str]]) -> EvidenceExtractionResult:
    processing = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename=filename,
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text=text,
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            )
            for filename, text in documents
        ],
    )
    return EvidenceExtractor().extract(processing)


def _claim_manifest(
    files: list[tuple[str, str]],
) -> DatasetManifest:
    documents = [
        DocumentManifest(
            filename=filename,
            path=Path(filename),
            sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )
        for filename, content in files
    ]
    return DatasetManifest(
        claims=[
            ClaimManifest(
                claim_id="CLM001",
                policy_number="POL-001",
                documents=documents,
            )
        ],
        duplicate_documents={},
    )


def test_invoice_and_patient_conflicts_are_possible_anomalies() -> None:
    evidence = _extract(
        [
            (
                "bill_01.pdf",
                "Patient Name: Riya Sharma\nInvoice Number: INV-001",
            ),
            (
                "bill_02.pdf",
                "Patient Name: Riya Patel\nInvoice Number: INV-002",
            ),
        ]
    )

    report = FraudSignalService().analyze(evidence)

    by_type = {signal.signal_type: signal for signal in report.signals}
    invoice = by_type[FraudSignalType.INVOICE_INCONSISTENCY]
    patient = by_type[FraudSignalType.PATIENT_DETAIL_CONFLICT]
    assert invoice.classification is SignalClassification.POSSIBLE_ANOMALY
    assert patient.classification is SignalClassification.POSSIBLE_ANOMALY
    assert invoice.severity is SignalSeverity.MEDIUM
    assert {
        item.source_filename for item in invoice.supporting_evidence
    } == {"bill_01.pdf", "bill_02.pdf"}
    assert {
        item.source_filename for item in patient.supporting_evidence
    } == {"bill_01.pdf", "bill_02.pdf"}
    assert {
        item.field_name for item in patient.supporting_evidence
    } == {EvidenceField.PATIENT_NAME}


def test_patient_age_mismatch_across_documents_is_reported() -> None:
    evidence = _extract(
        [
            (
                "bill.pdf",
                "Patient Name: Synthetic Person\nPatient Age: 42 years",
            ),
            (
                "discharge.pdf",
                "Patient Name: Synthetic Person\nAge: 43",
            ),
        ]
    )

    report = FraudSignalService().analyze(evidence)

    patient_signal = next(
        signal
        for signal in report.signals
        if signal.signal_type is FraudSignalType.PATIENT_DETAIL_CONFLICT
    )
    assert patient_signal.classification is SignalClassification.POSSIBLE_ANOMALY
    assert {
        item.field_name for item in patient_signal.supporting_evidence
    } == {EvidenceField.PATIENT_AGE}
    assert {
        item.source_filename for item in patient_signal.supporting_evidence
    } == {"bill.pdf", "discharge.pdf"}
    assert all(
        item.page_number == 1
        and item.extraction_method is ExtractionMethod.PDF_TEXT
        for item in patient_signal.supporting_evidence
    )


def test_exact_duplicate_document_hash_is_confirmed_with_provenance() -> None:
    evidence = _extract(
        [
            ("copy_a.pdf", "Patient Name: Riya Sharma"),
            ("copy_b.pdf", "Patient Name: Riya Sharma"),
        ]
    )
    dataset = _claim_manifest(
        [("copy_a.pdf", "same document"), ("copy_b.pdf", "same document")]
    )

    report = FraudSignalService().analyze(evidence, dataset)

    duplicate = next(
        signal
        for signal in report.signals
        if signal.signal_type is FraudSignalType.DUPLICATE_DOCUMENT
    )
    assert duplicate.classification is (
        SignalClassification.CONFIRMED_INCONSISTENCY
    )
    assert duplicate.severity is SignalSeverity.LOW
    assert {
        item.source_filename for item in duplicate.supporting_evidence
    } == {"copy_a.pdf", "copy_b.pdf"}
    assert len(
        {item.document_sha256 for item in duplicate.supporting_evidence}
    ) == 1


def test_cross_claim_duplicate_document_is_a_possible_anomaly() -> None:
    digest = hashlib.sha256(b"shared document").hexdigest()
    dataset = DatasetManifest(
        claims=[
            ClaimManifest(
                claim_id="CLM001",
                policy_number="POL-001",
                documents=[
                    DocumentManifest(
                        filename="bill.pdf",
                        path=Path("bill.pdf"),
                        sha256=digest,
                    )
                ],
            )
        ],
        duplicate_documents={
            digest: [
                DocumentReference(
                    claim_id="CLM001",
                    filename="bill.pdf",
                ),
                DocumentReference(
                    claim_id="CLM002",
                    filename="bill_copy.pdf",
                ),
            ]
        },
    )

    report = FraudSignalService().analyze(_extract([]), dataset)

    duplicate = next(
        signal
        for signal in report.signals
        if signal.signal_type is FraudSignalType.DUPLICATE_DOCUMENT
    )
    assert duplicate.classification is SignalClassification.POSSIBLE_ANOMALY
    assert {item.claim_id for item in duplicate.supporting_evidence} == {
        "CLM001",
        "CLM002",
    }
    assert {
        item.source_filename for item in duplicate.supporting_evidence
    } == {"bill.pdf", "bill_copy.pdf"}
    assert {
        item.document_sha256 for item in duplicate.supporting_evidence
    } == {digest}


def test_reversed_admission_and_discharge_dates_are_confirmed_inconsistency() -> None:
    evidence = _extract(
        [
            (
                "discharge.pdf",
                "Admission Date: 27/11/2026\nDischarge Date: 21/11/2026",
            )
        ]
    )

    report = FraudSignalService().analyze(evidence)

    date_signal = next(
        signal
        for signal in report.signals
        if signal.signal_type is FraudSignalType.DATE_INCONSISTENCY
    )
    assert date_signal.classification is (
        SignalClassification.CONFIRMED_INCONSISTENCY
    )
    assert date_signal.severity is SignalSeverity.HIGH
    assert {
        item.source_filename for item in date_signal.supporting_evidence
    } == {"discharge.pdf"}
    assert {
        item.field_name
        for item in date_signal.supporting_evidence
    } == {EvidenceField.ADMISSION_DATE, EvidenceField.DISCHARGE_DATE}


def test_financial_validation_discrepancy_keeps_source_provenance() -> None:
    evidence = _extract(
        [
            (
                "bill.pdf",
                "Total Billed: ₹ 1,000\n"
                "Room charges: ₹ 400\n"
                "Consultation INR 100",
            )
        ]
    )

    report = FraudSignalService().analyze(evidence)

    financial_signal = next(
        signal
        for signal in report.signals
        if signal.signal_type is FraudSignalType.FINANCIAL_DISCREPANCY
    )
    assert financial_signal.classification is (
        SignalClassification.CONFIRMED_INCONSISTENCY
    )
    assert financial_signal.severity is SignalSeverity.MEDIUM
    assert any(
        item.field_name is not None
        and item.field_name.value == "total_billed"
        and item.source_filename == "bill.pdf"
        for item in financial_signal.supporting_evidence
    )
    assert any(
        item.field_name is not None
        and item.field_name.value == "bill_line_items"
        and item.source_filename == "bill.pdf"
        for item in financial_signal.supporting_evidence
    )
    assert {
        item.field_name for item in financial_signal.supporting_evidence
    } == {EvidenceField.TOTAL_BILLED, EvidenceField.BILL_LINE_ITEMS}


def test_consistent_patient_details_and_balanced_bill_have_no_signals() -> None:
    evidence = _extract(
        [
            (
                "bill.pdf",
                "Hospital Bill\n"
                "Patient Name: Synthetic Person\n"
                "Patient Age: 42\n"
                "Invoice Number: SYNTH-INV-001\n"
                "Room charges: ₹ 200\n"
                "Consultation INR 100\n"
                "Total Billed: ₹ 300",
            ),
            (
                "discharge.pdf",
                "Discharge Summary\n"
                "Patient Name: Synthetic Person\n"
                "Age of Patient: 42 years old\n"
                "Admission Date: 21/11/2026\n"
                "Discharge Date: 23/11/2026",
            ),
        ]
    )

    report = FraudSignalService().analyze(evidence)

    assert evidence.conflicting_fields == []
    assert evidence.financial_validations
    assert not any(
        validation.has_discrepancy
        for validation in evidence.financial_validations
    )
    assert report.signals == ()


def test_missing_evidence_does_not_create_signals() -> None:
    report = FraudSignalService().analyze(_extract([]))

    assert report.claim_id == "CLM001"
    assert report.signals == ()
