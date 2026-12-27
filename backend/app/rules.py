from dataclasses import dataclass
from datetime import date
from enum import Enum
import re

from app.document_processing.models import ClaimProcessingResult
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)


M7_EFFECTIVE_DATE = date(2027, 1, 1)


class RulesVersion(str, Enum):
    M6 = "m6"
    M7 = "m7"
    UNRESOLVED = "unresolved"


class ClaimType(str, Enum):
    HOSPITALIZATION = "hospitalization"
    DAY_CARE = "day_care"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ClaimTypeClassification:
    claim_type: ClaimType
    review_reasons: tuple[str, ...] = ()


def admission_date_from_evidence(
    evidence: EvidenceExtractionResult,
) -> date | None:
    if EvidenceField.ADMISSION_DATE in evidence.conflicting_fields:
        return None
    candidates = evidence.admission_dates or []
    if not candidates:
        return None

    dates: set[date] = set()
    for candidate in candidates:
        try:
            dates.add(date.fromisoformat(candidate.extracted_value))
        except ValueError:
            return None
    return next(iter(dates)) if len(dates) == 1 else None


def _date_values(
    candidates: list[EvidenceCandidate] | None,
) -> tuple[set[date], bool]:
    dates: set[date] = set()
    invalid = False
    for candidate in candidates or []:
        try:
            dates.add(date.fromisoformat(candidate.extracted_value))
        except ValueError:
            invalid = True
    return dates, invalid


def select_rules_version(admission_date: date | None) -> RulesVersion:
    if admission_date is None:
        return RulesVersion.UNRESOLVED
    if admission_date >= M7_EFFECTIVE_DATE:
        return RulesVersion.M7
    return RulesVersion.M6


def classify_claim_type(
    processing: ClaimProcessingResult,
    evidence: EvidenceExtractionResult,
) -> ClaimType:
    return classify_claim_type_details(processing, evidence).claim_type


def classify_claim_type_details(
    processing: ClaimProcessingResult,
    evidence: EvidenceExtractionResult,
) -> ClaimTypeClassification:
    admission_date = admission_date_from_evidence(evidence)
    discharge_dates = evidence.discharge_dates or []
    parsed_admission_dates, invalid_admission_date = _date_values(
        evidence.admission_dates
    )
    parsed_discharge_dates, invalid_discharge_date = _date_values(
        discharge_dates
    )
    admission_ambiguous = (
        invalid_admission_date
        or len(parsed_admission_dates) > 1
        or EvidenceField.ADMISSION_DATE in evidence.conflicting_fields
    )
    discharge_ambiguous = (
        invalid_discharge_date
        or len(parsed_discharge_dates) > 1
        or EvidenceField.DISCHARGE_DATE in evidence.conflicting_fields
    )
    same_day = (
        admission_date is not None
        and len(parsed_discharge_dates) == 1
        and admission_date in parsed_discharge_dates
    )

    discharge_sources = {
        candidate.source_filename for candidate in discharge_dates
    }
    discharge_summary_text = "\n".join(
        page.text
        for document in processing.documents
        for page in document.pages
        if page.text is not None
        and (
            document.filename in discharge_sources
            or "discharge summary" in page.text.casefold()
        )
    ).casefold()
    has_day_care_marker = re.search(r"\bday[\s-]+care\b", discharge_summary_text)
    has_inpatient_marker = re.search(
        r"\bnot\s+(?:a\s+)?day[\s-]+care\b"
        r"|\bnot\s+eligible\s+for\s+day[\s-]+care\b"
        r"|\binpatient\s+hospitali[sz]ation\b",
        discharge_summary_text,
    )

    procedure_text = " ".join(
        [
            *(candidate.extracted_value for candidate in evidence.diagnoses or []),
            *(item.description for item in evidence.bill_line_items or []),
            discharge_summary_text,
        ]
    ).casefold()
    has_eligible_procedure = any(
        re.search(pattern, procedure_text) is not None
        for pattern in (
            r"\bcataract\s+(?:surgery|operation|procedure)\b",
            r"\bdialysis\b",
            r"\bchemotherapy\b",
            r"\blithotripsy\b",
            r"\btonsillectomy\b",
            r"\bendoscop\w*\b",
        )
    )

    possible_day_care = bool(has_day_care_marker) or same_day
    date_conflict = (
        (admission_ambiguous or discharge_ambiguous)
        and (has_eligible_procedure or possible_day_care)
    )
    explicit_conflict = bool(has_day_care_marker) and bool(has_inpatient_marker)
    same_day_conflict = same_day and bool(has_inpatient_marker)

    review_reasons: list[str] = []
    if date_conflict:
        review_reasons.append(
            "Admission or discharge date evidence is conflicting or ambiguous "
            "for day-care classification."
        )
    if explicit_conflict or same_day_conflict:
        review_reasons.append(
            "Day-care wording conflicts with other discharge-summary or date "
            "evidence."
        )
    if has_day_care_marker and not has_eligible_procedure:
        review_reasons.append(
            "Discharge-summary day-care wording is present, but the extracted "
            "procedure does not match a supported M7 day-care category."
        )

    if review_reasons:
        return ClaimTypeClassification(
            ClaimType.UNKNOWN,
            tuple(review_reasons),
        )
    if has_eligible_procedure and possible_day_care:
        return ClaimTypeClassification(ClaimType.DAY_CARE)
    if admission_date is None:
        return ClaimTypeClassification(
            ClaimType.UNKNOWN,
            ("An unambiguous admission date is needed to classify the claim.",),
        )
    return ClaimTypeClassification(ClaimType.HOSPITALIZATION)
