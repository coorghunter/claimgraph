from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from app.adjudication import PolicyProduct
from app.claims_officer_review import (
    ClaimsOfficerReviewService,
    OfficerDecision,
)
from app.jobs import Job
from app.schemas import (
    AnalyticsFraudSignalCount,
    AnalyticsReviewReasonCount,
    ClaimsAnalyticsResponse,
    JobState,
)


_QUEUE_AGE_BUCKETS = (
    "under_24_hours",
    "one_to_three_days",
    "over_3_days",
    "unclassified",
)


def aggregate_claim_analytics(
    jobs: Iterable[Job],
    review_service: ClaimsOfficerReviewService,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    product: PolicyProduct | None = None,
    now: datetime | None = None,
) -> ClaimsAnalyticsResponse:
    current_time = _as_utc(now or datetime.now(timezone.utc))
    scoped_jobs = [
        job
        for job in jobs
        if _is_in_date_range(job.created_at, start_date, end_date)
        and (product is None or _product_for(job) is product)
    ]

    decisions = {decision.value: 0 for decision in OfficerDecision}
    queue_aging = {bucket: 0 for bucket in _QUEUE_AGE_BUCKETS}
    fraud_counts: Counter[str] = Counter()
    fraud_severity_counts: dict[str, Counter[str]] = defaultdict(Counter)
    review_reason_claim_counts: Counter[str] = Counter()
    completed_durations: list[float] = []
    pending_reviews = 0
    fraud_claim_count = 0
    review_signal_claim_count = 0
    unclassified_product_claims = 0

    for job in scoped_jobs:
        claim_product = _product_for(job)
        if product is None and claim_product is None:
            unclassified_product_claims += 1

        history = review_service.history(job.request.claim_id)
        current_job_decisions = [
            record
            for record in history
            if _as_utc(record.timestamp) >= _as_utc(job.created_at)
        ]
        for record in current_job_decisions:
            decisions[record.decision.value] += 1

        is_reviewed = bool(current_job_decisions)
        if job.state is JobState.READY and not is_reviewed:
            pending_reviews += 1
            age = current_time - _as_utc(job.created_at)
            _increment_queue_age(queue_aging, age)

        if (
            job.state is JobState.READY
            and job.completed_at is not None
        ):
            duration = (
                _as_utc(job.completed_at) - _as_utc(job.created_at)
            ).total_seconds()
            if duration >= 0:
                completed_durations.append(duration)

        if job.result is None:
            continue

        signals = job.result.fraud_signals.signals
        if signals:
            fraud_claim_count += 1
        for signal in signals:
            signal_type = signal.signal_type.value
            severity = signal.severity.value
            fraud_counts[signal_type] += 1
            fraud_severity_counts[signal_type][severity] += 1

        reasons = set(job.result.unresolved_reasons)
        reasons.update(job.result.adjudication.review_reasons)
        if reasons:
            review_signal_claim_count += 1
        for reason in reasons:
            review_reason_claim_counts[reason] += 1

    average_duration = (
        round(sum(completed_durations) / len(completed_durations), 2)
        if completed_durations
        else None
    )
    return ClaimsAnalyticsResponse(
        start_date=start_date,
        end_date=end_date,
        product=product.value if product is not None else None,
        product_options=[item.value for item in PolicyProduct],
        total_claims=len(scoped_jobs),
        unclassified_product_claims=unclassified_product_claims,
        pending_reviews=pending_reviews,
        decision_breakdown=decisions,
        processing_turnaround_seconds=average_duration,
        processing_turnaround_sample_size=len(completed_durations),
        queue_aging=queue_aging,
        fraud_claim_count=fraud_claim_count,
        fraud_signal_count=sum(fraud_counts.values()),
        fraud_signal_breakdown=[
            AnalyticsFraudSignalCount(
                signal_type=signal_type,
                count=count,
                severity_counts=dict(fraud_severity_counts[signal_type]),
            )
            for signal_type, count in sorted(fraud_counts.items())
        ],
        review_signal_claim_count=review_signal_claim_count,
        review_signal_breakdown=[
            AnalyticsReviewReasonCount(reason=reason, claim_count=count)
            for reason, count in sorted(review_reason_claim_counts.items())
        ],
    )


def _product_for(job: Job) -> PolicyProduct | None:
    if job.result is None:
        return None
    adjudication = job.result.adjudication
    result = adjudication.adjudication_result
    if result is not None:
        return result.policy_product
    context = adjudication.policy_context.context
    return context.policy_product if context is not None else None


def _is_in_date_range(
    value: datetime,
    start_date: date | None,
    end_date: date | None,
) -> bool:
    day = _as_utc(value).date()
    return (start_date is None or day >= start_date) and (
        end_date is None or day <= end_date
    )


def _increment_queue_age(
    buckets: dict[str, int],
    age: timedelta,
) -> None:
    if age < timedelta(0):
        buckets["unclassified"] += 1
    elif age < timedelta(hours=24):
        buckets["under_24_hours"] += 1
    elif age < timedelta(days=3):
        buckets["one_to_three_days"] += 1
    else:
        buckets["over_3_days"] += 1


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
