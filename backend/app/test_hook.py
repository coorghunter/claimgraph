from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from app.adjudication import Decision
from app.evidence.models import EvidenceCandidate
from app.fraud_signals import FraudSignalType
from app.jobs import ClaimJobResult, ClaimJobService
from app.rules import ClaimType
from app.schemas import JobState


DecisionValue = Literal["approve", "partial", "reject", "query"]
FraudFlag = Literal[
    "duplicate_bill",
    "impossible_dates",
    "total_mismatch",
    "name_age_mismatch",
]
ClaimTypeValue = Literal["inpatient", "daycare"]


class TestHookFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_name: str | None
    admission_date: str | None
    discharge_date: str | None
    diagnosis: str | None
    total_billed: int | float | None


class TestHookResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: DecisionValue
    payable_amount: int | float | None
    fields: TestHookFields
    fraud_flags: list[FraudFlag]
    claim_type: ClaimTypeValue


class TestHookStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: JobState
    result: TestHookResult | None


class TestHookSubmissionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status_url: str


test_hook_router = APIRouter()


@test_hook_router.get(
    "/api/eval/claims/{claim_id}/status",
    name="get_test_hook_status",
    response_model=TestHookStatusResponse,
)
def get_test_hook_status(
    claim_id: str,
    http_request: Request,
) -> TestHookStatusResponse:
    service: ClaimJobService = http_request.app.state.job_service
    job = service.latest_for_claim(claim_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Claim job not found",
        )
    return TestHookStatusResponse(
        status=job.state,
        result=(
            _test_hook_result(job.result)
            if job.state is JobState.READY and job.result is not None
            else None
        ),
    )


def test_hook_status_url(claim_id: str) -> str:
    return f"/api/eval/claims/{quote(claim_id, safe='')}/status"


def _test_hook_result(result: ClaimJobResult) -> TestHookResult:
    evidence = result.evidence
    total = _unique_decimal(evidence.total_billed or [])
    decision = result.adjudication.decision
    if decision is Decision.PAYABLE:
        if total is None or result.adjudication.payable_amount is None:
            decision_value: DecisionValue = "query"
        elif result.adjudication.payable_amount == total:
            decision_value = "approve"
        elif result.adjudication.payable_amount == Decimal("0"):
            decision_value = "reject"
        else:
            decision_value = "partial"
    elif decision is Decision.NOT_PAYABLE:
        decision_value = "reject"
    else:
        decision_value = "query"

    fraud_flag_mapping = {
        FraudSignalType.DUPLICATE_DOCUMENT: "duplicate_bill",
        FraudSignalType.DATE_INCONSISTENCY: "impossible_dates",
        FraudSignalType.FINANCIAL_DISCREPANCY: "total_mismatch",
        FraudSignalType.PATIENT_DETAIL_CONFLICT: "name_age_mismatch",
    }
    fraud_flags: list[FraudFlag] = []
    for signal in result.fraud_signals.signals:
        flag = fraud_flag_mapping.get(signal.signal_type)
        if flag is not None and flag not in fraud_flags:
            fraud_flags.append(flag)

    return TestHookResult(
        decision=decision_value,
        payable_amount=_json_number(result.adjudication.payable_amount),
        fields=TestHookFields(
            patient_name=_unique_text(evidence.patient_names or []),
            admission_date=_unique_text(evidence.admission_dates or []),
            discharge_date=_unique_text(evidence.discharge_dates or []),
            diagnosis=_unique_text(evidence.diagnoses or []),
            total_billed=_json_number(total),
        ),
        fraud_flags=fraud_flags,
        claim_type=(
            "daycare"
            if result.claim_type is ClaimType.DAY_CARE
            else "inpatient"
        ),
    )


def _unique_text(candidates: list[EvidenceCandidate]) -> str | None:
    if (
        not candidates
        or len({candidate.normalized_value for candidate in candidates}) != 1
    ):
        return None
    return candidates[0].extracted_value


def _unique_decimal(candidates: list[EvidenceCandidate]) -> Decimal | None:
    if not candidates:
        return None
    try:
        amounts = {Decimal(candidate.extracted_value) for candidate in candidates}
    except (InvalidOperation, ValueError):
        return None
    return next(iter(amounts)) if len(amounts) == 1 else None


def _json_number(value: Decimal | None) -> int | float | None:
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return float(value)
