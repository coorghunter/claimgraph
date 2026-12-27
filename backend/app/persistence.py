import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    and_,
    create_engine,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    sessionmaker,
)
from sqlalchemy.sql.elements import ColumnElement

from app.claims_officer_review import (
    ReviewAuditRecord,
    ReviewAuditQuery,
    ReviewAuditStore,
)
from app.core_decisions import (
    DecisionSubmission,
    DecisionSubmissionStore,
)
from app.evidence.models import EvidenceField
from app.jobs import (
    ClaimJobResult,
    Job,
    JobStore,
    _utcnow,
    validate_job_transition,
)
from app.policy_reasoning import PolicyReasoningResult
from app.rules import RulesVersion
from app.schemas import ClaimEvaluationRequest, JobState


_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")
_RESULT_ADAPTER = TypeAdapter(ClaimJobResult)
_REASONING_ADAPTER = TypeAdapter(tuple[PolicyReasoningResult, ...])
_JOB_STATES = ", ".join(f"'{state.value}'" for state in JobState)


class PersistenceBase(DeclarativeBase):
    pass


class ClaimJobRow(PersistenceBase):
    __tablename__ = "claim_jobs"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_JOB_STATES})",
            name="ck_claim_jobs_status",
        ),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(255), index=True)
    policy_number: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RulesVersion.M6.value,
        server_default=RulesVersion.M6.value,
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(
        _JSON_TYPE,
        nullable=False,
    )
    result_payload: Mapped[dict[str, Any] | None] = mapped_column(
        _JSON_TYPE,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    progress_stage: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="queued",
        server_default="queued",
    )
    progress_completed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    progress_total: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default="5",
    )


class ClaimReviewAuditRow(PersistenceBase):
    __tablename__ = "claim_review_audit"
    __table_args__ = (
        UniqueConstraint("record_id", name="uq_claim_review_audit_record"),
    )

    sequence_id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    record_id: Mapped[str] = mapped_column(
        String(36),
        nullable=False,
    )
    claim_id: Mapped[str] = mapped_column(String(255), index=True)
    reviewer_id: Mapped[str] = mapped_column(String(255), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    automated_recommendation: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    overrides_automated_recommendation: Mapped[bool] = mapped_column(
        nullable=False,
    )
    policy_reasoning_payload: Mapped[list[dict[str, Any]] | None] = mapped_column(
        _JSON_TYPE,
        nullable=True,
    )


class CoreDecisionSubmissionRow(PersistenceBase):
    __tablename__ = "core_decision_submissions"
    __table_args__ = (
        UniqueConstraint(
            "audit_record_id",
            name="uq_core_decision_submissions_audit_record",
        ),
        UniqueConstraint(
            "request_id",
            name="uq_core_decision_submissions_request_id",
        ),
        CheckConstraint(
            "status IN ('queued', 'processing', 'submitted', 'failed', 'blocked')",
            name="ck_core_decision_submissions_status",
        ),
    )

    submission_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    audit_record_id: Mapped[str] = mapped_column(
        String(36),
        nullable=False,
    )
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(255), index=True)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    payable_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2),
        nullable=True,
    )
    remarks: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    reconciliation_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    core_reference_number: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    core_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    core_payable_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    lease_owner: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )


class SQLAlchemyJobStore(JobStore):
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def create(self, job: Job) -> None:
        with self._sessions.begin() as session:
            session.add(
                ClaimJobRow(
                    job_id=job.job_id,
                    claim_id=job.request.claim_id,
                    policy_number=None,
                    status=job.state.value,
                    rules_version=job.rules_version.value,
                    request_payload=job.request.model_dump(mode="json"),
                    result_payload=_json_payload(job.result),
                    created_at=job.created_at,
                    updated_at=job.updated_at,
                    started_at=job.started_at,
                    completed_at=job.completed_at,
                    processing_error=job.processing_error,
                    attempt_count=job.attempt_count,
                    progress_stage=job.progress_stage,
                    progress_completed=job.progress_completed,
                    progress_total=job.progress_total,
                )
            )

    def get(self, job_id: str) -> Job | None:
        with self._sessions() as session:
            row = session.get(ClaimJobRow, job_id)
            return _job_from_row(row) if row is not None else None

    def latest_for_claim(self, claim_id: str) -> Job | None:
        with self._sessions() as session:
            row = session.scalar(
                select(ClaimJobRow)
                .where(ClaimJobRow.claim_id == claim_id)
                .order_by(
                    ClaimJobRow.created_at.desc(),
                    ClaimJobRow.job_id.desc(),
                )
                .limit(1)
            )
            return _job_from_row(row) if row is not None else None

    def list_latest_jobs(
        self,
        claim_ids: set[str] | None = None,
    ) -> tuple[Job, ...]:
        if claim_ids is not None and not claim_ids:
            return ()
        ranked_jobs = (
            select(
                ClaimJobRow.job_id.label("job_id"),
                func.row_number()
                .over(
                    partition_by=ClaimJobRow.claim_id,
                    order_by=(
                        ClaimJobRow.created_at.desc(),
                        ClaimJobRow.job_id.desc(),
                    ),
                )
                .label("job_rank"),
            )
        )
        if claim_ids is not None:
            ranked_jobs = ranked_jobs.where(
                ClaimJobRow.claim_id.in_(claim_ids)
            )
        ranked_subquery = ranked_jobs.subquery()
        with self._sessions() as session:
            rows = session.scalars(
                select(ClaimJobRow)
                .join(
                    ranked_subquery,
                    ranked_subquery.c.job_id == ClaimJobRow.job_id,
                )
                .where(ranked_subquery.c.job_rank == 1)
                .order_by(
                    ClaimJobRow.created_at.desc(),
                    ClaimJobRow.job_id.desc(),
                )
            )
            return tuple(_job_from_row(row) for row in rows)

    def update_state(
        self,
        job_id: str,
        state: JobState,
        error: str | None = None,
    ) -> Job:
        with self._sessions.begin() as session:
            row = session.scalar(
                select(ClaimJobRow)
                .where(ClaimJobRow.job_id == job_id)
                .with_for_update()
            )
            if row is None:
                raise KeyError(job_id)
            current_state = JobState(row.status)
            validate_job_transition(current_state, state)
            now = _utcnow()
            row.status = state.value
            row.updated_at = now
            if state is JobState.PROCESSING:
                row.started_at = now
                row.attempt_count += 1
                row.progress_stage = "processing"
                row.progress_completed = 0
            if state in {JobState.READY, JobState.FAILED}:
                row.completed_at = now
                row.lease_owner = None
                row.lease_token = None
                row.lease_expires_at = None
                if state is JobState.READY:
                    row.progress_stage = "complete"
                    row.progress_completed = row.progress_total
                else:
                    row.progress_stage = "failed"
            if error is not None:
                row.processing_error = error
            session.flush()
            return _job_from_row(row)

    def complete(
        self,
        job_id: str,
        result: ClaimJobResult | None,
    ) -> Job:
        with self._sessions.begin() as session:
            row = session.scalar(
                select(ClaimJobRow)
                .where(ClaimJobRow.job_id == job_id)
                .with_for_update()
            )
            if row is None:
                raise KeyError(job_id)
            validate_job_transition(JobState(row.status), JobState.READY)
            now = _utcnow()
            row.status = JobState.READY.value
            row.updated_at = now
            row.completed_at = now
            row.result_payload = _json_payload(result)
            row.policy_number = (
                _verified_policy_number(result)
                if result is not None
                else None
            )
            row.lease_owner = None
            row.lease_token = None
            row.lease_expires_at = None
            row.progress_stage = "complete"
            row.progress_completed = row.progress_total
            session.flush()
            return _job_from_row(row)

    def claim_for_processing(
        self,
        job_id: str,
        lease_owner: str,
        lease_token: str,
        lease_seconds: float,
    ) -> Job | None:
        with self._sessions.begin() as session:
            now = _database_now(session)
            expired_lease = or_(
                ClaimJobRow.lease_expires_at.is_(None),
                ClaimJobRow.lease_expires_at <= now,
            )
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    or_(
                        ClaimJobRow.status == JobState.QUEUED.value,
                        and_(
                            ClaimJobRow.status == JobState.PROCESSING.value,
                            expired_lease,
                        ),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            current_state = JobState(row.status)
            if current_state is JobState.QUEUED:
                validate_job_transition(
                    current_state,
                    JobState.PROCESSING,
                )
            row.status = JobState.PROCESSING.value
            row.lease_owner = lease_owner
            row.lease_token = lease_token
            row.lease_expires_at = _lease_expiry(
                session,
                lease_seconds,
            )
            row.attempt_count += 1
            row.progress_stage = "processing"
            row.progress_completed = 0
            row.updated_at = now
            if row.started_at is None:
                row.started_at = now
            row.completed_at = None
            session.flush()
            session.refresh(row)
            return _job_from_row(row)

    def renew_processing_lease(
        self,
        job_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool:
        with self._sessions.begin() as session:
            now = _database_now(session)
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    ClaimJobRow.status == JobState.PROCESSING.value,
                    ClaimJobRow.lease_token == lease_token,
                    ClaimJobRow.lease_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return False
            row.lease_expires_at = _lease_expiry(
                session,
                lease_seconds,
            )
            row.updated_at = now
            session.flush()
            return True

    def update_progress(
        self,
        job_id: str,
        lease_token: str,
        stage: str,
        completed: int,
        total: int,
    ) -> Job | None:
        if total < 1 or completed < 0 or completed > total:
            raise ValueError("Invalid job progress values")
        with self._sessions.begin() as session:
            now = _database_now(session)
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    ClaimJobRow.status == JobState.PROCESSING.value,
                    ClaimJobRow.lease_token == lease_token,
                    ClaimJobRow.lease_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return None
            row.progress_stage = stage
            row.progress_completed = completed
            row.progress_total = total
            row.updated_at = now
            session.flush()
            return _job_from_row(row)

    def complete_claimed(
        self,
        job_id: str,
        lease_token: str,
        result: ClaimJobResult,
    ) -> Job | None:
        with self._sessions.begin() as session:
            now = _database_now(session)
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    ClaimJobRow.status == JobState.PROCESSING.value,
                    ClaimJobRow.lease_token == lease_token,
                    ClaimJobRow.lease_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return None
            validate_job_transition(
                JobState(row.status),
                JobState.READY,
            )
            row.status = JobState.READY.value
            row.updated_at = now
            row.completed_at = now
            row.result_payload = _json_payload(result)
            row.policy_number = _verified_policy_number(result)
            row.lease_owner = None
            row.lease_token = None
            row.lease_expires_at = None
            row.progress_stage = "complete"
            row.progress_completed = row.progress_total
            session.flush()
            return _job_from_row(row)

    def fail_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None:
        with self._sessions.begin() as session:
            now = _database_now(session)
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    ClaimJobRow.status == JobState.PROCESSING.value,
                    ClaimJobRow.lease_token == lease_token,
                    ClaimJobRow.lease_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return None
            validate_job_transition(
                JobState(row.status),
                JobState.FAILED,
            )
            row.status = JobState.FAILED.value
            row.updated_at = now
            row.completed_at = now
            row.processing_error = error
            row.lease_owner = None
            row.lease_token = None
            row.lease_expires_at = None
            row.progress_stage = "failed"
            session.flush()
            return _job_from_row(row)

    def retry_claimed(
        self,
        job_id: str,
        lease_token: str,
        error: str,
    ) -> Job | None:
        with self._sessions.begin() as session:
            now = _database_now(session)
            row = session.scalar(
                select(ClaimJobRow)
                .where(
                    ClaimJobRow.job_id == job_id,
                    ClaimJobRow.status == JobState.PROCESSING.value,
                    ClaimJobRow.lease_token == lease_token,
                    ClaimJobRow.lease_expires_at > now,
                )
                .with_for_update()
            )
            if row is None:
                return None
            row.status = JobState.QUEUED.value
            row.updated_at = now
            row.processing_error = error
            row.lease_owner = None
            row.lease_token = None
            row.lease_expires_at = None
            row.completed_at = None
            row.progress_stage = "retrying"
            row.progress_completed = 0
            session.flush()
            return _job_from_row(row)

    def recoverable_job_ids(self) -> list[str]:
        with self._sessions() as session:
            now = _database_now(session)
            return list(
                session.scalars(
                    select(ClaimJobRow.job_id)
                    .where(
                        or_(
                            ClaimJobRow.status == JobState.QUEUED.value,
                            and_(
                                ClaimJobRow.status
                                == JobState.PROCESSING.value,
                                or_(
                                    ClaimJobRow.lease_expires_at.is_(None),
                                    ClaimJobRow.lease_expires_at <= now,
                                ),
                            ),
                        )
                    )
                    .order_by(ClaimJobRow.created_at)
                    .limit(100)
                )
            )


class SQLAlchemyReviewAuditStore(ReviewAuditStore):
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def append(self, record: ReviewAuditRecord) -> None:
        with self._sessions.begin() as session:
            session.add(
                ClaimReviewAuditRow(
                    record_id=record.record_id,
                    claim_id=record.claim_id,
                    reviewer_id=record.reviewer_id,
                    timestamp=record.timestamp,
                    decision=record.decision.value,
                    reason=record.reason,
                    automated_recommendation=(
                        record.automated_recommendation.value
                    ),
                    overrides_automated_recommendation=(
                        record.overrides_automated_recommendation
                    ),
                    policy_reasoning_payload=_reasoning_payload(
                        record.policy_reasoning
                    ),
                )
            )

    def append_with_submission(
        self,
        record: ReviewAuditRecord,
        submission: DecisionSubmission,
    ) -> None:
        now = _utcnow()
        with self._sessions.begin() as session:
            session.add(
                ClaimReviewAuditRow(
                    record_id=record.record_id,
                    claim_id=record.claim_id,
                    reviewer_id=record.reviewer_id,
                    timestamp=record.timestamp,
                    decision=record.decision.value,
                    reason=record.reason,
                    automated_recommendation=(
                        record.automated_recommendation.value
                    ),
                    overrides_automated_recommendation=(
                        record.overrides_automated_recommendation
                    ),
                    policy_reasoning_payload=_reasoning_payload(
                        record.policy_reasoning
                    ),
                )
            )
            session.add(
                CoreDecisionSubmissionRow(
                    submission_id=submission.submission_id,
                    audit_record_id=submission.audit_record_id,
                    request_id=str(submission.request_id),
                    claim_id=submission.claim_id,
                    decision=submission.decision.value,
                    payable_amount=submission.payable_amount,
                    remarks=submission.remarks,
                    status=submission.status,
                    reconciliation_required=(
                        submission.reconciliation_required
                    ),
                    attempts=submission.attempts,
                    core_reference_number=submission.core_reference_number,
                    core_status=submission.core_status,
                    core_payable_amount=submission.core_payable_amount,
                    error_code=submission.error_code,
                    created_at=now,
                    updated_at=now,
                )
            )

    def history(self, claim_id: str) -> tuple[ReviewAuditRecord, ...]:
        with self._sessions() as session:
            rows = session.scalars(
                select(ClaimReviewAuditRow)
                .where(ClaimReviewAuditRow.claim_id == claim_id)
                .order_by(ClaimReviewAuditRow.sequence_id)
            )
            return tuple(_audit_from_row(row) for row in rows)

    def list_events(
        self,
        query: ReviewAuditQuery,
    ) -> tuple[tuple[ReviewAuditRecord, ...], int]:
        conditions: list[ColumnElement[bool]] = []
        if query.search:
            search_term = query.search.casefold()
            conditions.append(
                or_(
                    func.lower(ClaimReviewAuditRow.claim_id).contains(
                        search_term,
                        autoescape=True,
                    ),
                    func.lower(ClaimReviewAuditRow.reviewer_id).contains(
                        search_term,
                        autoescape=True,
                    ),
                )
            )
        if query.claim_id:
            conditions.append(
                func.lower(ClaimReviewAuditRow.claim_id).contains(
                    query.claim_id.casefold(),
                    autoescape=True,
                )
            )
        if query.reviewer_id:
            conditions.append(
                func.lower(ClaimReviewAuditRow.reviewer_id).contains(
                    query.reviewer_id.casefold(),
                    autoescape=True,
                )
            )
        if query.decision is not None:
            conditions.append(
                ClaimReviewAuditRow.decision == query.decision.value
            )
        if query.overrides_only:
            conditions.append(
                ClaimReviewAuditRow.overrides_automated_recommendation.is_(True)
            )
        if query.start_at is not None:
            conditions.append(ClaimReviewAuditRow.timestamp >= query.start_at)
        if query.end_before is not None:
            conditions.append(
                ClaimReviewAuditRow.timestamp < query.end_before
            )

        with self._sessions() as session:
            total = session.scalar(
                select(func.count())
                .select_from(ClaimReviewAuditRow)
                .where(*conditions)
            )
            rows = session.scalars(
                select(ClaimReviewAuditRow)
                .where(*conditions)
                .order_by(
                    ClaimReviewAuditRow.timestamp.desc(),
                    ClaimReviewAuditRow.sequence_id.desc(),
                )
                .offset(query.offset)
                .limit(query.limit)
            )
            return tuple(_audit_from_row(row) for row in rows), int(total or 0)


class SQLAlchemyDecisionSubmissionStore(DecisionSubmissionStore):
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def create(self, submission: DecisionSubmission) -> DecisionSubmission:
        with self._sessions.begin() as session:
            row = session.scalar(
                select(CoreDecisionSubmissionRow).where(
                    CoreDecisionSubmissionRow.audit_record_id
                    == submission.audit_record_id
                )
            )
            if row is not None:
                return _decision_submission_from_row(row)
            now = _utcnow()
            row = CoreDecisionSubmissionRow(
                submission_id=submission.submission_id,
                audit_record_id=submission.audit_record_id,
                request_id=str(submission.request_id),
                claim_id=submission.claim_id,
                decision=submission.decision.value,
                payable_amount=submission.payable_amount,
                remarks=submission.remarks,
                status=submission.status,
                reconciliation_required=submission.reconciliation_required,
                attempts=submission.attempts,
                core_reference_number=submission.core_reference_number,
                core_status=submission.core_status,
                core_payable_amount=submission.core_payable_amount,
                error_code=submission.error_code,
                created_at=submission.created_at or now,
                updated_at=submission.updated_at or now,
            )
            session.add(row)
            session.flush()
            return _decision_submission_from_row(row)

    def get(self, submission_id: str) -> DecisionSubmission | None:
        with self._sessions() as session:
            row = session.get(CoreDecisionSubmissionRow, submission_id)
            return (
                _decision_submission_from_row(row)
                if row is not None
                else None
            )

    def list_for_claim(
        self,
        claim_id: str,
    ) -> tuple[DecisionSubmission, ...]:
        with self._sessions() as session:
            rows = session.scalars(
                select(CoreDecisionSubmissionRow)
                .where(CoreDecisionSubmissionRow.claim_id == claim_id)
                .order_by(
                    CoreDecisionSubmissionRow.created_at,
                    CoreDecisionSubmissionRow.submission_id,
                )
            )
            return tuple(_decision_submission_from_row(row) for row in rows)

    def claim(
        self,
        submission_id: str,
        lease_owner: str,
        lease_seconds: float,
    ) -> DecisionSubmission | None:
        with self._sessions.begin() as session:
            now = _database_now(session)
            expired_lease = or_(
                CoreDecisionSubmissionRow.lease_expires_at.is_(None),
                CoreDecisionSubmissionRow.lease_expires_at <= now,
            )
            row = session.scalar(
                select(CoreDecisionSubmissionRow)
                .where(
                    CoreDecisionSubmissionRow.submission_id == submission_id,
                    or_(
                        CoreDecisionSubmissionRow.status == "queued",
                        and_(
                            CoreDecisionSubmissionRow.status == "processing",
                            expired_lease,
                        ),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            row.status = "processing"
            row.lease_owner = lease_owner
            row.lease_token = str(uuid4())
            row.lease_expires_at = _lease_expiry(session, lease_seconds)
            row.updated_at = now
            session.flush()
            session.refresh(row)
            return _decision_submission_from_row(row)

    def begin_submission(
        self,
        submission_id: str,
        lease_token: str,
    ) -> bool:
        with self._sessions.begin() as session:
            row = self._leased_submission(session, submission_id, lease_token)
            if row is None:
                return False
            row.reconciliation_required = True
            row.attempts += 1
            row.updated_at = _database_now(session)
            return True

    def renew_lease(
        self,
        submission_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool:
        with self._sessions.begin() as session:
            row = self._leased_submission(session, submission_id, lease_token)
            if row is None:
                return False
            row.lease_expires_at = _lease_expiry(session, lease_seconds)
            row.updated_at = _database_now(session)
            return True

    def mark_retry(self, submission_id: str, lease_token: str) -> bool:
        with self._sessions.begin() as session:
            row = self._leased_submission(session, submission_id, lease_token)
            if row is None:
                return False
            _clear_submission_lease(row)
            row.status = "queued"
            row.reconciliation_required = True
            row.updated_at = _database_now(session)
            return True

    def mark_submitted(
        self,
        submission_id: str,
        lease_token: str,
        reference_number: str | None,
        status: str,
        payable_amount: Decimal | None,
    ) -> bool:
        with self._sessions.begin() as session:
            row = self._leased_submission(session, submission_id, lease_token)
            if row is None:
                return False
            _clear_submission_lease(row)
            row.status = "submitted"
            row.reconciliation_required = False
            row.core_reference_number = reference_number
            row.core_status = status
            row.core_payable_amount = payable_amount
            row.updated_at = _database_now(session)
            return True

    def mark_failed(
        self,
        submission_id: str,
        lease_token: str,
        error_code: str,
    ) -> bool:
        with self._sessions.begin() as session:
            row = self._leased_submission(session, submission_id, lease_token)
            if row is None:
                return False
            _clear_submission_lease(row)
            row.status = "failed"
            row.error_code = error_code
            row.updated_at = _database_now(session)
            return True

    def recoverable_ids(self) -> list[str]:
        with self._sessions() as session:
            now = _database_now(session)
            return list(
                session.scalars(
                    select(CoreDecisionSubmissionRow.submission_id)
                    .where(
                        or_(
                            CoreDecisionSubmissionRow.status == "queued",
                            and_(
                                CoreDecisionSubmissionRow.status == "processing",
                                or_(
                                    CoreDecisionSubmissionRow.lease_expires_at.is_(None),
                                    CoreDecisionSubmissionRow.lease_expires_at <= now,
                                ),
                            ),
                        )
                    )
                    .order_by(CoreDecisionSubmissionRow.created_at)
                    .limit(100)
                )
            )

    @staticmethod
    def _leased_submission(
        session: Session,
        submission_id: str,
        lease_token: str,
    ) -> CoreDecisionSubmissionRow | None:
        now = _database_now(session)
        return session.scalar(
            select(CoreDecisionSubmissionRow)
            .where(
                CoreDecisionSubmissionRow.submission_id == submission_id,
                CoreDecisionSubmissionRow.status == "processing",
                CoreDecisionSubmissionRow.lease_token == lease_token,
                CoreDecisionSubmissionRow.lease_expires_at > now,
            )
            .with_for_update()
        )


def create_postgres_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("CLAIMGRAPH_DATABASE_URL must use PostgreSQL")
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    elif url.drivername != "postgresql+psycopg":
        raise ValueError(
            "PostgreSQL persistence requires the psycopg SQLAlchemy driver"
        )
    return create_engine(url, pool_pre_ping=True)


def create_test_schema(engine: Engine) -> None:
    PersistenceBase.metadata.create_all(engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TRIGGER IF NOT EXISTS "
                    "claim_review_audit_no_update "
                    "BEFORE UPDATE ON claim_review_audit "
                    "BEGIN SELECT RAISE(ABORT, "
                    "'claim review audit is append-only'); END"
                )
            )
            connection.execute(
                text(
                    "CREATE TRIGGER IF NOT EXISTS "
                    "claim_review_audit_no_delete "
                    "BEFORE DELETE ON claim_review_audit "
                    "BEGIN SELECT RAISE(ABORT, "
                    "'claim review audit is append-only'); END"
                )
            )


def _lease_expiry(
    session: Session,
    lease_seconds: float,
) -> datetime | ColumnElement[Any]:
    if session.get_bind().dialect.name == "postgresql":
        return func.clock_timestamp() + func.make_interval(
            0,
            0,
            0,
            0,
            0,
            0,
            lease_seconds,
        )
    return _utcnow() + timedelta(seconds=lease_seconds)


def _database_now(session: Session) -> datetime | ColumnElement[Any]:
    if session.get_bind().dialect.name == "postgresql":
        return func.clock_timestamp()
    return _utcnow()


def _json_payload(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    encoded = jsonable_encoder(value)
    if not isinstance(encoded, dict):
        raise TypeError("Persisted job payload must be a JSON object")
    return encoded


def _reasoning_payload(
    results: tuple[PolicyReasoningResult, ...],
) -> list[dict[str, Any]]:
    encoded = jsonable_encoder(results)
    if not isinstance(encoded, list) or not all(
        isinstance(result, dict) for result in encoded
    ):
        raise TypeError("Persisted policy reasoning must be a JSON list")
    return encoded


def _job_from_row(row: ClaimJobRow) -> Job:
    result = (
        _RESULT_ADAPTER.validate_json(json.dumps(row.result_payload))
        if row.result_payload is not None
        else None
    )
    return Job(
        job_id=row.job_id,
        request=ClaimEvaluationRequest.model_validate(row.request_payload),
        state=JobState(row.status),
        result=result,
        rules_version=RulesVersion(row.rules_version),
        created_at=_aware_datetime(row.created_at),
        updated_at=_aware_datetime(row.updated_at),
        started_at=_optional_aware_datetime(row.started_at),
        completed_at=_optional_aware_datetime(row.completed_at),
        processing_error=row.processing_error,
        lease_owner=row.lease_owner,
        lease_token=row.lease_token,
        lease_expires_at=_optional_aware_datetime(row.lease_expires_at),
        attempt_count=row.attempt_count,
        progress_stage=row.progress_stage,
        progress_completed=row.progress_completed,
        progress_total=row.progress_total,
    )


def _verified_policy_number(result: ClaimJobResult) -> str | None:
    evidence = result.evidence
    if EvidenceField.POLICY_NUMBER in evidence.conflicting_fields:
        return None
    candidates = evidence.policy_numbers or ()
    unique_values = {}
    for candidate in candidates:
        normalized = candidate.normalized_value.strip().casefold()
        if normalized:
            unique_values.setdefault(normalized, candidate)
    if len(unique_values) != 1:
        return None
    return next(iter(unique_values.values())).extracted_value


def _audit_from_row(row: ClaimReviewAuditRow) -> ReviewAuditRecord:
    from app.claims_officer_review import OfficerDecision

    return ReviewAuditRecord(
        record_id=row.record_id,
        claim_id=row.claim_id,
        reviewer_id=row.reviewer_id,
        timestamp=_aware_datetime(row.timestamp),
        decision=OfficerDecision(row.decision),
        reason=row.reason,
        automated_recommendation=OfficerDecision(
            row.automated_recommendation
        ),
        overrides_automated_recommendation=(
            row.overrides_automated_recommendation
        ),
        policy_reasoning=(
            _REASONING_ADAPTER.validate_python(
                row.policy_reasoning_payload
            )
            if row.policy_reasoning_payload is not None
            else ()
        ),
    )


def _decision_submission_from_row(
    row: CoreDecisionSubmissionRow,
) -> DecisionSubmission:
    from app.starr_soap import CoreDecision

    return DecisionSubmission(
        submission_id=row.submission_id,
        audit_record_id=row.audit_record_id,
        request_id=UUID(row.request_id),
        claim_id=row.claim_id,
        decision=CoreDecision(row.decision),
        payable_amount=row.payable_amount,
        remarks=row.remarks,
        status=row.status,
        reconciliation_required=row.reconciliation_required,
        attempts=row.attempts,
        core_reference_number=row.core_reference_number,
        core_status=row.core_status,
        core_payable_amount=row.core_payable_amount,
        error_code=row.error_code,
        lease_owner=row.lease_owner,
        lease_token=row.lease_token,
        lease_expires_at=_optional_aware_datetime(row.lease_expires_at),
        created_at=_aware_datetime(row.created_at),
        updated_at=_aware_datetime(row.updated_at),
    )


def _clear_submission_lease(row: CoreDecisionSubmissionRow) -> None:
    row.lease_owner = None
    row.lease_token = None
    row.lease_expires_at = None


def _aware_datetime(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _optional_aware_datetime(value: datetime | None) -> datetime | None:
    return _aware_datetime(value) if value is not None else None
