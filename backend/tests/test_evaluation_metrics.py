from datetime import date
from decimal import Decimal

from app.dataset.models import GoldSetRecord
from app.document_processing import ExtractionMethod
from app.evaluation.metrics import (
    cost_summary,
    field_extraction_metrics,
    financial_and_decision_metrics,
    latency_summary,
)
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)


def _reference(
    claim_id: str,
    *,
    decision: str = "approve",
    payable_amount: int = 100,
    patient_name: str = "Asha Rao",
) -> GoldSetRecord:
    return GoldSetRecord(
        claim_id=claim_id,
        decision=decision,
        payable_amount=payable_amount,
        reason="Evaluation-only reference",
        policy_clauses=["5.1"],
        patient_name=patient_name,
        admission_date=date(2026, 1, 2),
        discharge_date=date(2026, 1, 4),
        diagnosis="Dengue fever",
        total_billed=150,
    )


def _candidate(
    field: EvidenceField,
    value: str,
    *,
    normalized: str | None = None,
) -> EvidenceCandidate:
    return EvidenceCandidate(
        field_name=field,
        extracted_value=value,
        normalized_value=normalized or value.casefold(),
        original_text=value,
        supporting_text=value,
        source_filename="claim.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )


def _prediction(
    claim_id: str,
    *,
    patient_candidates: list[EvidenceCandidate] | None = None,
    total_candidates: list[EvidenceCandidate] | None = None,
) -> EvidenceExtractionResult:
    return EvidenceExtractionResult(
        claim_id=claim_id,
        patient_names=patient_candidates,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=None,
        total_billed=total_candidates,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )


def test_field_metrics_count_duplicate_candidates_as_false_positives() -> None:
    references = [_reference("CLM001"), _reference("CLM002")]
    predictions = {
        "CLM001": _prediction(
            "CLM001",
            patient_candidates=[
                _candidate(
                    EvidenceField.PATIENT_NAME,
                    "Asha Rao",
                    normalized="asha rao",
                ),
                _candidate(
                    EvidenceField.PATIENT_NAME,
                    "Asha Iyer",
                    normalized="asha iyer",
                ),
            ],
        ),
        "CLM002": _prediction("CLM002"),
    }

    report = field_extraction_metrics(references, predictions)

    patient = report["metrics"]["patient_name"]
    assert patient == {
        "status": "scored",
        "reference_count": 2,
        "prediction_count": 2,
        "true_positives": 1,
        "false_positives": 1,
        "false_negatives": 1,
        "precision": 0.5,
        "recall": 0.5,
        "f1": 0.5,
    }
    assert report["metrics"]["hospital_name"]["status"] == "unavailable"
    assert report["reference_classification"].startswith(
        "evaluation_only;"
    )


def test_financial_and_decision_metrics_exclude_missing_amounts_and_zero_mape(
) -> None:
    references = [
        _reference("CLM001", payable_amount=100, decision="approve"),
        _reference("CLM002", payable_amount=0, decision="reject"),
    ]
    predictions = {
        "CLM001": {"decision": "approve", "payable_amount": 80},
        "CLM002": {"decision": "query", "payable_amount": 5},
    }

    report = financial_and_decision_metrics(references, predictions)

    assert report["decision_accuracy"]["accuracy"] == 0.5
    amount = report["payable_amount_error"]
    assert amount["status"] == "scored"
    assert amount["mean_absolute_error"] == Decimal("12.5")
    assert amount["mean_absolute_percentage_error"] == Decimal("20")
    assert amount["percentage_error_excluded_zero_references"] == 1
    assert report["claims"][0]["payable_amount_absolute_error"] == Decimal(
        "20"
    )
    assert report["claims"][1]["payable_amount_percentage_error"] is None


def test_amount_error_is_unavailable_without_predicted_payables() -> None:
    report = financial_and_decision_metrics(
        [_reference("CLM001")],
        {"CLM001": {"decision": "query", "payable_amount": None}},
    )

    assert report["payable_amount_error"]["status"] == "unavailable"
    assert report["payable_amount_error"]["mean_absolute_error"] is None


def test_latency_summary_and_cost_unavailability_are_explicit() -> None:
    latency = latency_summary(
        {"CLM001": 1.0, "CLM002": 3.0, "CLM003": 2.0}
    )

    assert latency["status"] == "measured"
    assert latency["mean"] == 2.0
    assert latency["median"] == 2.0
    assert cost_summary(None) == {
        "status": "unavailable",
        "cost_per_claim": None,
        "currency": None,
        "reason": (
            "Provider usage/cost data was not supplied by the offline "
            "evaluation pipeline."
        ),
    }


def test_cost_per_claim_is_computed_only_from_supplied_usage() -> None:
    report = cost_summary(
        {"cost": Decimal("0.30"), "claim_count": 3, "currency": "USD"}
    )

    assert report == {
        "status": "scored",
        "cost_per_claim": Decimal("0.10"),
        "currency": "USD",
        "reason": None,
    }
