from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from statistics import mean
from typing import Any, Mapping, Sequence

from app.dataset.models import GoldSetRecord
from app.evidence.models import EvidenceCandidate, EvidenceExtractionResult


_GOLD_FIELD_ATTRIBUTES = {
    "patient_name": ("patient_name", "patient_names"),
    "admission_date": ("admission_date", "admission_dates"),
    "discharge_date": ("discharge_date", "discharge_dates"),
    "diagnosis": ("diagnosis", "diagnoses"),
    "total_billed": ("total_billed", "total_billed"),
}
_ALL_FIELDS = (
    "patient_name",
    "hospital_name",
    "admission_date",
    "discharge_date",
    "diagnosis",
    "total_billed",
    "invoice_number",
)


def field_extraction_metrics(
    references: Sequence[GoldSetRecord],
    predictions: Mapping[str, EvidenceExtractionResult],
) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for field_name in _ALL_FIELDS:
        mapping = _GOLD_FIELD_ATTRIBUTES.get(field_name)
        if mapping is None:
            metrics[field_name] = _unavailable_field_metric(
                "The evaluation-only gold set has no reference field."
            )
            continue

        reference_attribute, prediction_attribute = mapping
        true_positives = 0
        false_positives = 0
        false_negatives = 0
        reference_count = 0
        for reference in references:
            prediction = predictions.get(reference.claim_id)
            if prediction is None:
                raise ValueError(
                    f"Missing prediction for claim {reference.claim_id}"
                )
            expected = getattr(reference, reference_attribute)
            candidates: list[EvidenceCandidate] = (
                getattr(prediction, prediction_attribute) or []
            )
            reference_count += 1
            matches = [
                candidate
                for candidate in candidates
                if _candidate_matches(field_name, expected, candidate)
            ]
            if matches:
                true_positives += 1
                false_positives += len(candidates) - 1
            else:
                false_negatives += 1
                false_positives += len(candidates)

        precision = (
            true_positives / (true_positives + false_positives)
            if true_positives + false_positives
            else None
        )
        recall = (
            true_positives / (true_positives + false_negatives)
            if true_positives + false_negatives
            else None
        )
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision is not None
            and recall is not None
            and precision + recall
            else 0.0
            if precision is not None and recall is not None
            else None
        )
        metrics[field_name] = {
            "status": "scored",
            "reference_count": reference_count,
            "prediction_count": true_positives + false_positives,
            "true_positives": true_positives,
            "false_positives": false_positives,
            "false_negatives": false_negatives,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    return {
        "reference_source": "data/gold_set_20.json",
        "reference_classification": (
            "evaluation_only; independent verification is not stated in the "
            "fixture"
        ),
        "metrics": metrics,
    }


def financial_and_decision_metrics(
    references: Sequence[GoldSetRecord],
    predictions: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    decision_correct = 0
    decision_count = 0
    amount_errors: list[Decimal] = []
    percentage_errors: list[Decimal] = []
    amount_predictions = 0
    percentage_excluded_zero_references = 0
    claim_results: list[dict[str, Any]] = []

    for reference in references:
        if reference.claim_id not in predictions:
            raise ValueError(
                f"Missing prediction for claim {reference.claim_id}"
            )
        prediction = predictions[reference.claim_id]
        predicted_decision = prediction.get("decision")
        decision_match = (
            predicted_decision == reference.decision
            if predicted_decision is not None
            else None
        )
        if decision_match is not None:
            decision_count += 1
            decision_correct += int(decision_match)

        predicted_amount = prediction.get("payable_amount")
        absolute_error: Decimal | None = None
        percentage_error: Decimal | None = None
        if predicted_amount is not None:
            amount_predictions += 1
            absolute_error = abs(
                Decimal(str(predicted_amount))
                - Decimal(reference.payable_amount)
            )
            amount_errors.append(absolute_error)
            if reference.payable_amount:
                percentage_error = (
                    absolute_error
                    / abs(Decimal(reference.payable_amount))
                    * Decimal("100")
                )
                percentage_errors.append(percentage_error)
            else:
                percentage_excluded_zero_references += 1

        claim_results.append(
            {
                "claim_id": reference.claim_id,
                "reference_decision": reference.decision,
                "predicted_decision": predicted_decision,
                "decision_match": decision_match,
                "reference_payable_amount": Decimal(reference.payable_amount),
                "predicted_payable_amount": (
                    Decimal(str(predicted_amount))
                    if predicted_amount is not None
                    else None
                ),
                "payable_amount_absolute_error": absolute_error,
                "payable_amount_percentage_error": percentage_error,
            }
        )

    decision_accuracy = (
        decision_correct / decision_count if decision_count else None
    )
    return {
        "reference_source": "data/gold_set_20.json",
        "reference_classification": (
            "evaluation_only; independent verification is not stated in the "
            "fixture"
        ),
        "decision_accuracy": {
            "status": "scored" if decision_count else "unavailable",
            "correct": decision_correct,
            "evaluated_claims": decision_count,
            "accuracy": decision_accuracy,
            "note": (
                "Predicted decisions reflect the offline deterministic "
                "pipeline with unavailable policy/member lookup."
            ),
        },
        "payable_amount_error": {
            "status": "scored" if amount_predictions else "unavailable",
            "claims_with_valid_predictions": amount_predictions,
            "evaluated_claims": len(amount_errors),
            "mean_absolute_error": (
                _decimal_mean(amount_errors) if amount_errors else None
            ),
            "mean_absolute_percentage_error": (
                _decimal_mean(percentage_errors)
                if percentage_errors
                else None
            ),
            "percentage_error_unit": "percent",
            "percentage_error_excluded_zero_references": (
                percentage_excluded_zero_references
            ),
            "unavailable_reason": (
                None
                if amount_predictions
                else "No deterministic payable amount was produced; "
                "policy/member context is unavailable in this offline run."
            ),
        },
        "claims": claim_results,
    }


def latency_summary(
    per_claim_seconds: Mapping[str, float],
) -> dict[str, Any]:
    values = list(per_claim_seconds.values())
    return {
        "status": "measured" if values else "unavailable",
        "measurement": (
            "Wall-clock time for document processing, extraction, policy "
            "context resolution, and deterministic adjudication."
        ),
        "unit": "seconds",
        "claims_measured": len(values),
        "mean": mean(values) if values else None,
        "median": _median(values),
        "minimum": min(values) if values else None,
        "maximum": max(values) if values else None,
        "per_claim": dict(per_claim_seconds),
    }


def cost_summary(
    provider_usage: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if not provider_usage or provider_usage.get("cost") is None:
        return {
            "status": "unavailable",
            "cost_per_claim": None,
            "currency": None,
            "reason": (
                "Provider usage/cost data was not supplied by the offline "
                "evaluation pipeline."
            ),
        }
    cost = Decimal(str(provider_usage["cost"]))
    claim_count = provider_usage.get("claim_count")
    if not isinstance(claim_count, int) or claim_count <= 0:
        return {
            "status": "unavailable",
            "cost_per_claim": None,
            "currency": provider_usage.get("currency"),
            "reason": "A valid provider-usage claim count was not supplied.",
        }
    return {
        "status": "scored",
        "cost_per_claim": cost / claim_count,
        "currency": provider_usage.get("currency"),
        "reason": None,
    }


def _candidate_matches(
    field_name: str,
    expected: Any,
    candidate: EvidenceCandidate,
) -> bool:
    if field_name == "total_billed":
        try:
            return Decimal(candidate.extracted_value) == Decimal(str(expected))
        except (InvalidOperation, ValueError):
            return False
    expected_text = _normalize(str(expected))
    observed = (
        candidate.normalized_value
        if field_name == "patient_name"
        else _normalize(candidate.extracted_value)
    )
    return expected_text == _normalize(observed)


def _normalize(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def _unavailable_field_metric(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reference_count": 0,
        "prediction_count": None,
        "true_positives": None,
        "false_positives": None,
        "false_negatives": None,
        "precision": None,
        "recall": None,
        "f1": None,
        "reason": reason,
    }


def _decimal_mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, start=Decimal("0")) / len(values)


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2
