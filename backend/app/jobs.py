from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Protocol
from uuid import uuid4

from app.claim_adjudication import ClaimAdjudicationOutcome
from app.document_processing.models import PageClassification
from app.evidence.models import EvidenceExtractionResult
from app.fraud_signals import FraudSignalReport
from app.policy_reasoning import PolicyReasoningResult
from app.rules import ClaimType, RulesVersion
from app.schemas import ClaimEvaluationRequest, JobState


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ClaimJobResult:
    evidence: EvidenceExtractionResult
    fraud_signals: FraudSignalReport
    adjudication: ClaimAdjudicationOutcome
    policy_reasoning: tuple[PolicyReasoningResult, ...] = ()
    claim_type: ClaimType = ClaimType.UNKNOWN
    unresolved_reasons: tuple[str, ...] = ()
    page_classifications: tuple[PageClassification, ...] = ()


@dataclass(frozen=True)
class Job:
    job_id: str
    request: ClaimEvaluationRequest
    state: JobState
    result: ClaimJobResult | None = None
    rules_version: RulesVersion = RulesVersion.UNRESOLVED
    created_at: datetime = dataclass_field(default_factory=_utcnow)
    updated_at: datetime = dataclass_field(default_factory=_utcnow)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    processing_error: str | None = None
    lease_owner: str | None = None
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    attempt_count: int = 0
    progress_stage: str = "queued"
    progress_completed: int = 0
    progress_total: int = 5


class JobStore(Protocol):
    def create(self, job: Job) -> None: ...

    def get(self, job_id: str) -> Job | None: ...

    def latest_for_claim(self, claim_id: str) -> Job | None: ...

    def list_latest_jobs(
        self,
        claim_ids: set[str] | None = None,
    ) -> tuple[Job, ...]: ...

    def update_state(
        self,
        job_id: str,
        state: JobState,
        error: str | None = None,
    ) -> Job: ...

    def complete(
        self,
        job_id: str,
        result: ClaimJobResult | None,
    ) -> Job: ...

    def claim_for_processing(
        self,
        job_id: str,
        lease_owner: str,
        lease_token: str,
        lease_seconds: float,
    ) -> Job | None: ...

    def renew_processing_lease(
        self,
        job_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool: ...

    def update_progress(
        self,
        job_id: str,
        lease_token: str,
        stage: str,
        completed: int,
        total: int,
    ) -> Job | None: ...

    def complete_claimed(
        self,
        job_id: str,
        lease_token: str,
        result: ClaimJobResult,
    ) -> Job | None: ...

    def fail_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None: ...

    def retry_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None: ...

    def recoverable_job_ids(self) -> list[str]: ...


class JobQueue(Protocol):
    def enqueue(self, job_id: str, request: ClaimEvaluationRequest) -> None: ...

    def dequeue(self, job_id: str) -> ClaimEvaluationRequest | None: ...


class JobQueueError(Exception):
    """Raised when a job cannot be added to the processing queue."""


class JobSubmissionClosed(Exception):
    """Raised when the application is no longer accepting claim jobs."""


class InMemoryJobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = Lock()

    def create(self, job: Job) -> None:
        with self._lock:
            if job.job_id in self._jobs:
                raise ValueError(f"Duplicate job {job.job_id}")
            self._jobs[job.job_id] = job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def latest_for_claim(self, claim_id: str) -> Job | None:
        with self._lock:
            matches = (
                job
                for job in self._jobs.values()
                if job.request.claim_id == claim_id
            )
            return max(
                matches,
                key=lambda job: (job.created_at, job.job_id),
                default=None,
            )

    def list_latest_jobs(
        self,
        claim_ids: set[str] | None = None,
    ) -> tuple[Job, ...]:
        if claim_ids is not None and not claim_ids:
            return ()
        with self._lock:
            latest: dict[str, Job] = {}
            for job in self._jobs.values():
                claim_id = job.request.claim_id
                if claim_ids is not None and claim_id not in claim_ids:
                    continue
                previous = latest.get(claim_id)
                if previous is None or (
                    job.created_at,
                    job.job_id,
                ) > (
                    previous.created_at,
                    previous.job_id,
                ):
                    latest[claim_id] = job
            return tuple(
                sorted(
                    latest.values(),
                    key=lambda job: (job.created_at, job.job_id),
                    reverse=True,
                )
            )

    def update_state(
        self,
        job_id: str,
        state: JobState,
        error: str | None = None,
    ) -> Job:
        with self._lock:
            current = self._jobs.get(job_id)
            if current is None:
                raise KeyError(job_id)
            validate_job_transition(current.state, state)
            now = _utcnow()
            updated = Job(
                job_id=current.job_id,
                request=current.request,
                state=state,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=(
                    now
                    if state is JobState.PROCESSING
                    else current.started_at
                ),
                completed_at=(
                    now
                    if state in {JobState.READY, JobState.FAILED}
                    else current.completed_at
                ),
                processing_error=error or current.processing_error,
                lease_owner=(
                    None
                    if state in {JobState.READY, JobState.FAILED}
                    else current.lease_owner
                ),
                lease_token=(
                    None
                    if state in {JobState.READY, JobState.FAILED}
                    else current.lease_token
                ),
                lease_expires_at=(
                    None
                    if state in {JobState.READY, JobState.FAILED}
                    else current.lease_expires_at
                ),
                attempt_count=(
                    current.attempt_count + 1
                    if state is JobState.PROCESSING
                    else current.attempt_count
                ),
                progress_stage=(
                    "failed"
                    if state is JobState.FAILED
                    else "processing"
                    if state is JobState.PROCESSING
                    else current.progress_stage
                ),
                progress_completed=(
                    0
                    if state is JobState.PROCESSING
                    else current.progress_completed
                ),
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = updated
            return updated

    def complete(
        self,
        job_id: str,
        result: ClaimJobResult | None,
    ) -> Job:
        with self._lock:
            current = self._jobs.get(job_id)
            if current is None:
                raise KeyError(job_id)
            validate_job_transition(current.state, JobState.READY)
            now = _utcnow()
            updated = Job(
                job_id=current.job_id,
                request=current.request,
                state=JobState.READY,
                result=result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=current.started_at,
                completed_at=now,
                processing_error=current.processing_error,
                lease_owner=None,
                lease_token=None,
                lease_expires_at=None,
                attempt_count=current.attempt_count,
                progress_stage="complete",
                progress_completed=current.progress_total,
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = updated
            return updated

    def claim_for_processing(
        self,
        job_id: str,
        lease_owner: str,
        lease_token: str,
        lease_seconds: float,
    ) -> Job | None:
        with self._lock:
            current = self._jobs.get(job_id)
            if current is None:
                raise KeyError(job_id)
            now = _utcnow()
            eligible = current.state is JobState.QUEUED or (
                current.state is JobState.PROCESSING
                and (
                    current.lease_expires_at is None
                    or current.lease_expires_at <= now
                )
            )
            if not eligible:
                return None
            if current.state is JobState.QUEUED:
                validate_job_transition(current.state, JobState.PROCESSING)
            claimed = Job(
                job_id=current.job_id,
                request=current.request,
                state=JobState.PROCESSING,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=current.started_at or now,
                completed_at=None,
                processing_error=current.processing_error,
                lease_owner=lease_owner,
                lease_token=lease_token,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                attempt_count=current.attempt_count + 1,
                progress_stage="processing",
                progress_completed=0,
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = claimed
            return claimed

    def renew_processing_lease(
        self,
        job_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool:
        with self._lock:
            current = self._jobs.get(job_id)
            now = _utcnow()
            if (
                current is None
                or current.state is not JobState.PROCESSING
                or current.lease_token != lease_token
                or current.lease_expires_at is None
                or current.lease_expires_at <= now
            ):
                return False
            self._jobs[job_id] = Job(
                job_id=current.job_id,
                request=current.request,
                state=current.state,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=current.started_at,
                completed_at=current.completed_at,
                processing_error=current.processing_error,
                lease_owner=current.lease_owner,
                lease_token=current.lease_token,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                attempt_count=current.attempt_count,
                progress_stage=current.progress_stage,
                progress_completed=current.progress_completed,
                progress_total=current.progress_total,
            )
            return True

    def update_progress(
        self,
        job_id: str,
        lease_token: str,
        stage: str,
        completed: int,
        total: int,
    ) -> Job | None:
        _validate_progress(completed, total)
        with self._lock:
            current = self._owned_unexpired_job(job_id, lease_token)
            if current is None:
                return None
            updated = Job(
                job_id=current.job_id,
                request=current.request,
                state=current.state,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=_utcnow(),
                started_at=current.started_at,
                completed_at=current.completed_at,
                processing_error=current.processing_error,
                lease_owner=current.lease_owner,
                lease_token=current.lease_token,
                lease_expires_at=current.lease_expires_at,
                attempt_count=current.attempt_count,
                progress_stage=stage,
                progress_completed=completed,
                progress_total=total,
            )
            self._jobs[job_id] = updated
            return updated

    def complete_claimed(
        self,
        job_id: str,
        lease_token: str,
        result: ClaimJobResult,
    ) -> Job | None:
        with self._lock:
            current = self._owned_unexpired_job(job_id, lease_token)
            if current is None:
                return None
            validate_job_transition(current.state, JobState.READY)
            now = _utcnow()
            completed = Job(
                job_id=current.job_id,
                request=current.request,
                state=JobState.READY,
                result=result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=current.started_at,
                completed_at=now,
                processing_error=current.processing_error,
                attempt_count=current.attempt_count,
                progress_stage="complete",
                progress_completed=current.progress_total,
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = completed
            return completed

    def fail_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None:
        with self._lock:
            current = self._owned_unexpired_job(job_id, lease_token)
            if current is None:
                return None
            validate_job_transition(current.state, JobState.FAILED)
            now = _utcnow()
            failed = Job(
                job_id=current.job_id,
                request=current.request,
                state=JobState.FAILED,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=now,
                started_at=current.started_at,
                completed_at=now,
                processing_error=error,
                attempt_count=current.attempt_count,
                progress_stage="failed",
                progress_completed=current.progress_completed,
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = failed
            return failed

    def retry_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None:
        with self._lock:
            current = self._owned_unexpired_job(job_id, lease_token)
            if current is None:
                return None
            queued = Job(
                job_id=current.job_id,
                request=current.request,
                state=JobState.QUEUED,
                result=current.result,
                rules_version=current.rules_version,
                created_at=current.created_at,
                updated_at=_utcnow(),
                started_at=current.started_at,
                processing_error=error,
                attempt_count=current.attempt_count,
                progress_stage="retrying",
                progress_completed=0,
                progress_total=current.progress_total,
            )
            self._jobs[job_id] = queued
            return queued

    def recoverable_job_ids(self) -> list[str]:
        with self._lock:
            now = _utcnow()
            return [
                job.job_id
                for job in self._jobs.values()
                if job.state is JobState.QUEUED
                or (
                    job.state is JobState.PROCESSING
                    and (
                        job.lease_expires_at is None
                        or job.lease_expires_at <= now
                    )
                )
            ]

    def _owned_unexpired_job(
        self,
        job_id: str,
        lease_token: str,
    ) -> Job | None:
        current = self._jobs.get(job_id)
        if (
            current is None
            or current.state is not JobState.PROCESSING
            or current.lease_token != lease_token
            or current.lease_expires_at is None
            or current.lease_expires_at <= _utcnow()
        ):
            return None
        return current


class InMemoryJobQueue:
    def __init__(self) -> None:
        self._pending: list[tuple[str, ClaimEvaluationRequest]] = []
        self._lock = Lock()

    def enqueue(self, job_id: str, request: ClaimEvaluationRequest) -> None:
        with self._lock:
            self._pending.append((job_id, request))

    def dequeue(self, job_id: str) -> ClaimEvaluationRequest | None:
        with self._lock:
            for index, (pending_id, request) in enumerate(self._pending):
                if pending_id == job_id:
                    del self._pending[index]
                    return request
        return None


class ClaimJobService:
    def __init__(self, store: JobStore, queue: JobQueue) -> None:
        self._store = store
        self._queue = queue
        self._submission_lock = Lock()
        self._accepting_submissions = True

    def submit(
        self,
        request: ClaimEvaluationRequest,
        rules_version: RulesVersion = RulesVersion.UNRESOLVED,
        job_id: str | None = None,
        progress_stage: str = "queued",
        progress_completed: int = 0,
        progress_total: int = 5,
    ) -> Job:
        _validate_progress(progress_completed, progress_total)
        with self._submission_lock:
            if not self._accepting_submissions:
                raise JobSubmissionClosed(
                    "Claim job submission is closed"
                )
            job = Job(
                job_id=job_id or str(uuid4()),
                request=request,
                state=JobState.QUEUED,
                rules_version=rules_version,
                progress_stage=progress_stage,
                progress_completed=progress_completed,
                progress_total=progress_total,
            )
            self._store.create(job)
            try:
                self._queue.enqueue(job.job_id, request)
            except JobQueueError as exc:
                self._store.update_state(
                    job.job_id,
                    JobState.FAILED,
                    error=type(exc).__name__,
                )
                raise
        return job

    def ensure_accepting_submissions(self) -> None:
        with self._submission_lock:
            if not self._accepting_submissions:
                raise JobSubmissionClosed(
                    "Claim job submission is closed"
                )

    def stop_accepting_submissions(self) -> None:
        with self._submission_lock:
            self._accepting_submissions = False

    def get(self, job_id: str) -> Job | None:
        return self._store.get(job_id)

    def latest_for_claim(self, claim_id: str) -> Job | None:
        return self._store.latest_for_claim(claim_id)

    def list_latest_jobs(
        self,
        claim_ids: set[str] | None = None,
    ) -> tuple[Job, ...]:
        return self._store.list_latest_jobs(claim_ids)

    def mark_processing(self, job_id: str) -> Job:
        return self._store.update_state(job_id, JobState.PROCESSING)

    def mark_ready(
        self,
        job_id: str,
        result: ClaimJobResult | None = None,
    ) -> Job:
        return self._store.complete(job_id, result)

    def mark_failed(
        self,
        job_id: str,
        processing_error: str | None = None,
    ) -> Job:
        return self._store.update_state(
            job_id,
            JobState.FAILED,
            error=processing_error,
        )

    def claim_for_processing(
        self,
        job_id: str,
        lease_owner: str,
        lease_seconds: float,
    ) -> Job | None:
        return self._store.claim_for_processing(
            job_id,
            lease_owner,
            str(uuid4()),
            lease_seconds,
        )

    def renew_processing_lease(
        self,
        job_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool:
        return self._store.renew_processing_lease(
            job_id,
            lease_token,
            lease_seconds,
        )

    def update_progress(
        self,
        job_id: str,
        lease_token: str,
        stage: str,
        completed: int,
        total: int,
    ) -> Job | None:
        return self._store.update_progress(
            job_id,
            lease_token,
            stage,
            completed,
            total,
        )

    def mark_claimed_ready(
        self,
        job_id: str,
        lease_token: str,
        result: ClaimJobResult,
    ) -> Job | None:
        return self._store.complete_claimed(job_id, lease_token, result)

    def mark_claimed_failed(
        self,
        job_id: str,
        lease_token: str,
        processing_error: str,
    ) -> Job | None:
        return self._store.fail_claimed(
            job_id,
            lease_token,
            processing_error,
        )

    def retry_claimed(
        self,
        job_id: str,
        lease_token: str,
        processing_error: str,
    ) -> Job | None:
        return self._store.retry_claimed(
            job_id,
            lease_token,
            processing_error,
        )

    def recoverable_job_ids(self) -> list[str]:
        return self._store.recoverable_job_ids()


def validate_job_transition(current: JobState, next_state: JobState) -> None:
    allowed = {
        JobState.QUEUED: {JobState.PROCESSING, JobState.FAILED},
        JobState.PROCESSING: {JobState.READY, JobState.FAILED},
        JobState.READY: set(),
        JobState.FAILED: set(),
    }
    if next_state not in allowed[current]:
        raise ValueError(f"Invalid job state transition: {current} -> {next_state}")


def _validate_progress(completed: int, total: int) -> None:
    if total < 1 or completed < 0 or completed > total:
        raise ValueError("Invalid job progress values")
