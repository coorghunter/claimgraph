from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
import logging
from threading import Event, Lock, Thread, current_thread
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.claims_officer_review import ClaimReviewPacket, ReviewAuditRecord
from app.starr_soap import (
    CoreDecision,
    StarrDecisionSubmission,
    StarrDecisionSubmissionResult,
    StarrInvalidRequestError,
    StarrLookupError,
    StarrPolicyNotFoundError,
    StarrClaimStatus,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DecisionSubmission:
    submission_id: str
    audit_record_id: str
    request_id: UUID
    claim_id: str
    decision: CoreDecision
    payable_amount: Decimal | None
    remarks: str
    status: str
    reconciliation_required: bool
    attempts: int
    core_reference_number: str | None = None
    core_status: str | None = None
    core_payable_amount: Decimal | None = None
    error_code: str | None = None
    lease_owner: str | None = None
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DecisionSubmissionStore(Protocol):
    def create(self, submission: DecisionSubmission) -> DecisionSubmission: ...

    def get(self, submission_id: str) -> DecisionSubmission | None: ...

    def list_for_claim(
        self,
        claim_id: str,
    ) -> tuple[DecisionSubmission, ...]: ...

    def claim(
        self,
        submission_id: str,
        lease_owner: str,
        lease_seconds: float,
    ) -> DecisionSubmission | None: ...

    def renew_lease(
        self,
        submission_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool: ...

    def begin_submission(
        self,
        submission_id: str,
        lease_token: str,
    ) -> bool: ...

    def mark_retry(
        self,
        submission_id: str,
        lease_token: str,
    ) -> bool: ...

    def mark_submitted(
        self,
        submission_id: str,
        lease_token: str,
        reference_number: str | None,
        status: str,
        payable_amount: Decimal | None,
    ) -> bool: ...

    def mark_failed(
        self,
        submission_id: str,
        lease_token: str,
        error_code: str,
    ) -> bool: ...

    def recoverable_ids(self) -> list[str]: ...


class CoreDecisionGateway(Protocol):
    def submit_claim_decision(
        self,
        submission: StarrDecisionSubmission,
    ) -> StarrDecisionSubmissionResult: ...

    def get_claim_status(self, claim_id: str) -> StarrClaimStatus: ...


class InMemoryDecisionSubmissionStore:
    def __init__(self) -> None:
        self._submissions: dict[str, DecisionSubmission] = {}
        self._lock = Lock()

    def create(self, submission: DecisionSubmission) -> DecisionSubmission:
        with self._lock:
            existing = next(
                (
                    value
                    for value in self._submissions.values()
                    if value.audit_record_id == submission.audit_record_id
                ),
                None,
            )
            if existing is not None:
                return existing
            now = datetime.now(timezone.utc)
            saved = replace(
                submission,
                created_at=submission.created_at or now,
                updated_at=submission.updated_at or now,
            )
            self._submissions[saved.submission_id] = saved
            return saved

    def get(self, submission_id: str) -> DecisionSubmission | None:
        with self._lock:
            return self._submissions.get(submission_id)

    def list_for_claim(
        self,
        claim_id: str,
    ) -> tuple[DecisionSubmission, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        submission
                        for submission in self._submissions.values()
                        if submission.claim_id == claim_id
                    ),
                    key=lambda submission: (
                        submission.created_at or datetime.min.replace(
                            tzinfo=timezone.utc
                        ),
                        submission.submission_id,
                    ),
                )
            )

    def claim(
        self,
        submission_id: str,
        lease_owner: str,
        lease_seconds: float,
    ) -> DecisionSubmission | None:
        from datetime import timedelta, timezone

        with self._lock:
            current = self._submissions.get(submission_id)
            if current is None or current.status not in {"queued", "processing"}:
                return None
            now = datetime.now(timezone.utc)
            if (
                current.status == "processing"
                and current.lease_expires_at is not None
                and current.lease_expires_at > now
            ):
                return None
            claimed = DecisionSubmission(
                **{
                    **current.__dict__,
                    "status": "processing",
                    "lease_owner": lease_owner,
                    "lease_token": str(uuid4()),
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "updated_at": now,
                }
            )
            self._submissions[submission_id] = claimed
            return claimed

    def renew_lease(
        self,
        submission_id: str,
        lease_token: str,
        lease_seconds: float,
    ) -> bool:
        from datetime import timedelta, timezone

        with self._lock:
            current = self._leased(submission_id, lease_token)
            if current is None:
                return False
            now = datetime.now(timezone.utc)
            self._submissions[submission_id] = replace(
                current,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                updated_at=now,
            )
            return True

    def begin_submission(
        self,
        submission_id: str,
        lease_token: str,
    ) -> bool:
        with self._lock:
            current = self._leased(submission_id, lease_token)
            if current is None:
                return False
            self._submissions[submission_id] = DecisionSubmission(
                **{
                    **current.__dict__,
                    "reconciliation_required": True,
                    "attempts": current.attempts + 1,
                    "updated_at": datetime.now(timezone.utc),
                }
            )
            return True

    def mark_retry(
        self,
        submission_id: str,
        lease_token: str,
    ) -> bool:
        with self._lock:
            current = self._leased(submission_id, lease_token)
            if current is None:
                return False
            self._submissions[submission_id] = _clear_lease(
                current,
                status="queued",
                reconciliation_required=True,
                updated_at=datetime.now(timezone.utc),
            )
            return True

    def mark_submitted(
        self,
        submission_id: str,
        lease_token: str,
        reference_number: str | None,
        status: str,
        payable_amount: Decimal | None,
    ) -> bool:
        with self._lock:
            current = self._leased(submission_id, lease_token)
            if current is None:
                return False
            self._submissions[submission_id] = _clear_lease(
                current,
                status="submitted",
                core_reference_number=reference_number,
                core_status=status,
                core_payable_amount=payable_amount,
                reconciliation_required=False,
                updated_at=datetime.now(timezone.utc),
            )
            return True

    def mark_failed(
        self,
        submission_id: str,
        lease_token: str,
        error_code: str,
    ) -> bool:
        with self._lock:
            current = self._leased(submission_id, lease_token)
            if current is None:
                return False
            self._submissions[submission_id] = _clear_lease(
                current,
                status="failed",
                error_code=error_code,
                updated_at=datetime.now(timezone.utc),
            )
            return True

    def recoverable_ids(self) -> list[str]:
        with self._lock:
            now = datetime.now().astimezone()
            return [
                item.submission_id
                for item in self._submissions.values()
                if item.status == "queued"
                or (
                    item.status == "processing"
                    and (
                        item.lease_expires_at is None
                        or item.lease_expires_at <= now
                    )
                )
            ]

    def _leased(
        self,
        submission_id: str,
        lease_token: str,
    ) -> DecisionSubmission | None:
        current = self._submissions.get(submission_id)
        if (
            current is None
            or current.status != "processing"
            or current.lease_token != lease_token
            or current.lease_expires_at is None
            or current.lease_expires_at <= datetime.now().astimezone()
        ):
            return None
        return current


class CoreDecisionSubmissionService:
    def __init__(
        self,
        store: DecisionSubmissionStore,
        soap_client: CoreDecisionGateway,
        lease_seconds: float = 30.0,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero")
        self._store = store
        self._soap_client = soap_client
        self._lease_seconds = lease_seconds
        self._lease_owner = str(uuid4())

    def enqueue(
        self,
        packet: ClaimReviewPacket,
        audit_record: ReviewAuditRecord,
    ) -> DecisionSubmission:
        return self.persist(self.prepare(packet, audit_record))

    def prepare(
        self,
        packet: ClaimReviewPacket,
        audit_record: ReviewAuditRecord,
    ) -> DecisionSubmission:
        if (
            audit_record.claim_id != packet.claim_id
            or not audit_record.reviewer_id.strip()
            or audit_record.overrides_automated_recommendation
            != (
                audit_record.decision
                is not packet.automated_recommendation
            )
        ):
            raise ValueError("Decision is not a finalized authorized review")

        decision = CoreDecision(audit_record.decision.value.upper())
        payable_amount = packet.adjudication.payable_amount
        error_code = None
        status = "queued"
        if decision in {CoreDecision.APPROVE, CoreDecision.PARTIAL}:
            if payable_amount is None:
                status = "blocked"
                error_code = "PAYABLE_AMOUNT_UNAVAILABLE"
        elif decision is CoreDecision.REJECT:
            payable_amount = Decimal("0")

        return DecisionSubmission(
            submission_id=str(uuid4()),
            audit_record_id=audit_record.record_id,
            request_id=uuid4(),
            claim_id=packet.claim_id,
            decision=decision,
            payable_amount=payable_amount,
            remarks=audit_record.reason or "",
            status=status,
            reconciliation_required=False,
            attempts=0,
            error_code=error_code,
        )

    def persist(
        self,
        submission: DecisionSubmission,
    ) -> DecisionSubmission:
        return self._store.create(submission)

    def process(
        self,
        submission_id: str,
        cancellation_event: Event | None = None,
    ) -> None:
        submission = self._store.claim(
            submission_id,
            self._lease_owner,
            self._lease_seconds,
        )
        if submission is None or submission.lease_token is None:
            return
        heartbeat = _DecisionSubmissionHeartbeat(
            self._store,
            submission.submission_id,
            submission.lease_token,
            self._lease_seconds,
            cancellation_event,
        )
        with heartbeat:
            if not heartbeat.lease_is_valid:
                return
            self._process_claimed_submission(
                submission,
                cancellation_event,
            )

    def _process_claimed_submission(
        self,
        submission: DecisionSubmission,
        cancellation_event: Event | None,
    ) -> None:
        submission_id = submission.submission_id
        lease_token = submission.lease_token
        if lease_token is None:
            return
        if submission.reconciliation_required:
            try:
                remote = self._soap_client.get_claim_status(
                    submission.claim_id
                )
            except (StarrPolicyNotFoundError, StarrInvalidRequestError):
                if _is_cancelled(cancellation_event):
                    return
                self._store.mark_failed(
                    submission_id,
                    lease_token,
                    "RECONCILIATION_REJECTED",
                )
                return
            except StarrLookupError:
                if _is_cancelled(cancellation_event):
                    return
                self._store.mark_retry(submission_id, lease_token)
                return
            if _is_cancelled(cancellation_event):
                return
            if remote.reference_number:
                self._store.mark_submitted(
                    submission_id,
                    lease_token,
                    remote.reference_number,
                    remote.status,
                    remote.payable_amount,
                )
                return

        if _is_cancelled(cancellation_event):
            return
        if not self._store.begin_submission(submission_id, lease_token):
            return
        request = StarrDecisionSubmission(
            claim_id=submission.claim_id,
            decision=submission.decision,
            payable_amount=submission.payable_amount,
            remarks=submission.remarks,
            request_id=submission.request_id,
        )
        try:
            result = self._soap_client.submit_claim_decision(request)
        except (StarrPolicyNotFoundError, StarrInvalidRequestError):
            if _is_cancelled(cancellation_event):
                return
            self._store.mark_failed(
                submission_id,
                lease_token,
                "CORE_REJECTED_REQUEST",
            )
        except StarrLookupError:
            if _is_cancelled(cancellation_event):
                return
            self._store.mark_retry(submission_id, lease_token)
        else:
            if _is_cancelled(cancellation_event):
                return
            if result.reference_number:
                self._store.mark_submitted(
                    submission_id,
                    lease_token,
                    result.reference_number,
                    result.status,
                    None,
                )
            else:
                self._store.mark_retry(submission_id, lease_token)

    def get(self, submission_id: str) -> DecisionSubmission | None:
        return self._store.get(submission_id)

    def list_for_claim(
        self,
        claim_id: str,
    ) -> tuple[DecisionSubmission, ...]:
        return self._store.list_for_claim(claim_id)

    def recoverable_ids(self) -> list[str]:
        return self._store.recoverable_ids()


class _DecisionSubmissionHeartbeat:
    def __init__(
        self,
        store: DecisionSubmissionStore,
        submission_id: str,
        lease_token: str,
        lease_seconds: float,
        cancellation_event: Event | None,
    ) -> None:
        self._store = store
        self._submission_id = submission_id
        self._lease_token = lease_token
        self._lease_seconds = lease_seconds
        self._cancellation_event = cancellation_event
        self._stop = Event()
        self._lease_lost = Event()
        self._started = False
        self._lifecycle_lock = Lock()
        self._thread = Thread(
            target=self._renew_loop,
            name=f"core-decision-lease-{submission_id[:8]}",
            daemon=True,
        )

    @property
    def lease_is_valid(self) -> bool:
        return (
            not self._lease_lost.is_set()
            and not _is_cancelled(self._cancellation_event)
        )

    def __enter__(self) -> _DecisionSubmissionHeartbeat:
        with self._lifecycle_lock:
            if not self._stop.is_set():
                self._thread.start()
                self._started = True
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        with self._lifecycle_lock:
            if self._started and self._thread is not current_thread():
                self._thread.join()

    def _renew_loop(self) -> None:
        wait_seconds = min(0.5, max(0.01, self._lease_seconds / 3))
        while not self._stop.wait(wait_seconds):
            if _is_cancelled(self._cancellation_event):
                return
            try:
                renewed = self._store.renew_lease(
                    self._submission_id,
                    self._lease_token,
                    self._lease_seconds,
                )
            except SQLAlchemyError as exc:
                self._lease_lost.set()
                logger.error(
                    "Core decision lease renewal failed; error_type=%s",
                    type(exc).__name__,
                )
                return
            if not renewed:
                self._lease_lost.set()
                return


def _is_cancelled(event: Event | None) -> bool:
    return event is not None and event.is_set()


def _clear_lease(
    current: DecisionSubmission,
    **updates: object,
) -> DecisionSubmission:
    return DecisionSubmission(
        **{
            **current.__dict__,
            "lease_owner": None,
            "lease_token": None,
            "lease_expires_at": None,
            **updates,
        }
    )
