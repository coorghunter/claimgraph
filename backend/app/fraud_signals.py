from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from enum import Enum

from app.dataset.models import DatasetManifest
from app.document_processing.models import ExtractionMethod
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
    FinancialValidation,
)


class FraudSignalType(str, Enum):
    DUPLICATE_DOCUMENT = "duplicate_document"
    INVOICE_INCONSISTENCY = "invoice_inconsistency"
    PATIENT_DETAIL_CONFLICT = "patient_detail_conflict"
    DATE_INCONSISTENCY = "date_inconsistency"
    FINANCIAL_DISCREPANCY = "financial_discrepancy"


class SignalSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SignalClassification(str, Enum):
    """Evidence-level certainty; neither value is a fraud determination."""

    CONFIRMED_INCONSISTENCY = "confirmed_inconsistency"
    POSSIBLE_ANOMALY = "possible_anomaly"


@dataclass(frozen=True)
class SignalProvenance:
    source_filename: str
    claim_id: str
    field_name: EvidenceField | None = None
    page_number: int | None = None
    extraction_method: ExtractionMethod | None = None
    confidence: float | None = None
    document_sha256: str | None = None


@dataclass(frozen=True)
class FraudSignal:
    signal_type: FraudSignalType
    severity: SignalSeverity
    classification: SignalClassification
    reason: str
    supporting_evidence: tuple[SignalProvenance, ...]


@dataclass(frozen=True)
class FraudSignalReport:
    claim_id: str
    signals: tuple[FraudSignal, ...]


class FraudSignalService:
    """Report evidence inconsistencies for review; never determine fraud."""

    def analyze(
        self,
        evidence: EvidenceExtractionResult,
        dataset: DatasetManifest | None = None,
    ) -> FraudSignalReport:
        signals: list[FraudSignal] = []
        if dataset is not None:
            signals.extend(self._duplicate_document_signals(evidence, dataset))
        signals.extend(self._invoice_signals(evidence))
        signals.extend(self._patient_signals(evidence))
        signals.extend(self._date_signals(evidence))
        signals.extend(self._financial_signals(evidence))
        return FraudSignalReport(
            claim_id=evidence.claim_id,
            signals=tuple(signals),
        )

    @staticmethod
    def _duplicate_document_signals(
        evidence: EvidenceExtractionResult,
        dataset: DatasetManifest,
    ) -> list[FraudSignal]:
        current_claims = [
            claim
            for claim in dataset.claims
            if claim.claim_id == evidence.claim_id
        ]
        if len(current_claims) != 1:
            return []

        documents_by_hash: dict[str, list[SignalProvenance]] = defaultdict(list)
        for document in current_claims[0].documents:
            documents_by_hash[document.sha256].append(
                SignalProvenance(
                    source_filename=document.filename,
                    claim_id=evidence.claim_id,
                    document_sha256=document.sha256,
                )
            )

        signals: list[FraudSignal] = []
        for digest, provenance in sorted(documents_by_hash.items()):
            if len(provenance) < 2:
                continue
            signals.append(
                FraudSignal(
                    signal_type=FraudSignalType.DUPLICATE_DOCUMENT,
                    severity=SignalSeverity.LOW,
                    classification=SignalClassification.CONFIRMED_INCONSISTENCY,
                    reason=(
                        "Multiple documents in this claim have identical "
                        "content hashes; confirm they are duplicate copies."
                    ),
                    supporting_evidence=tuple(
                        sorted(
                            provenance,
                            key=lambda item: item.source_filename,
                        )
                    ),
                )
            )

        for digest, references in sorted(
            dataset.duplicate_documents.items()
        ):
            claim_references = [
                reference
                for reference in references
                if reference.claim_id == evidence.claim_id
            ]
            other_references = [
                reference
                for reference in references
                if reference.claim_id != evidence.claim_id
            ]
            if not claim_references or not other_references:
                continue
            related = [
                SignalProvenance(
                    source_filename=reference.filename,
                    claim_id=reference.claim_id,
                    document_sha256=digest,
                )
                for reference in (*claim_references, *other_references)
            ]
            signals.append(
                FraudSignal(
                    signal_type=FraudSignalType.DUPLICATE_DOCUMENT,
                    severity=SignalSeverity.LOW,
                    classification=SignalClassification.POSSIBLE_ANOMALY,
                    reason=(
                        "Identical document content is referenced by multiple "
                        "claims; this may be legitimate shared documentation."
                    ),
                    supporting_evidence=tuple(
                        sorted(
                            related,
                            key=lambda item: (
                                item.claim_id,
                                item.source_filename,
                            ),
                        )
                    ),
                )
            )
        return signals

    @staticmethod
    def _invoice_signals(
        evidence: EvidenceExtractionResult,
    ) -> list[FraudSignal]:
        candidates = evidence.invoice_numbers or []
        if (
            EvidenceField.INVOICE_NUMBER not in evidence.conflicting_fields
            or len({candidate.normalized_value for candidate in candidates}) < 2
        ):
            return []
        return [
            FraudSignal(
                signal_type=FraudSignalType.INVOICE_INCONSISTENCY,
                severity=SignalSeverity.MEDIUM,
                classification=SignalClassification.POSSIBLE_ANOMALY,
                reason=(
                    "Different invoice-number candidates were extracted; "
                    "verify the source documents and whether multiple invoices "
                    "are expected."
                ),
                supporting_evidence=_candidate_provenance(
                    evidence.claim_id,
                    candidates,
                ),
            )
        ]

    @staticmethod
    def _patient_signals(
        evidence: EvidenceExtractionResult,
    ) -> list[FraudSignal]:
        candidates: list[EvidenceCandidate] = []
        for field, field_candidates in (
            (EvidenceField.PATIENT_NAME, evidence.patient_names),
            (EvidenceField.PATIENT_AGE, evidence.patient_ages),
        ):
            values = field_candidates or []
            if (
                field in evidence.conflicting_fields
                and len({candidate.normalized_value for candidate in values}) > 1
            ):
                candidates.extend(values)
        if not candidates:
            return []
        return [
            FraudSignal(
                signal_type=FraudSignalType.PATIENT_DETAIL_CONFLICT,
                severity=SignalSeverity.MEDIUM,
                classification=SignalClassification.POSSIBLE_ANOMALY,
                reason=(
                    "Different patient-name or age candidates were extracted; "
                    "verify the values and source provenance."
                ),
                supporting_evidence=_candidate_provenance(
                    evidence.claim_id,
                    candidates,
                ),
            )
        ]

    @staticmethod
    def _date_signals(
        evidence: EvidenceExtractionResult,
    ) -> list[FraudSignal]:
        signals: list[FraudSignal] = []
        admission_candidates = evidence.admission_dates or []
        discharge_candidates = evidence.discharge_dates or []

        conflicting_date_candidates = [
            candidate
            for field, candidates in (
                (EvidenceField.ADMISSION_DATE, admission_candidates),
                (EvidenceField.DISCHARGE_DATE, discharge_candidates),
            )
            if field in evidence.conflicting_fields
            for candidate in candidates
        ]
        if len(
            {
                candidate.normalized_value
                for candidate in conflicting_date_candidates
            }
        ) > 1:
            signals.append(
                FraudSignal(
                    signal_type=FraudSignalType.DATE_INCONSISTENCY,
                    severity=SignalSeverity.MEDIUM,
                    classification=SignalClassification.POSSIBLE_ANOMALY,
                    reason=(
                        "Conflicting admission or discharge date candidates "
                        "were extracted; verify the source documents."
                    ),
                    supporting_evidence=_candidate_provenance(
                        evidence.claim_id,
                        conflicting_date_candidates,
                    ),
                )
            )

        reversed_pairs = []
        for admission in admission_candidates:
            admission_date = _candidate_date(admission)
            if admission_date is None:
                continue
            for discharge in discharge_candidates:
                discharge_date = _candidate_date(discharge)
                if (
                    discharge_date is not None
                    and admission_date > discharge_date
                ):
                    reversed_pairs.append((admission, discharge))
        if reversed_pairs:
            candidates = [
                candidate
                for pair in reversed_pairs
                for candidate in pair
            ]
            signals.append(
                FraudSignal(
                    signal_type=FraudSignalType.DATE_INCONSISTENCY,
                    severity=SignalSeverity.HIGH,
                    classification=SignalClassification.CONFIRMED_INCONSISTENCY,
                    reason=(
                        "An extracted admission date falls after an extracted "
                        "discharge date; verify both source dates."
                    ),
                    supporting_evidence=_candidate_provenance(
                        evidence.claim_id,
                        candidates,
                    ),
                )
            )
        return signals

    @staticmethod
    def _financial_signals(
        evidence: EvidenceExtractionResult,
    ) -> list[FraudSignal]:
        return [
            FraudSignal(
                signal_type=FraudSignalType.FINANCIAL_DISCREPANCY,
                severity=SignalSeverity.MEDIUM,
                classification=SignalClassification.CONFIRMED_INCONSISTENCY,
                reason=(
                    f"Extracted bill-line sum "
                    f"{validation.line_item_sum} differs from extracted billed "
                    f"total {validation.total_billed} by "
                    f"{validation.difference}; check source values before "
                    "drawing a claim conclusion."
                ),
                supporting_evidence=_financial_provenance(evidence, validation),
            )
            for validation in evidence.financial_validations
            if validation.has_discrepancy
        ]


def _candidate_provenance(
    claim_id: str,
    candidates: list[EvidenceCandidate],
) -> tuple[SignalProvenance, ...]:
    unique = {
        (
            candidate.field_name,
            candidate.source_filename,
            candidate.page_number,
            candidate.extraction_method,
            candidate.confidence,
        ): SignalProvenance(
            source_filename=candidate.source_filename,
            claim_id=claim_id,
            field_name=candidate.field_name,
            page_number=candidate.page_number,
            extraction_method=candidate.extraction_method,
            confidence=candidate.confidence,
        )
        for candidate in candidates
    }
    return tuple(
        unique[key]
        for key in sorted(
            unique,
            key=lambda item: (
                item[0].value,
                item[1],
                item[2],
                item[3].value,
                item[4] if item[4] is not None else -1,
            ),
        )
    )


def _financial_provenance(
    evidence: EvidenceExtractionResult,
    validation: FinancialValidation,
) -> tuple[SignalProvenance, ...]:
    total_candidates = [
        candidate
        for candidate in evidence.total_billed or []
        if candidate.source_filename == validation.total_source_filename
        and candidate.page_number == validation.total_page_number
    ]
    provenance = list(
        _candidate_provenance(evidence.claim_id, total_candidates)
    )
    if not total_candidates:
        provenance.append(
            SignalProvenance(
                source_filename=validation.total_source_filename,
                claim_id=evidence.claim_id,
                field_name=EvidenceField.TOTAL_BILLED,
                page_number=validation.total_page_number,
            )
        )
    for item in evidence.bill_line_items or []:
        provenance.append(
            SignalProvenance(
                source_filename=item.source_filename,
                claim_id=evidence.claim_id,
                field_name=EvidenceField.BILL_LINE_ITEMS,
                page_number=item.page_number,
                extraction_method=item.extraction_method,
                confidence=item.confidence,
            )
        )
    return tuple(
        sorted(
            set(provenance),
            key=lambda item: (
                item.source_filename,
                item.page_number if item.page_number is not None else 0,
                item.field_name.value if item.field_name else "",
            ),
        )
    )


def _candidate_date(candidate: EvidenceCandidate) -> date | None:
    try:
        return date.fromisoformat(candidate.extracted_value)
    except ValueError:
        return None
