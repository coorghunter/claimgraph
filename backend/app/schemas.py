from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, StrictStr, field_validator

from app.claims_officer_review import OfficerDecision
from app.document_processing.models import PageClassification
from app.evidence.models import EvidenceExtractionResult
from app.fraud_signals import FraudSignalReport
from app.rules import ClaimType


class JobState(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class ReviewQueueStatus(str, Enum):
    AWAITING_REVIEW = "awaiting_review"
    REVIEWED = "reviewed"
    QUEUED = "queued"
    PROCESSING = "processing"
    FAILED = "failed"


class ClaimEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    claim_id: str
    policy_number: str | None = None
    files: list[str]
    network: bool | None


class ClaimSubmissionResponse(BaseModel):
    job_id: str
    status: JobState
    status_url: str


class ClaimStatusResponse(BaseModel):
    job_id: str
    status: JobState
    evidence: EvidenceExtractionResult | None = None
    fraud_signals: FraudSignalReport | None = None
    claim_type: ClaimType | None = None
    page_classifications: tuple[PageClassification, ...] = ()
    processing_error: str | None = None
    attempt_count: int = 0
    progress_stage: str = "queued"
    progress_completed: int = 0
    progress_total: int = 5


class OfficerDecisionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: StrictStr
    decision: OfficerDecision
    reason: StrictStr | None = None

    @field_validator("claim_id")
    @classmethod
    def require_nonblank_identity(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Field must not be blank")
        return normalized


class CoreDecisionSubmissionStatusResponse(BaseModel):
    submission_id: str
    status: str
    attempt_count: int
    core_reference_number: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class ClaimsQueueItem(BaseModel):
    job_id: str
    claim_id: str
    patient_name: str | None = None
    hospital_name: str | None = None
    policy_number: str | None = None
    admission_date: str | None = None
    status: JobState
    assigned_officers: list[str]


class ClaimsQueueResponse(BaseModel):
    items: list[ClaimsQueueItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class ReviewQueueItem(BaseModel):
    job_id: str
    claim_id: str
    patient_name: str | None = None
    hospital_name: str | None = None
    review_status: ReviewQueueStatus
    assigned_officers: list[str]
    submitted_at: datetime


class ReviewQueueResponse(BaseModel):
    items: list[ReviewQueueItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class AnalyticsFraudSignalCount(BaseModel):
    signal_type: str
    count: int
    severity_counts: dict[str, int]


class AnalyticsReviewReasonCount(BaseModel):
    reason: str
    claim_count: int


class ClaimsAnalyticsResponse(BaseModel):
    start_date: date | None
    end_date: date | None
    product: str | None
    product_options: list[str]
    total_claims: int
    unclassified_product_claims: int
    pending_reviews: int
    decision_breakdown: dict[str, int]
    processing_turnaround_seconds: float | None
    processing_turnaround_sample_size: int
    queue_aging: dict[str, int]
    fraud_claim_count: int
    fraud_signal_count: int
    fraud_signal_breakdown: list[AnalyticsFraudSignalCount]
    review_signal_claim_count: int
    review_signal_breakdown: list[AnalyticsReviewReasonCount]


class GlobalAuditEvent(BaseModel):
    record_id: str
    claim_id: str
    reviewer_id: str
    timestamp: datetime
    decision: OfficerDecision
    reason: str | None
    automated_recommendation: OfficerDecision
    overrides_automated_recommendation: bool


class GlobalAuditResponse(BaseModel):
    items: list[GlobalAuditEvent]
    total: int
    page: int
    page_size: int
    total_pages: int
