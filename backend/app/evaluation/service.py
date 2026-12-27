from decimal import Decimal, InvalidOperation
from enum import Enum
from collections import defaultdict
import re
from typing import Any

from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
)


EVALUATED_FIELDS = (
    "patient_name",
    "hospital_name",
    "admission_date",
    "discharge_date",
    "diagnosis",
    "total_billed",
    "invoice_number",
)

_CANDIDATE_ATTRIBUTES = {
    "patient_name": "patient_names",
    "hospital_name": "hospital_names",
    "admission_date": "admission_dates",
    "discharge_date": "discharge_dates",
    "diagnosis": "diagnoses",
    "total_billed": "total_billed",
    "invoice_number": "invoice_numbers",
}


class EvaluationStatus(str, Enum):
    EXACT_MATCH = "exact_match"
    MISMATCH = "mismatch"
    MISSING_PREDICTION = "missing_prediction"
    AMBIGUOUS_REFERENCE = "ambiguous_reference"


def evaluate_fixture(
    fixture: dict[str, Any],
    predictions: dict[str, EvidenceExtractionResult],
    reference_file: str,
) -> dict[str, Any]:
    reference_claims = fixture["claims"]
    claims: list[dict[str, Any]] = []
    field_status_counts = {status.value: 0 for status in EvaluationStatus}
    for reference_claim in reference_claims:
        claim_id = reference_claim["claim_id"]
        if claim_id not in predictions:
            raise ValueError(f"Missing prediction for claim {claim_id}")
        report = evaluate_claim(reference_claim, predictions[claim_id])
        claims.append(report)
        for field in report["fields"].values():
            field_status_counts[field["result"]] += 1

    return {
        "evaluation_type": fixture["fixture_type"],
        "reference_file": reference_file,
        "description": fixture["description"],
        "evidence_basis": fixture["evidence_basis"],
        "verification_statuses": fixture["verification_statuses"],
        "claims": claims,
        "summary": {
            "claims_evaluated": len(claims),
            "scalar_fields_evaluated": len(claims) * len(EVALUATED_FIELDS),
            "field_results": field_status_counts,
        },
    }


def evaluate_claim(
    reference_claim: dict[str, Any],
    prediction: EvidenceExtractionResult,
) -> dict[str, Any]:
    claim_id = reference_claim["claim_id"]
    if prediction.claim_id != claim_id:
        raise ValueError(
            f"Prediction claim {prediction.claim_id} does not match reference "
            f"claim {claim_id}"
        )

    fields: dict[str, Any] = {}
    for field_name in EVALUATED_FIELDS:
        reference = reference_claim["fields"][field_name]
        status = reference["status"]
        if status not in {"ocr_read", "ocr_ambiguous"}:
            raise ValueError(
                f"Unsupported reference status for {claim_id}.{field_name}: "
                f"{status}"
            )
        candidates = getattr(
            prediction,
            _CANDIDATE_ATTRIBUTES[field_name],
        ) or []
        candidate_values = [
            _candidate_record(candidate) for candidate in candidates
        ]
        if status == "ocr_ambiguous":
            result = EvaluationStatus.AMBIGUOUS_REFERENCE
        elif not candidates:
            result = EvaluationStatus.MISSING_PREDICTION
        elif any(
            _matches(field_name, reference["value"], candidate)
            for candidate in candidates
        ):
            result = EvaluationStatus.EXACT_MATCH
        else:
            result = EvaluationStatus.MISMATCH

        fields[field_name] = {
            "reference": _reference_record(reference),
            "predictions": candidate_values,
            "result": result.value,
        }

    return {
        "claim_id": claim_id,
        "fields": fields,
        "bill_line_items": _evaluate_line_items(
            reference_claim["bill_line_items"],
            fields["invoice_number"]["predictions"],
            prediction,
        ),
    }


def _candidate_record(candidate: EvidenceCandidate) -> dict[str, Any]:
    return {
        "value": candidate.extracted_value,
        "source": candidate.source_filename,
        "page": candidate.page_number,
        "extraction_method": candidate.extraction_method.value,
        "confidence": candidate.confidence,
    }


def _reference_record(reference: dict[str, Any]) -> dict[str, Any]:
    return {
        "value": reference["value"],
        "verification_status": reference["status"],
        "provenance": reference["provenance"],
        "notes": reference.get("notes"),
    }


def _matches(
    field_name: str,
    reference_value: Any,
    candidate: EvidenceCandidate,
) -> bool:
    if field_name == "total_billed":
        try:
            return Decimal(str(reference_value)) == Decimal(
                candidate.extracted_value
            )
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(
                f"Invalid monetary value for {field_name}"
            ) from exc

    expected = _normalize_text(str(reference_value), field_name)
    if field_name == "patient_name":
        observed = candidate.normalized_value
    else:
        observed = _normalize_text(candidate.extracted_value, field_name)
    return expected == observed


def _normalize_text(value: str, field_name: str) -> str:
    cleaned = " ".join(value.split()).casefold()
    if field_name == "patient_name":
        cleaned = "".join(
            character if character.isalnum() else " "
            for character in cleaned
        )
        cleaned = " ".join(cleaned.split())
    return cleaned


def _evaluate_line_items(
    reference_items: list[dict[str, Any]],
    invoice_candidates: list[dict[str, Any]],
    prediction: EvidenceExtractionResult,
) -> dict[str, Any]:
    unsupported_statuses = {
        item["status"]
        for item in reference_items
        if item["status"] not in {"ocr_read", "ocr_ambiguous"}
    }
    if unsupported_statuses:
        raise ValueError(
            "Unsupported line-item reference status: "
            + ", ".join(sorted(unsupported_statuses))
        )
    verified_items = [
        item for item in reference_items if item["status"] != "ocr_ambiguous"
    ]
    ambiguous_items = [
        item for item in reference_items if item["status"] == "ocr_ambiguous"
    ]
    predicted_items = prediction.bill_line_items or []

    reference_sum = _sum_amounts(reference_items)
    verified_sum = _sum_amounts(verified_items)
    ambiguous_sum = _sum_amounts(ambiguous_items)
    predicted_sum = sum(
        (item.amount for item in predicted_items),
        start=Decimal("0"),
    )
    duplicate_groups = _detect_duplicate_invoices(
        invoice_candidates,
        predicted_items,
        prediction.total_billed or [],
    )
    duplicate_sources = {
        source
        for group in duplicate_groups
        for source in group["duplicate_sources"]
    }
    reference_sources = {item["source"] for item in reference_items}
    invoice_sources = {candidate["source"] for candidate in invoice_candidates}
    total_sources = {
        item.source_filename for item in prediction.total_billed or []
    }
    bill_sources = reference_sources | invoice_sources | total_sources
    in_scope_items = [
        item for item in predicted_items if item.source_filename in bill_sources
    ]
    out_of_scope_items = [
        item for item in predicted_items if item.source_filename not in bill_sources
    ]
    duplicate_aware_items = [
        item for item in in_scope_items
        if item.source_filename not in duplicate_sources
    ]
    raw_diagnostics = _match_line_items(reference_items, in_scope_items)
    duplicate_aware_diagnostics = _match_line_items(
        reference_items,
        duplicate_aware_items,
    )
    out_of_scope_sum = sum(
        (item.amount for item in out_of_scope_items),
        start=Decimal("0"),
    )
    duplicate_copy_items = [
        item for item in in_scope_items
        if item.source_filename in duplicate_sources
    ]
    duplicate_copy_sum = sum(
        (item.amount for item in duplicate_copy_items),
        start=Decimal("0"),
    )

    return {
        "comparison_scope": (
            "Raw counts and sums retain every extracted item. Source-aware "
            "diagnostics match description and amount; duplicate-aware "
            "diagnostics omit only confirmed duplicate invoice copies. "
            "Out-of-scope sources are reported separately."
        ),
        "reference": {
            "count": len(reference_items),
            "sum": reference_sum,
            "verified_count": len(verified_items),
            "verified_sum": verified_sum,
            "ambiguous_count": len(ambiguous_items),
            "ambiguous_sum": ambiguous_sum,
            "items": [
                {
                    "amount": Decimal(str(item["amount"])),
                    "description": item["description"],
                    "verification_status": item["status"],
                    "source": item["source"],
                    "page": item["page"],
                    "notes": item.get("notes"),
                }
                for item in reference_items
            ],
        },
        "prediction": {
            "count": len(predicted_items),
            "sum": predicted_sum,
            "items": [
                {
                    "amount": item.amount,
                    "description": item.description,
                    "source": item.source_filename,
                    "page": item.page_number,
                    "extraction_method": item.extraction_method.value,
                    "confidence": item.confidence,
                }
                for item in predicted_items
            ],
        },
        "reconciliation": {
            "count_difference": len(predicted_items) - len(reference_items),
            "sum_difference": predicted_sum - reference_sum,
        },
        "diagnostics": {
            "source_scope_basis": (
                "Reference bill-line-item source provenance plus extracted "
                "invoice-number and total-billed source provenance."
            ),
            "bill_invoice_sources": sorted(bill_sources),
            "out_of_scope_prediction": {
                "count": len(out_of_scope_items),
                "sum": out_of_scope_sum,
                "items": [
                    _predicted_line_item_record(item, disposition="out_of_scope")
                    for item in out_of_scope_items
                ],
            },
            "duplicate_invoices": duplicate_groups,
            "duplicate_copy_prediction": {
                "count": len(duplicate_copy_items),
                "sum": duplicate_copy_sum,
                "items": [
                    _predicted_line_item_record(
                        item,
                        disposition="duplicate_invoice_copy",
                    )
                    for item in duplicate_copy_items
                ],
            },
            "raw": {
                "prediction_count": len(in_scope_items),
                "prediction_sum": _sum_predicted(in_scope_items),
                **raw_diagnostics,
            },
            "duplicate_aware": {
                "prediction_count": len(duplicate_aware_items),
                "prediction_sum": _sum_predicted(duplicate_aware_items),
                **duplicate_aware_diagnostics,
            },
        },
    }


def _detect_duplicate_invoices(
    invoice_candidates: list[dict[str, Any]],
    line_items: list[BillLineItemEvidence],
    totals: list[EvidenceCandidate],
) -> list[dict[str, Any]]:
    invoice_sources: dict[str, set[str]] = defaultdict(set)
    invoice_values: dict[str, str] = {}
    for candidate in invoice_candidates:
        key = _normalize_invoice(candidate["value"])
        if key:
            invoice_sources[key].add(candidate["source"])
            invoice_values[key] = candidate["value"]

    items_by_source: dict[str, list[BillLineItemEvidence]] = defaultdict(list)
    for item in line_items:
        items_by_source[item.source_filename].append(item)
    totals_by_source: dict[str, set[Decimal]] = defaultdict(set)
    for candidate in totals:
        try:
            totals_by_source[candidate.source_filename].add(
                Decimal(candidate.extracted_value)
            )
        except InvalidOperation as exc:
            raise ValueError(
                "Invalid predicted billed total while checking duplicate invoices"
            ) from exc

    groups: list[dict[str, Any]] = []
    for invoice_key, sources in sorted(invoice_sources.items()):
        by_content: dict[
            tuple[tuple[str, Decimal], ...],
            list[str],
        ] = defaultdict(list)
        for source in sorted(sources):
            fingerprint = _line_item_fingerprint(items_by_source[source])
            if len(fingerprint) < 2:
                continue
            by_content[fingerprint].append(source)
        for fingerprint, matching_sources in by_content.items():
            if len(matching_sources) < 2:
                continue
            if not _totals_compatible(matching_sources, totals_by_source):
                continue
            canonical_source, *duplicate_sources = matching_sources
            groups.append(
                {
                    "invoice_number": invoice_values[invoice_key],
                    "sources": matching_sources,
                    "canonical_source": canonical_source,
                    "duplicate_sources": duplicate_sources,
                    "matching_line_item_count": len(fingerprint),
                    "content_match": "exact_description_and_amount_multiset",
                    "totals_compatible": True,
                }
            )
    return groups


def _line_item_fingerprint(
    items: list[BillLineItemEvidence],
) -> tuple[tuple[str, Decimal], ...]:
    return tuple(
        sorted(
            (
                _normalize_description(item.description),
                item.amount,
            )
            for item in items
        )
    )


def _totals_compatible(
    sources: list[str],
    totals_by_source: dict[str, set[Decimal]],
) -> bool:
    observed = {
        amount
        for source in sources
        for amount in totals_by_source.get(source, set())
    }
    return len(observed) <= 1


def _normalize_invoice(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _normalize_description(value: str) -> str:
    return " ".join(
        re.sub(r"[^a-z0-9]+", " ", value.casefold()).split()
    )


def _match_line_items(
    reference_items: list[dict[str, Any]],
    predicted_items: list[BillLineItemEvidence],
) -> dict[str, Any]:
    unmatched = {
        status: [
            index
            for index, item in enumerate(reference_items)
            if item["status"] == status
        ]
        for status in ("ocr_read", "ocr_ambiguous")
    }
    matched_verified: list[dict[str, Any]] = []
    matched_ambiguous: list[dict[str, Any]] = []
    extra: list[dict[str, Any]] = []

    for item in predicted_items:
        match = _take_reference_match(
            item,
            reference_items,
            unmatched["ocr_read"],
        )
        if match is not None:
            matched_verified.append(
                _line_item_match_record(item, reference_items[match])
            )
            continue
        match = _take_reference_match(
            item,
            reference_items,
            unmatched["ocr_ambiguous"],
        )
        if match is not None:
            matched_ambiguous.append(
                _line_item_match_record(item, reference_items[match])
            )
            continue
        extra.append(
            _predicted_line_item_record(item, disposition="extra_predicted_item")
        )

    missing_verified = [
        _reference_line_item_record(reference_items[index])
        for index in unmatched["ocr_read"]
    ]
    missing_ambiguous = [
        _reference_line_item_record(reference_items[index])
        for index in unmatched["ocr_ambiguous"]
    ]
    return {
        "matched_verified_reference_items": matched_verified,
        "matched_ambiguous_reference_items": matched_ambiguous,
        "missing_reference_items": {
            "verified": missing_verified,
            "ambiguous": missing_ambiguous,
        },
        "extra_predicted_items": extra,
    }


def _take_reference_match(
    predicted: BillLineItemEvidence,
    references: list[dict[str, Any]],
    available_indices: list[int],
) -> int | None:
    predicted_description = _normalize_description(predicted.description)
    for index in available_indices:
        reference = references[index]
        if (
            _normalize_description(reference["description"])
            == predicted_description
            and Decimal(str(reference["amount"])) == predicted.amount
        ):
            available_indices.remove(index)
            return index
    return None


def _line_item_match_record(
    prediction: BillLineItemEvidence,
    reference: dict[str, Any],
) -> dict[str, Any]:
    return {
        "prediction": _predicted_line_item_record(prediction),
        "reference": _reference_line_item_record(reference),
    }


def _reference_line_item_record(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "amount": Decimal(str(item["amount"])),
        "description": item["description"],
        "verification_status": item["status"],
        "source": item["source"],
        "page": item["page"],
        "notes": item.get("notes"),
    }


def _predicted_line_item_record(
    item: BillLineItemEvidence,
    *,
    disposition: str | None = None,
) -> dict[str, Any]:
    record = {
        "amount": item.amount,
        "description": item.description,
        "source": item.source_filename,
        "page": item.page_number,
        "extraction_method": item.extraction_method.value,
        "confidence": item.confidence,
    }
    if disposition is not None:
        record["diagnostic_disposition"] = disposition
    return record


def _sum_predicted(items: list[BillLineItemEvidence]) -> Decimal:
    return sum((item.amount for item in items), start=Decimal("0"))


def _sum_amounts(items: list[dict[str, Any]]) -> Decimal:
    return sum(
        (Decimal(str(item["amount"])) for item in items),
        start=Decimal("0"),
    )
