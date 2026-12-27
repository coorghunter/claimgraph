from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Sequence
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.dataset.models import ClaimManifest, DocumentManifest
from app.dataset.service import DatasetService
from app.document_processing.models import ExtractionMethod
from app.document_processing.processor import DocumentProcessor
from app.evidence.models import EvidenceCandidate
from app.evidence.service import EvidenceExtractor
from app.schemas import JobState


class RegistrationFieldCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    value: str
    original_text: str
    supporting_text: str
    source_filename: str
    page_number: int = Field(ge=1)
    extraction_method: ExtractionMethod
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class RegistrationDocumentIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_filename: str
    page_number: int | None = Field(default=None, ge=1)
    error_type: str


class ClaimRegistrationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    policy_numbers: list[RegistrationFieldCandidate]
    patient_names: list[RegistrationFieldCandidate]
    hospital_names: list[RegistrationFieldCandidate]
    admission_dates: list[RegistrationFieldCandidate]
    discharge_dates: list[RegistrationFieldCandidate]
    document_issues: list[RegistrationDocumentIssue]


class ClaimRegistrationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    claim_id: str
    job_id: str
    status: JobState
    status_url: str


def preview_claim_registration(
    files: Sequence[tuple[str, bytes]],
    dataset_service: DatasetService,
    document_processor: DocumentProcessor,
    evidence_extractor: EvidenceExtractor,
) -> ClaimRegistrationPreview:
    if not files:
        raise ValueError("At least one document is required")

    with TemporaryDirectory(prefix="claim-registration-preview-") as temp_dir:
        documents: list[DocumentManifest] = []
        for index, (filename, content) in enumerate(files):
            normalized_filename = dataset_service.validate_upload(
                filename,
                content,
            )
            path = (
                Path(temp_dir)
                / f"{index}{Path(normalized_filename).suffix.casefold()}"
            )
            path.write_bytes(content)
            document_processor.validate_document_path(path)
            documents.append(
                DocumentManifest(
                    filename=normalized_filename,
                    path=path,
                    sha256=sha256(content).hexdigest(),
                )
            )

        manifest = ClaimManifest(
            claim_id=f"REGISTRATION_PREVIEW_{uuid4().hex}",
            policy_number=None,
            documents=documents,
        )
        processing_result = document_processor.process_claim(manifest)
        evidence = evidence_extractor.extract(processing_result)
        document_issues: list[RegistrationDocumentIssue] = []
        for document in processing_result.documents:
            if document.error:
                document_issues.append(
                    RegistrationDocumentIssue(
                        source_filename=document.filename,
                        error_type=document.error,
                    )
                )
                continue
            document_issues.extend(
                RegistrationDocumentIssue(
                    source_filename=document.filename,
                    page_number=page.page_number,
                    error_type=page.error,
                )
                for page in document.pages
                if page.error
            )

        return ClaimRegistrationPreview(
            policy_numbers=_evidence_candidates(evidence.policy_numbers),
            patient_names=_evidence_candidates(evidence.patient_names),
            hospital_names=_evidence_candidates(evidence.hospital_names),
            admission_dates=_evidence_candidates(evidence.admission_dates),
            discharge_dates=_evidence_candidates(evidence.discharge_dates),
            document_issues=document_issues,
        )


def _evidence_candidates(
    candidates: list[EvidenceCandidate] | None,
) -> list[RegistrationFieldCandidate]:
    return [
        RegistrationFieldCandidate(
            value=candidate.extracted_value,
            original_text=candidate.original_text,
            supporting_text=candidate.supporting_text,
            source_filename=candidate.source_filename,
            page_number=candidate.page_number,
            extraction_method=candidate.extraction_method,
            confidence=candidate.confidence,
        )
        for candidate in candidates or ()
    ]
