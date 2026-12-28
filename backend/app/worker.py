from __future__ import annotations

import asyncio
import logging
import re
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from threading import Event, Lock, Thread, current_thread
from uuid import uuid4

from app.adjudication import AdjudicationContext, PolicyProduct
from app.claim_adjudication import ClaimAdjudicationService
from app.core_decisions import CoreDecisionSubmissionService
from app.dataset.models import ClaimManifest, DatasetManifest
from app.dataset.service import DatasetError, DatasetService
from app.document_processing.models import ClaimProcessingResult
from app.document_processing.processor import DocumentProcessor
from app.evidence.models import EvidenceExtractionResult, EvidenceField
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalService
from app.jobs import ClaimJobResult, ClaimJobService, Job, JobQueue
from app.policy_context import PolicyContextResolution, PolicyContextResolver
from app.policy_products import (
    policy_product_from_name,
    policy_product_name,
)
from app.policy_reasoning import PolicyClauseReasoningService
from app.rules import (
    ClaimType,
    RulesVersion,
    admission_date_from_evidence,
    classify_claim_type_details,
    select_rules_version,
)
from app.schemas import ClaimEvaluationRequest, JobState


logger = logging.getLogger(__name__)

_SAFE_PROCESSING_ERROR_MESSAGES = frozenset(
    {
        "Claim request must include at least one file",
        "Uploaded and dataset file references cannot be mixed",
        "Claim request contains duplicate file references",
        "Policy reasoning provider configuration is incomplete",
    }
)


def _sanitize_processing_error_message(exc: Exception) -> str:
    message = str(exc)
    if message in _SAFE_PROCESSING_ERROR_MESSAGES:
        return message
    if match := re.fullmatch(
        r"Expected one manifest entry for claim .+; found (\d+)",
        message,
    ):
        return (
            "Expected one manifest entry for claim <claim>; "
            f"found {match.group(1)}"
        )
    if re.fullmatch(r"Files are not in claim .+ manifest: .+", message):
        return "Files are not in the claim manifest; filenames redacted"
    return "<exception message redacted>"


def _format_sanitized_traceback(exc: Exception) -> str:
    formatted: list[str] = []
    seen: set[int] = set()

    def append_exception(error: Exception) -> None:
        if id(error) in seen:
            return
        seen.add(id(error))
        cause = error.__cause__
        context = error.__context__ if not error.__suppress_context__ else None
        preceding = cause or context
        if preceding is not None:
            append_exception(preceding)
            if cause is not None:
                formatted.append(
                    "\nThe above exception was the direct cause "
                    "of the following exception:\n\n"
                )
            else:
                formatted.append(
                    "\nDuring handling of the above exception, "
                    "another exception occurred:\n\n"
                )
        formatted.append("Traceback (most recent call last):\n")
        if error.__traceback__ is not None:
            for frame in traceback.extract_tb(error.__traceback__):
                formatted.append(
                    f'  File "{frame.filename}", line {frame.lineno}, '
                    f"in {frame.name}\n"
                )
        formatted.append(
            f"{type(error).__name__}: "
            f"{_sanitize_processing_error_message(error)}\n"
        )

    append_exception(exc)
    return "".join(formatted)


class DocumentProcessingError(Exception):
    """Raised when a requested document cannot be processed completely."""


class TransientDocumentProcessingError(DocumentProcessingError):
    """Raised when document processing failed for a retryable reason."""


@dataclass(frozen=True)
class ClaimPolicyQuestion:
    question: str
    evidence_fields: tuple[EvidenceField, ...]


@dataclass(frozen=True)
class _PreparedClaim:
    manifest: DatasetManifest
    processing: ClaimProcessingResult
    evidence: EvidenceExtractionResult


@dataclass
class _ActiveExecution:
    job_id: str
    cancel_event: Event = field(default_factory=Event)
    commit_lock: Lock = field(default_factory=Lock)
    heartbeat: _JobLeaseHeartbeat | None = None

    def request_cancel(self) -> None:
        with self.commit_lock:
            self.cancel_event.set()


class ClaimProcessingWorker:
    def __init__(
        self,
        job_service: ClaimJobService,
        queue: JobQueue,
        dataset_service: DatasetService,
        document_processor: DocumentProcessor,
        evidence_extractor: EvidenceExtractor,
        fraud_signal_service: FraudSignalService,
        policy_context_resolver: PolicyContextResolver,
        claim_adjudication_service: ClaimAdjudicationService,
        policy_reasoning_service: PolicyClauseReasoningService,
        lease_seconds: float = 60.0,
        recovery_poll_seconds: float = 1.0,
        decision_submission_service: CoreDecisionSubmissionService | None = None,
        max_processing_attempts: int = 3,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero")
        if recovery_poll_seconds <= 0:
            raise ValueError(
                "recovery_poll_seconds must be greater than zero"
            )
        if not 1 <= max_processing_attempts <= 5:
            raise ValueError(
                "max_processing_attempts must be between 1 and 5"
            )
        self._job_service = job_service
        self._queue = queue
        self._dataset_service = dataset_service
        self._document_processor = document_processor
        self._evidence_extractor = evidence_extractor
        self._fraud_signal_service = fraud_signal_service
        self._policy_context_resolver = policy_context_resolver
        self._claim_adjudication_service = claim_adjudication_service
        self._policy_reasoning_service = policy_reasoning_service
        self._decision_submission_service = decision_submission_service
        self._max_processing_attempts = max_processing_attempts
        self._lease_seconds = lease_seconds
        self._recovery_poll_seconds = recovery_poll_seconds
        self._lease_owner = str(uuid4())
        self._processing_lock = Lock()
        self._lifecycle_lock = Lock()
        self._active_executions: dict[str, _ActiveExecution] = {}
        self._active_decision_cancellations: set[Event] = set()
        self._processing_tasks: set[asyncio.Task[None]] = set()
        self._prepared_lock = Lock()
        self._prepared_claims: dict[str, _PreparedClaim] = {}
        self._recovery_stop: asyncio.Event | None = None
        self._recovery_task: asyncio.Task[None] | None = None
        self._closing = False

    def submit_claim(self, request: ClaimEvaluationRequest) -> Job:
        self._job_service.ensure_accepting_submissions()
        prepared: _PreparedClaim | None = None
        try:
            for attempt in range(self._max_processing_attempts):
                try:
                    prepared = self._prepare_claim(request)
                    break
                except TransientDocumentProcessingError:
                    if attempt + 1 == self._max_processing_attempts:
                        raise
                    time.sleep(0.1)
            rules_version = select_rules_version(
                admission_date_from_evidence(prepared.evidence)
            )
        except TransientDocumentProcessingError:
            raise
        except (
            DatasetError,
            DocumentProcessingError,
            OSError,
            ValueError,
        ) as exc:
            logger.warning(
                "Claim rules version could not be resolved before queueing; "
                "error_type=%s",
                type(exc).__name__,
            )
            rules_version = RulesVersion.UNRESOLVED

        job_id = str(uuid4())
        if prepared is not None:
            with self._prepared_lock:
                self._prepared_claims[job_id] = prepared
        job = None
        try:
            job = self._job_service.submit(
                request,
                rules_version=rules_version,
                job_id=job_id,
                progress_stage=(
                    "documents" if prepared is not None else "queued"
                ),
                progress_completed=1 if prepared is not None else 0,
            )
        finally:
            if job is None:
                with self._prepared_lock:
                    self._prepared_claims.pop(job_id, None)
        assert job is not None
        return job

    def process_queued_job(self, job_id: str) -> None:
        while True:
            should_retry = self._process_queued_job_attempt(job_id)
            if not should_retry:
                return
            time.sleep(0.1)

    def _process_queued_job_attempt(self, job_id: str) -> bool:
        execution_id = str(uuid4())
        execution = self._register_execution(execution_id, job_id)
        if execution is None:
            return False
        should_retry = False
        try:
            with self._processing_lock:
                if execution.cancel_event.is_set():
                    return False
                job = self._job_service.get(job_id)
                if job is None:
                    raise KeyError(f"No stored job for job {job_id}")
                self._queue.dequeue(job_id)
                claimed = self._job_service.claim_for_processing(
                    job_id,
                    self._lease_owner,
                    self._lease_seconds,
                )
                if claimed is None:
                    with self._prepared_lock:
                        self._prepared_claims.pop(job_id, None)
                    return False
                lease_token = claimed.lease_token
                if lease_token is None:
                    raise RuntimeError("Claimed job has no lease token")

                heartbeat = _JobLeaseHeartbeat(
                    self._job_service,
                    job_id,
                    lease_token,
                    self._lease_seconds,
                    execution.cancel_event,
                )
                with self._lifecycle_lock:
                    execution.heartbeat = heartbeat
                    cancelled = execution.cancel_event.is_set()
                if cancelled:
                    heartbeat.stop()
                    return False

                with heartbeat:
                    try:
                        with self._prepared_lock:
                            prepared = self._prepared_claims.pop(
                                job_id,
                                None,
                            )
                        result = self._process_request(
                            claimed.request,
                            claimed.rules_version,
                            prepared,
                            lambda stage, completed, total: (
                                self._job_service.update_progress(
                                    job_id,
                                    lease_token,
                                    stage,
                                    completed,
                                    total,
                                )
                            ),
                        )
                    except Exception as exc:
                        with execution.commit_lock:
                            if execution.cancel_event.is_set():
                                return False
                            error_code = type(exc).__name__
                            if (
                                isinstance(
                                    exc,
                                    TransientDocumentProcessingError,
                                )
                                and claimed.attempt_count
                                < self._max_processing_attempts
                            ):
                                failure = self._job_service.retry_claimed(
                                    job_id,
                                    lease_token,
                                    error_code,
                                )
                                should_retry = failure is not None
                            else:
                                failure = self._job_service.mark_claimed_failed(
                                    job_id,
                                    lease_token,
                                    error_code,
                                )
                        if failure is None:
                            logger.warning("Claim job failed after lease loss")
                        logger.error(
                            "Claim job processing failed; job_id=%s; "
                            "error_type=%s; retrying=%s; "
                            "exception_message=%s\n%s",
                            job_id,
                            error_code,
                            should_retry,
                            _sanitize_processing_error_message(exc),
                            _format_sanitized_traceback(exc),
                        )
                        return should_retry

                    with execution.commit_lock:
                        if (
                            execution.cancel_event.is_set()
                            or not heartbeat.lease_is_valid
                        ):
                            logger.warning(
                                "Discarding claim result after shutdown or lease loss"
                            )
                            return False
                        completed = self._job_service.mark_claimed_ready(
                            job_id,
                            lease_token,
                            result,
                        )
                    if completed is None:
                        logger.warning(
                            "Discarding claim result after lease expiry or replacement"
                        )
            return False
        finally:
            with self._lifecycle_lock:
                self._active_executions.pop(execution_id, None)

    async def process_queued_job_background(self, job_id: str) -> None:
        with self._lifecycle_lock:
            if self._closing:
                return
            task = asyncio.create_task(
                asyncio.to_thread(self.process_queued_job, job_id)
            )
            self._processing_tasks.add(task)
        try:
            await task
        except asyncio.CancelledError:
            heartbeats = self._cancel_executions(job_id)
            await asyncio.gather(
                *(
                    asyncio.to_thread(heartbeat.stop)
                    for heartbeat in heartbeats
                )
            )
            raise
        finally:
            with self._lifecycle_lock:
                self._processing_tasks.discard(task)

    async def process_decision_submission_background(
        self,
        submission_id: str,
    ) -> None:
        service = self._decision_submission_service
        if service is None:
            return
        cancellation_event = Event()
        with self._lifecycle_lock:
            if self._closing:
                return
            self._active_decision_cancellations.add(cancellation_event)
            task = asyncio.create_task(
                asyncio.to_thread(
                    service.process,
                    submission_id,
                    cancellation_event,
                )
            )
            self._processing_tasks.add(task)
        try:
            await task
        except asyncio.CancelledError:
            cancellation_event.set()
            raise
        except Exception as exc:
            logger.error(
                "Core decision submission failed; error_type=%s",
                type(exc).__name__,
            )
        finally:
            with self._lifecycle_lock:
                self._active_decision_cancellations.discard(
                    cancellation_event
                )
                self._processing_tasks.discard(task)

    def start_recovery(self) -> None:
        if self._recovery_task is not None:
            return
        self._recovery_stop = asyncio.Event()
        self._recovery_task = asyncio.create_task(
            self._recovery_loop(),
            name=f"claim-recovery-{self._lease_owner[:8]}",
        )

    async def shutdown(self, grace_seconds: float) -> None:
        if grace_seconds < 0:
            raise ValueError("grace_seconds must not be negative")
        with self._lifecycle_lock:
            self._closing = True
            recovery_stop = self._recovery_stop
            recovery_task = self._recovery_task
        if recovery_stop is not None:
            recovery_stop.set()

        deadline = time.monotonic() + grace_seconds
        pending: set[asyncio.Task[None]] = set()
        while True:
            with self._lifecycle_lock:
                pending = set(self._processing_tasks)
            if recovery_task is not None and not recovery_task.done():
                pending.add(recovery_task)
            if not pending:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            _, pending = await asyncio.wait(
                pending,
                timeout=remaining,
            )
            if not pending:
                continue
            break

        if pending:
            await self._cancel_active_executions()
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        with self._lifecycle_lock:
            self._recovery_stop = None
            self._recovery_task = None

    async def _recovery_loop(self) -> None:
        stop = self._recovery_stop
        if stop is None:
            return
        while not stop.is_set():
            try:
                job_ids = await asyncio.to_thread(
                    self._job_service.recoverable_job_ids
                )
                for job_id in job_ids:
                    if stop.is_set():
                        return
                    await self.process_queued_job_background(job_id)
                decision_service = self._decision_submission_service
                if decision_service is not None:
                    submission_ids = await asyncio.to_thread(
                        decision_service.recoverable_ids
                    )
                    for submission_id in submission_ids:
                        if stop.is_set():
                            return
                        await self.process_decision_submission_background(
                            submission_id
                        )
            except Exception as exc:
                logger.error(
                    "Claim job recovery scan failed; error_type=%s",
                    type(exc).__name__,
                )
            try:
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=self._recovery_poll_seconds,
                )
            except asyncio.TimeoutError:
                pass

    def _register_execution(
        self,
        execution_id: str,
        job_id: str,
    ) -> _ActiveExecution | None:
        with self._lifecycle_lock:
            if self._closing:
                return None
            execution = _ActiveExecution(job_id=job_id)
            self._active_executions[execution_id] = execution
            return execution

    def _cancel_executions(self, job_id: str) -> list[_JobLeaseHeartbeat]:
        with self._lifecycle_lock:
            executions = [
                execution
                for execution in self._active_executions.values()
                if execution.job_id == job_id
            ]
            heartbeats = []
            for execution in executions:
                execution.request_cancel()
                if execution.heartbeat is not None:
                    heartbeats.append(execution.heartbeat)
        return heartbeats

    async def _cancel_active_executions(self) -> None:
        with self._lifecycle_lock:
            executions = list(self._active_executions.values())
            decision_cancellations = tuple(
                self._active_decision_cancellations
            )
            heartbeats = []
            for execution in executions:
                execution.request_cancel()
                if execution.heartbeat is not None:
                    heartbeats.append(execution.heartbeat)
            for cancellation_event in decision_cancellations:
                cancellation_event.set()
        await asyncio.gather(
            *(asyncio.to_thread(heartbeat.stop) for heartbeat in heartbeats)
        )

    def _process_request(
        self,
        request: ClaimEvaluationRequest,
        rules_version: RulesVersion,
        prepared: _PreparedClaim | None = None,
        progress: Callable[[str, int, int], object] | None = None,
    ) -> ClaimJobResult:
        selected = prepared or self._prepare_claim(request)
        manifest = selected.manifest
        processing_result = selected.processing
        evidence = selected.evidence
        if progress is not None:
            progress("documents", 1, 5)
        page_classifications = tuple(
            page.classification(document.filename)
            for document in processing_result.documents
            for page in document.pages
        )
        uncertain_pages = tuple(
            page
            for page in page_classifications
            if page.uncertain
        )
        claim_classification = classify_claim_type_details(
            processing_result,
            evidence,
        )
        if progress is not None:
            progress("classification", 2, 5)
        claim_type = claim_classification.claim_type
        fraud_signals = self._fraud_signal_service.analyze(evidence, manifest)
        if progress is not None:
            progress("fraud_signals", 3, 5)
        document_product, document_product_conflict = (
            _document_policy_product(evidence)
        )
        policy_number, policy_number_review_reason = (
            _resolve_document_policy_number(
                evidence.policy_numbers,
                evidence.conflicting_fields,
                request.policy_number,
            )
        )
        policy_context = self._policy_context_resolver.resolve(
            policy_number,
            document_product,
            document_product_conflict=document_product_conflict,
            policy_number_review_reason=policy_number_review_reason,
        )
        claim_facts: AdjudicationContext | None = None
        if policy_context.context is not None:
            claim_facts = replace(
                policy_context.context,
                is_day_care=(
                    True
                    if claim_type is ClaimType.DAY_CARE
                    else False
                    if claim_type is ClaimType.HOSPITALIZATION
                    else None
                ),
                rules_version=rules_version,
                network_hospital=request.network,
                evidence_uncertain=bool(
                    claim_classification.review_reasons or uncertain_pages
                ),
            )
        adjudication = self._claim_adjudication_service.adjudicate(
            evidence,
            policy_context,
            claim_facts,
        )
        if progress is not None:
            progress("adjudication", 4, 5)
        reasoning_product_name = _catalog_product_name(policy_context)
        if reasoning_product_name is None and not document_product_conflict:
            reasoning_product_name = (
                policy_product_name(document_product)
                if document_product is not None
                else None
            )
        policy_reasoning = tuple(
            self._policy_reasoning_service.reason(
                question.question,
                evidence,
                product_name=reasoning_product_name,
                evidence_fields=question.evidence_fields,
                product_conflict=policy_context.product_conflict,
            )
            for question in generate_claim_policy_questions(
                evidence,
                policy_context,
                adjudication.review_reasons,
            )
        )
        if progress is not None:
            progress("policy_reasoning", 5, 5)
        return ClaimJobResult(
            evidence=evidence,
            fraud_signals=fraud_signals,
            adjudication=adjudication,
            policy_reasoning=policy_reasoning,
            claim_type=claim_type,
            unresolved_reasons=tuple(
                dict.fromkeys(
                    (
                        *adjudication.review_reasons,
                        *claim_classification.review_reasons,
                        *(
                            (
                                f"Document classification needs review for "
                                f"{page.source_filename} page "
                                f"{page.page_number}: {page.review_reason}"
                            )
                            for page in uncertain_pages
                        ),
                    )
                )
            ),
            page_classifications=page_classifications,
        )

    def _prepare_claim(self, request: ClaimEvaluationRequest) -> _PreparedClaim:
        if not request.files:
            raise ValueError("Claim request must include at least one file")
        uploaded_references = [
            filename.startswith("upload:") for filename in request.files
        ]
        if any(uploaded_references):
            if not all(uploaded_references):
                raise ValueError(
                    "Uploaded and dataset file references cannot be mixed"
                )
            uploaded_claim = self._dataset_service.load_uploaded_claim(
                request.claim_id,
                request.files,
            )
            manifest = DatasetManifest(
                claims=[uploaded_claim],
                duplicate_documents={},
            )
            selected_claim = uploaded_claim
        else:
            dataset = self._dataset_service.load_claims()
            claim_matches = [
                claim
                for claim in dataset.claims
                if claim.claim_id == request.claim_id
            ]
            if len(claim_matches) != 1:
                raise ValueError(
                    f"Expected one manifest entry for claim "
                    f"{request.claim_id}; found {len(claim_matches)}"
                )
            claim = claim_matches[0]
            if len(request.files) != len(set(request.files)):
                raise ValueError(
                    "Claim request contains duplicate file references"
                )

            documents_by_name = {
                document.filename: document for document in claim.documents
            }
            unknown_files = [
                filename
                for filename in request.files
                if filename not in documents_by_name
            ]
            if unknown_files:
                raise ValueError(
                    f"Files are not in claim {request.claim_id} manifest: "
                    f"{', '.join(unknown_files)}"
                )

            selected_claim = ClaimManifest(
                claim_id=claim.claim_id,
                policy_number=claim.policy_number,
                documents=[
                    documents_by_name[filename]
                    for filename in request.files
                ],
            )
            manifest = dataset

        try:
            processing_result = self._document_processor.process_claim(
                selected_claim
            )
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise TransientDocumentProcessingError(
                f"Transient document processing failure: "
                f"{type(exc).__name__}"
            ) from None
        if processing_result.claim_id != request.claim_id:
            raise DocumentProcessingError(
                f"Processor returned claim {processing_result.claim_id} "
                f"for requested claim {request.claim_id}"
            )

        processing_errors: list[str] = []
        for document in processing_result.documents:
            if document.error:
                processing_errors.append(
                    f"{document.filename}: {document.error}"
                )
            elif not document.pages:
                processing_errors.append(
                    f"{document.filename}: no pages were processed"
                )
        processing_errors.extend(
            f"{document.filename} page {page.page_number}: {page.error}"
            for document in processing_result.documents
            for page in document.pages
            if page.error
        )
        if processing_errors:
            error = "; ".join(processing_errors)
            if _has_transient_document_error(error):
                raise TransientDocumentProcessingError(error)
            raise DocumentProcessingError(error)

        evidence = self._evidence_extractor.extract(processing_result)
        return _PreparedClaim(
            manifest=manifest,
            processing=processing_result,
            evidence=evidence,
        )


def generate_claim_policy_questions(
    evidence: EvidenceExtractionResult,
    policy_context: PolicyContextResolution,
    adjudication_findings: tuple[str, ...],
) -> tuple[ClaimPolicyQuestion, ...]:
    questions: list[ClaimPolicyQuestion] = []
    if evidence.diagnoses:
        diagnoses = tuple(
            dict.fromkeys(
                candidate.extracted_value
                for candidate in evidence.diagnoses
                if candidate.extracted_value
            )
        )
        if diagnoses:
            questions.append(
                ClaimPolicyQuestion(
                    question=(
                        "Which disease-specific waiting-period or "
                        "procedure sub-limit clauses may apply to the "
                        f"extracted diagnosis terms: {', '.join(diagnoses)}?"
                    ),
                    evidence_fields=(EvidenceField.DIAGNOSIS,),
                )
            )

    if evidence.bill_line_items:
        questions.append(
            ClaimPolicyQuestion(
                question=(
                    "Which explicit non-payable or expense-limit clauses, "
                    "if any, are relevant to the extracted bill-line items?"
                ),
                evidence_fields=(EvidenceField.BILL_LINE_ITEMS,),
            )
        )

    date_fields = tuple(
        field
        for field, candidates in (
            (EvidenceField.ADMISSION_DATE, evidence.admission_dates),
            (EvidenceField.DISCHARGE_DATE, evidence.discharge_dates),
        )
        if candidates
    )
    if date_fields:
        questions.append(
            ClaimPolicyQuestion(
                question=(
                    "Which hospitalization eligibility clauses are relevant "
                    "to the extracted admission and discharge date evidence, "
                    "without inferring the duration of stay?"
                ),
                evidence_fields=date_fields,
            )
        )

    if evidence.conflicting_fields:
        conflict_names = ", ".join(
            sorted(field.value for field in evidence.conflicting_fields)
        )
        questions.append(
            ClaimPolicyQuestion(
                question=(
                    "Which supplied policy wording is relevant to the "
                    f"conflicting extracted fields: {conflict_names}?"
                ),
                evidence_fields=tuple(evidence.conflicting_fields),
            )
        )

    findings = tuple(
        dict.fromkeys(
            (
                *policy_context.review_reasons,
                *policy_context.confirmed_missing_fields,
                *policy_context.unavailable_fields,
                *adjudication_findings,
            )
        )
    )
    if findings:
        questions.append(
            ClaimPolicyQuestion(
                question=(
                    "Which supplied policy clauses depend on the unresolved "
                    "policy/member or adjudication findings: "
                    f"{'; '.join(findings)}?"
                ),
                evidence_fields=(),
            )
        )

    if not questions:
        questions.append(
            ClaimPolicyQuestion(
                question=(
                    "Which supplied policy clauses, if any, are relevant to "
                    "the available claim evidence?"
                ),
                evidence_fields=(),
            )
        )
    return tuple(questions)


def _catalog_product_name(
    policy_context: PolicyContextResolution,
) -> str | None:
    if policy_context.context is None:
        return None

    return policy_product_name(policy_context.context.policy_product)


def _resolve_document_policy_number(
    candidates: list[EvidenceCandidate] | None,
    conflicting_fields: list[EvidenceField],
    supplied_policy_number: str | None,
) -> tuple[str | None, str | None]:
    if EvidenceField.POLICY_NUMBER in conflicting_fields:
        return (
            None,
            "Conflicting policy numbers were extracted from claim documents; "
            "officer review is required.",
        )
    if not candidates:
        return None, None

    by_normalized_value: dict[str, EvidenceCandidate] = {}
    for candidate in candidates:
        normalized = candidate.normalized_value.strip().casefold()
        if normalized:
            by_normalized_value.setdefault(normalized, candidate)
    if len(by_normalized_value) != 1:
        return (
            None,
            "Conflicting policy numbers were extracted from claim documents; "
            "officer review is required.",
        )

    candidate = next(iter(by_normalized_value.values()))
    if supplied_policy_number is not None and (
        supplied_policy_number.strip().casefold()
        != candidate.extracted_value.strip().casefold()
    ):
        return (
            None,
            "The supplied policy number conflicts with document evidence; "
            "officer review is required.",
        )
    return candidate.extracted_value, None


def _document_policy_product(
    evidence: EvidenceExtractionResult,
) -> tuple[PolicyProduct | None, bool]:
    candidates = evidence.policy_products or ()
    products = {
        policy_product_from_name(candidate.extracted_value)
        for candidate in candidates
    }
    conflict = (
        EvidenceField.POLICY_PRODUCT in evidence.conflicting_fields
        or len(products) > 1
        or None in products
    )
    if conflict or len(products) != 1:
        return None, conflict
    product = next(iter(products))
    if product is None:
        return None, True
    return product, False


def _has_transient_document_error(error: str) -> bool:
    transient_error_types = (
        "TimeoutError",
        "ConnectionError",
        "OSError",
        "OCRRuntimeError",
    )
    return any(error_type in error for error_type in transient_error_types)


class _JobLeaseHeartbeat:
    def __init__(
        self,
        job_service: ClaimJobService,
        job_id: str,
        lease_token: str,
        lease_seconds: float,
        cancel_event: Event,
    ) -> None:
        self._job_service = job_service
        self._job_id = job_id
        self._lease_token = lease_token
        self._lease_seconds = lease_seconds
        self._cancel_event = cancel_event
        self._stop = Event()
        self._lease_lost = Event()
        self._lifecycle_lock = Lock()
        self._started = False
        self._thread = Thread(
            target=self._renew_loop,
            name=f"claim-lease-{job_id[:8]}",
            daemon=True,
        )

    @property
    def lease_is_valid(self) -> bool:
        return (
            not self._lease_lost.is_set()
            and not self._cancel_event.is_set()
        )

    def __enter__(self) -> "_JobLeaseHeartbeat":
        with self._lifecycle_lock:
            if self._stop.is_set() or self._cancel_event.is_set():
                return self
            self._thread.start()
            self._started = True
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def stop(self) -> None:
        self._stop.set()
        with self._lifecycle_lock:
            if self._started and self._thread is not current_thread():
                self._thread.join()

    def _renew_loop(self) -> None:
        wait_seconds = max(0.01, self._lease_seconds / 3)
        while not self._stop.wait(wait_seconds):
            if self._cancel_event.is_set():
                return
            try:
                renewed = self._job_service.renew_processing_lease(
                    self._job_id,
                    self._lease_token,
                    self._lease_seconds,
                )
            except Exception as exc:
                self._lease_lost.set()
                logger.error(
                    "Processing lease renewal failed; error_type=%s",
                    type(exc).__name__,
                )
                return
            if not renewed:
                self._lease_lost.set()
                return
