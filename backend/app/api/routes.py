import json
import logging
import mimetypes
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from app.auth.dependencies import (
    get_authenticated_session,
    get_claim_submission_identity,
    require_claim_access,
    require_admin,
    require_authenticated_session,
)
from app.auth.models import AuthenticatedSession, UserRole
from app.analytics import aggregate_claim_analytics
from app.adjudication import PolicyProduct
from app.claims_officer_review import (
    ClaimReviewPacket,
    ClaimsOfficerReviewService,
    OfficerDecision,
    ReviewAuditQuery,
    ReviewAuditRecord,
)
from app.claim_registration import (
    ClaimRegistrationPreview,
    ClaimRegistrationResponse,
    preview_claim_registration,
)
from app.core_decisions import DecisionSubmission
from app.dataset.service import (
    DatasetError,
    DatasetService,
    DocumentSizeLimitError,
)
from app.document_processing.processor import DocumentLimitError
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.jobs import ClaimJobService, Job, JobSubmissionClosed
from app.rules import M7_EFFECTIVE_DATE, RulesVersion
from app.schemas import (
    ClaimsQueueItem,
    ClaimsQueueResponse,
    ClaimsAnalyticsResponse,
    ClaimEvaluationRequest,
    ClaimStatusResponse,
    ClaimSubmissionResponse,
    CoreDecisionSubmissionStatusResponse,
    GlobalAuditEvent,
    GlobalAuditResponse,
    JobState,
    OfficerDecisionSubmission,
    ReviewQueueItem,
    ReviewQueueResponse,
    ReviewQueueStatus,
)
from app.test_hook import (
    TestHookSubmissionResponse,
    test_hook_status_url,
)
from app.worker import TransientDocumentProcessingError

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/policies")
def get_policy_catalog(
    _identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> dict[str, object]:
    catalog_path = (
        Path(__file__).resolve().parents[3]
        / "data"
        / "policies"
        / "structured_policy_catalog.json"
    )
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["rules_versions"] = [
        {
            "version": RulesVersion.M6.value,
            "admission_date_before": M7_EFFECTIVE_DATE.isoformat(),
        },
        {
            "version": RulesVersion.M7.value,
            "admission_date_on_or_after": M7_EFFECTIVE_DATE.isoformat(),
        },
        {
            "version": RulesVersion.UNRESOLVED.value,
            "condition": "Admission date is unavailable or ambiguous.",
        },
    ]
    return catalog


@router.post(
    "/api/eval/claims",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ClaimSubmissionResponse | TestHookSubmissionResponse,
)
def submit_claim(
    request: ClaimEvaluationRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    identity: AuthenticatedSession | None = Depends(
        get_claim_submission_identity
    ),
) -> ClaimSubmissionResponse | TestHookSubmissionResponse:
    if http_request.app.state.test_hook_enabled and request.network is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Network status must be provided for evaluator submissions",
        )
    if not http_request.app.state.test_hook_enabled:
        authenticated_identity = require_authenticated_session(identity)
        require_claim_access(
            http_request,
            authenticated_identity,
            request.claim_id,
        )
    worker = http_request.app.state.claim_worker
    try:
        job = worker.submit_claim(request)
    except TransientDocumentProcessingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Transient document processing failed before job creation",
        ) from exc
    except JobSubmissionClosed as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Claim job submission is closed",
        ) from exc
    background_tasks.add_task(
        worker.process_queued_job_background,
        job.job_id,
    )
    if http_request.app.state.test_hook_enabled:
        return TestHookSubmissionResponse(
            status_url=test_hook_status_url(request.claim_id)
        )
    return ClaimSubmissionResponse(
        job_id=job.job_id,
        status=job.state,
        status_url=str(
            http_request.url_for("get_claim_status", job_id=job.job_id)
        ),
    )


@router.get("/api/claims", response_model=ClaimsQueueResponse)
def list_claims(
    http_request: Request,
    search: str | None = Query(default=None, max_length=128),
    claim_status: JobState | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ClaimsQueueResponse:
    items = [
        item
        for _, item in _claim_queue_rows(http_request, identity)
    ]
    if claim_status is not None:
        items = [item for item in items if item.status is claim_status]
    normalized_search = (search or "").strip().casefold()
    if normalized_search:
        items = [
            item
            for item in items
            if normalized_search
            in " ".join(
                [
                    item.claim_id,
                    item.patient_name or "",
                    item.hospital_name or "",
                    item.policy_number or "",
                    item.admission_date or "",
                    item.status.value,
                    *item.assigned_officers,
                ]
            ).casefold()
        ]

    total = len(items)
    offset = (page - 1) * page_size
    return ClaimsQueueResponse(
        items=items[offset : offset + page_size],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.post(
    "/api/admin/claims/registration/preview",
    response_model=ClaimRegistrationPreview,
)
async def preview_new_claim_registration(
    http_request: Request,
    files: list[UploadFile] = File(...),
    _identity: AuthenticatedSession = Depends(require_admin),
) -> ClaimRegistrationPreview:
    dataset_service: DatasetService = http_request.app.state.dataset_service
    document_processor = http_request.app.state.document_processor
    evidence_extractor = http_request.app.state.evidence_extractor
    file_contents: list[tuple[str, bytes]] = []
    try:
        for upload in files:
            content = await upload.read(
                dataset_service.max_document_size_bytes + 1
            )
            if len(content) > dataset_service.max_document_size_bytes:
                raise DocumentSizeLimitError(
                    "Document exceeds the configured size limit"
                )
            file_contents.append((upload.filename or "", content))
        return preview_claim_registration(
            file_contents,
            dataset_service,
            document_processor,
            evidence_extractor,
        )
    except DocumentSizeLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from None
    except (DatasetError, DocumentLimitError, ValueError, OSError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Uploaded documents could not be validated",
        ) from None
    finally:
        for upload in files:
            await upload.close()


@router.post(
    "/api/admin/claims/registration",
    response_model=ClaimRegistrationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def register_new_claim(
    http_request: Request,
    background_tasks: BackgroundTasks,
    patient_name: str = Form(default="", max_length=256),
    files: list[UploadFile] = File(...),
    _identity: AuthenticatedSession = Depends(require_admin),
) -> ClaimRegistrationResponse:
    if not files:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one document is required",
        )

    dataset_service: DatasetService = http_request.app.state.dataset_service
    document_processor = http_request.app.state.document_processor
    claim_id = f"CLM-{uuid4().hex.upper()}"
    stored_references: list[str] = []
    worker = http_request.app.state.claim_worker
    try:
        for upload in files:
            content = await upload.read(
                dataset_service.max_document_size_bytes + 1
            )
            if len(content) > dataset_service.max_document_size_bytes:
                raise DocumentSizeLimitError(
                    "Document exceeds the configured size limit"
                )
            stored_references.append(
                dataset_service.store_uploaded_document(
                    claim_id,
                    upload.filename or "",
                    content,
                )
            )

        uploaded_claim = dataset_service.load_uploaded_claim(
            claim_id,
            stored_references,
        )
        for document in uploaded_claim.documents:
            document_processor.validate_document_path(document.path)

        dataset_service.store_patient_name_override(
            claim_id,
            patient_name,
        )
        job = worker.submit_claim(
            ClaimEvaluationRequest(
                claim_id=claim_id,
                files=stored_references,
                network=None,
            )
        )
    except DocumentSizeLimitError as exc:
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from None
    except (DatasetError, DocumentLimitError, ValueError, OSError):
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        dataset_service.remove_patient_name_override(claim_id)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Uploaded documents could not be validated",
        ) from None
    except TransientDocumentProcessingError as exc:
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        dataset_service.remove_patient_name_override(claim_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Transient document processing failed before job creation",
        ) from exc
    except JobSubmissionClosed as exc:
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        dataset_service.remove_patient_name_override(claim_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Claim job submission is closed",
        ) from exc
    finally:
        for upload in files:
            await upload.close()

    background_tasks.add_task(
        worker.process_queued_job_background,
        job.job_id,
    )
    return ClaimRegistrationResponse(
        claim_id=claim_id,
        job_id=job.job_id,
        status=job.state,
        status_url=str(
            http_request.url_for("get_claim_status", job_id=job.job_id)
        ),
    )


@router.get(
    "/api/reviews",
    response_model=ReviewQueueResponse,
)
def list_review_queue(
    http_request: Request,
    search: str | None = Query(default=None, max_length=128),
    review_status: ReviewQueueStatus | None = Query(
        default=None,
        alias="status",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ReviewQueueResponse:
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    items: list[ReviewQueueItem] = []
    for job, claim in _claim_queue_rows(http_request, identity):
        if job.state is JobState.READY:
            reviewed = any(
                _timestamp_utc(record.timestamp)
                >= _timestamp_utc(job.created_at)
                for record in review_service.history(claim.claim_id)
            )
            status_value = (
                ReviewQueueStatus.REVIEWED
                if reviewed
                else ReviewQueueStatus.AWAITING_REVIEW
            )
        else:
            status_value = ReviewQueueStatus(job.state.value)
        items.append(
            ReviewQueueItem(
                job_id=claim.job_id,
                claim_id=claim.claim_id,
                patient_name=claim.patient_name,
                hospital_name=claim.hospital_name,
                review_status=status_value,
                assigned_officers=claim.assigned_officers,
                submitted_at=job.created_at,
            )
        )

    if review_status is not None:
        items = [item for item in items if item.review_status is review_status]
    normalized_search = (search or "").strip().casefold()
    if normalized_search:
        items = [
            item
            for item in items
            if normalized_search
            in " ".join(
                [
                    item.claim_id,
                    item.patient_name or "",
                    item.hospital_name or "",
                    item.review_status.value,
                    *item.assigned_officers,
                ]
            ).casefold()
        ]

    total = len(items)
    offset = (page - 1) * page_size
    return ReviewQueueResponse(
        items=items[offset : offset + page_size],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get(
    "/api/analytics",
    response_model=ClaimsAnalyticsResponse,
)
def get_claim_analytics(
    http_request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    product: PolicyProduct | None = Query(default=None),
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ClaimsAnalyticsResponse:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_date must be on or before end_date",
        )

    identity_service = http_request.app.state.identity_service
    allowed_claim_ids = (
        None
        if identity.user.role is UserRole.ADMIN
        else {
            assignment.claim_id
            for assignment in identity_service.list_claim_access(
                identity.user.user_id
            )
        }
    )
    job_service: ClaimJobService = http_request.app.state.job_service
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    return aggregate_claim_analytics(
        job_service.list_latest_jobs(allowed_claim_ids),
        review_service,
        start_date=start_date,
        end_date=end_date,
        product=product,
    )


def _claim_queue_rows(
    http_request: Request,
    identity: AuthenticatedSession,
) -> list[tuple[Job, ClaimsQueueItem]]:
    identity_service = http_request.app.state.identity_service
    allowed_claim_ids = (
        None
        if identity.user.role is UserRole.ADMIN
        else {
            assignment.claim_id
            for assignment in identity_service.list_claim_access(
                identity.user.user_id
            )
        }
    )
    job_service: ClaimJobService = http_request.app.state.job_service
    jobs = job_service.list_latest_jobs(allowed_claim_ids)
    claim_ids = {job.request.claim_id for job in jobs}
    dataset_service: DatasetService = http_request.app.state.dataset_service
    patient_name_overrides = {
        claim_id: dataset_service.load_patient_name_override(claim_id)
        for claim_id in claim_ids
    }
    assigned_officers: dict[str, list[str]] = {}
    for claim_id, username in identity_service.list_assigned_officers(
        claim_ids
    ):
        assigned_officers.setdefault(claim_id, []).append(username)

    return [
        (
            job,
            ClaimsQueueItem(
                job_id=job.job_id,
                claim_id=job.request.claim_id,
                patient_name=(
                    patient_name_overrides.get(job.request.claim_id)
                    or _candidate_value(
                        job.result.evidence.patient_names
                        if job.result is not None
                        else None,
                        EvidenceField.PATIENT_NAME,
                        job.result.evidence.conflicting_fields
                        if job.result is not None
                        else (),
                    )
                ),
                hospital_name=_candidate_value(
                    job.result.evidence.hospital_names
                    if job.result is not None
                    else None,
                    EvidenceField.HOSPITAL_NAME,
                    job.result.evidence.conflicting_fields
                    if job.result is not None
                    else (),
                ),
                policy_number=_candidate_value(
                    job.result.evidence.policy_numbers
                    if job.result is not None
                    else None,
                    EvidenceField.POLICY_NUMBER,
                    job.result.evidence.conflicting_fields
                    if job.result is not None
                    else (),
                ),
                admission_date=_candidate_value(
                    job.result.evidence.admission_dates
                    if job.result is not None
                    else None,
                    EvidenceField.ADMISSION_DATE,
                    job.result.evidence.conflicting_fields
                    if job.result is not None
                    else (),
                ),
                status=job.state,
                assigned_officers=assigned_officers.get(
                    job.request.claim_id,
                    [],
                ),
            ),
        )
        for job in jobs
    ]


def _timestamp_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@router.post(
    "/api/claims/{claim_id}/documents",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ClaimSubmissionResponse,
)
async def upload_claim_documents(
    claim_id: str,
    http_request: Request,
    background_tasks: BackgroundTasks,
    network: bool | None = Form(default=None),
    files: list[UploadFile] = File(...),
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ClaimSubmissionResponse:
    require_claim_access(http_request, identity, claim_id)
    if not files:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one document is required",
        )

    dataset_service = http_request.app.state.dataset_service
    document_processor = http_request.app.state.document_processor
    stored_references: list[str] = []
    try:
        for upload in files:
            content = await upload.read(
                dataset_service.max_document_size_bytes + 1
            )
            if len(content) > dataset_service.max_document_size_bytes:
                raise DocumentSizeLimitError(
                    "Document exceeds the configured size limit"
                )
            reference = dataset_service.store_uploaded_document(
                claim_id,
                upload.filename or "",
                content,
            )
            stored_references.append(reference)

        uploaded_claim = dataset_service.load_uploaded_claim(
            claim_id,
            stored_references,
        )
        for document in uploaded_claim.documents:
            document_processor.validate_document_path(document.path)

        claim_request = ClaimEvaluationRequest(
            claim_id=claim_id,
            files=stored_references,
            network=network,
        )
        worker = http_request.app.state.claim_worker
        job = worker.submit_claim(claim_request)
    except DocumentSizeLimitError as exc:
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from None
    except (DatasetError, DocumentLimitError, ValueError, OSError):
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Uploaded documents could not be validated",
        ) from None
    except JobSubmissionClosed as exc:
        _remove_rejected_uploads(dataset_service, claim_id, stored_references)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Claim job submission is closed",
        ) from exc
    finally:
        for upload in files:
            await upload.close()

    background_tasks.add_task(
        worker.process_queued_job_background,
        job.job_id,
    )
    return ClaimSubmissionResponse(
        job_id=job.job_id,
        status=job.state,
        status_url=str(
            http_request.url_for("get_claim_status", job_id=job.job_id)
        ),
    )


@router.get(
    "/api/eval/claims/{job_id}",
    response_model=ClaimStatusResponse,
    response_model_exclude_unset=True,
)
def get_claim_status(
    job_id: str,
    http_request: Request,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ClaimStatusResponse:
    service: ClaimJobService = http_request.app.state.job_service
    job = service.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )
    require_claim_access(http_request, identity, job.request.claim_id)
    response = ClaimStatusResponse(
        job_id=job.job_id,
        status=job.state,
        processing_error=job.processing_error,
        attempt_count=job.attempt_count,
        progress_stage=job.progress_stage,
        progress_completed=job.progress_completed,
        progress_total=job.progress_total,
    )
    if job.state is JobState.READY and job.result is not None:
        if (
            job.result.evidence.claim_id != job.request.claim_id
            or job.result.fraud_signals.claim_id != job.request.claim_id
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Claim result does not match the submitted claim",
            )
        response.evidence = EvidenceExtractionResult.model_validate(
            job.result.evidence.model_dump(mode="python")
        )
        response.fraud_signals = job.result.fraud_signals
        response.claim_type = job.result.claim_type
        response.page_classifications = job.result.page_classifications
    return response


@router.get(
    "/api/eval/claims/{job_id}/documents/{filename}",
    name="get_claim_document",
    response_class=FileResponse,
    responses={
        status.HTTP_200_OK: {
            "content": {
                "application/pdf": {
                    "schema": {"type": "string", "format": "binary"}
                },
                "image/jpeg": {
                    "schema": {"type": "string", "format": "binary"}
                },
            }
        }
    },
)
def get_claim_document(
    job_id: str,
    filename: str,
    http_request: Request,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> FileResponse:
    job = _get_job(job_id, http_request, identity)
    dataset_service: DatasetService = http_request.app.state.dataset_service
    document_path = _job_document_path(job, filename, dataset_service)
    if document_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )
    media_type, _ = mimetypes.guess_type(filename)
    return FileResponse(
        document_path,
        filename=filename,
        media_type=media_type or "application/octet-stream",
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/api/claims/{claim_id}/core-submissions",
    response_model=list[CoreDecisionSubmissionStatusResponse],
)
def get_core_decision_submissions(
    claim_id: str,
    http_request: Request,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> list[CoreDecisionSubmissionStatusResponse]:
    require_claim_access(http_request, identity, claim_id)
    service = http_request.app.state.core_decision_submission_service
    if service is None:
        return []
    return [
        _core_submission_status_response(submission)
        for submission in service.list_for_claim(claim_id)
    ]


def _core_submission_status_response(
    submission: DecisionSubmission,
) -> CoreDecisionSubmissionStatusResponse:
    if submission.created_at is None or submission.updated_at is None:
        logger.error("Core decision outbox row is missing timestamps")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Core submission status is unavailable",
        )
    return CoreDecisionSubmissionStatusResponse(
        submission_id=submission.submission_id,
        status=submission.status,
        attempt_count=submission.attempts,
        core_reference_number=submission.core_reference_number,
        last_error=_sanitize_core_submission_error(submission.error_code),
        created_at=submission.created_at,
        updated_at=submission.updated_at,
    )


def _sanitize_core_submission_error(error_code: str | None) -> str | None:
    if error_code is None:
        return None
    if error_code in {
        "PAYABLE_AMOUNT_UNAVAILABLE",
        "CORE_REJECTED_REQUEST",
        "RECONCILIATION_REJECTED",
    }:
        return error_code
    return "CORE_SUBMISSION_FAILED"


def _candidate_value(
    candidates: list[EvidenceCandidate] | None,
    field: EvidenceField,
    conflicting_fields: tuple[EvidenceField, ...]
    | list[EvidenceField],
) -> str | None:
    if field in conflicting_fields or not candidates:
        return None
    normalized_values = {
        candidate.normalized_value.strip().casefold()
        for candidate in candidates
        if candidate.normalized_value.strip()
    }
    if len(normalized_values) != 1:
        return None
    return candidates[0].extracted_value


def _job_document_path(
    job: Job,
    filename: str,
    dataset_service: DatasetService,
) -> Path | None:
    file_references = job.request.files
    uploaded_references = [
        reference.startswith("upload:") for reference in file_references
    ]
    if any(uploaded_references):
        if not all(uploaded_references):
            return None
        try:
            claim = dataset_service.load_uploaded_claim(
                job.request.claim_id,
                file_references,
            )
        except DatasetError:
            return None
        document = next(
            (
                document
                for document in claim.documents
                if document.filename == filename
            ),
            None,
        )
        return document.path if document is not None else None

    if filename not in file_references:
        return None
    try:
        claim = dataset_service.load_claim(job.request.claim_id)
    except DatasetError:
        return None
    document = next(
        (
            document
            for document in claim.documents
            if document.filename == filename
        ),
        None,
    )
    return document.path if document is not None else None


def _remove_rejected_uploads(
    dataset_service: DatasetService,
    claim_id: str,
    references: list[str],
) -> None:
    for reference in references:
        try:
            dataset_service.remove_uploaded_document(claim_id, reference)
        except (DatasetError, OSError) as exc:
            logger.error(
                "Rejected upload cleanup failed; error_type=%s",
                type(exc).__name__,
            )


@router.get(
    "/api/eval/claims/{job_id}/review",
    response_model=ClaimReviewPacket,
)
def get_claim_review_packet(
    job_id: str,
    http_request: Request,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ClaimReviewPacket:
    job = _get_job(job_id, http_request, identity)
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    return _review_packet(job, review_service)


@router.post(
    "/api/eval/claims/{job_id}/review",
    response_model=ReviewAuditRecord,
    status_code=status.HTTP_201_CREATED,
)
def submit_claim_officer_decision(
    job_id: str,
    submission: OfficerDecisionSubmission,
    http_request: Request,
    background_tasks: BackgroundTasks,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> ReviewAuditRecord:
    job = _get_job(job_id, http_request, identity)
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    packet = _review_packet(job, review_service)
    if submission.claim_id != packet.claim_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Claim ID does not match the claim job",
        )
    decision_service = (
        http_request.app.state.core_decision_submission_service
    )
    if decision_service is not None:
        try:
            audit_record, delivery = (
                review_service.record_decision_with_submission(
                    packet,
                    reviewer_id=identity.user.username,
                    decision=submission.decision,
                    reason=submission.reason,
                    submission_builder=decision_service,
                )
            )
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid officer decision",
            ) from None
        if delivery.status == "queued":
            worker = http_request.app.state.claim_worker
            background_tasks.add_task(
                worker.process_decision_submission_background,
                delivery.submission_id,
            )
        elif delivery.status == "blocked":
            logger.warning(
                "Core decision delivery blocked; reason_code=%s",
                delivery.error_code,
            )
    else:
        try:
            audit_record = review_service.record_decision(
                packet,
                reviewer_id=identity.user.username,
                decision=submission.decision,
                reason=submission.reason,
            )
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid officer decision",
            ) from None
    return audit_record


@router.get(
    "/api/eval/claims/{job_id}/review/history",
    response_model=list[ReviewAuditRecord],
)
def get_claim_review_history(
    job_id: str,
    http_request: Request,
    identity: AuthenticatedSession = Depends(get_authenticated_session),
) -> tuple[ReviewAuditRecord, ...]:
    job = _get_job(job_id, http_request, identity)
    claim_id = job.request.claim_id.strip()
    if not claim_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Claim ID is missing from the claim job",
        )
    if (
        job.result is not None
        and job.result.evidence.claim_id != claim_id
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Claim ID does not match the extracted evidence",
        )
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    return review_service.history(claim_id)


@router.get(
    "/api/admin/audit-events",
    response_model=GlobalAuditResponse,
)
def list_global_audit_events(
    http_request: Request,
    search: str | None = Query(default=None, max_length=128),
    claim_id: str | None = Query(default=None, max_length=255),
    reviewer: str | None = Query(default=None, max_length=128),
    action: str | None = Query(default=None, max_length=32),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: AuthenticatedSession = Depends(require_admin),
) -> GlobalAuditResponse:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_date must be on or before end_date",
        )
    if action not in {
        None,
        "approve",
        "partial",
        "reject",
        "query",
        "override",
    }:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unsupported audit action filter",
        )

    start_at = (
        datetime.combine(start_date, time.min, tzinfo=timezone.utc)
        if start_date is not None
        else None
    )
    end_before = (
        datetime.combine(
            end_date + timedelta(days=1),
            time.min,
            tzinfo=timezone.utc,
        )
        if end_date is not None and end_date < date.max
        else None
    )
    review_service: ClaimsOfficerReviewService = (
        http_request.app.state.claims_officer_review_service
    )
    records, total = review_service.list_events(
        ReviewAuditQuery(
            search=search,
            claim_id=claim_id,
            reviewer_id=reviewer,
            decision=OfficerDecision(action)
            if action not in {None, "override"}
            else None,
            overrides_only=action == "override",
            start_at=start_at,
            end_before=end_before,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
    )
    return GlobalAuditResponse(
        items=[
            GlobalAuditEvent(
                record_id=record.record_id,
                claim_id=record.claim_id,
                reviewer_id=record.reviewer_id,
                timestamp=record.timestamp,
                decision=record.decision,
                reason=record.reason,
                automated_recommendation=record.automated_recommendation,
                overrides_automated_recommendation=(
                    record.overrides_automated_recommendation
                ),
            )
            for record in records
        ],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


def _get_job(
    job_id: str,
    http_request: Request,
    identity: AuthenticatedSession,
) -> Job:
    service: ClaimJobService = http_request.app.state.job_service
    job = service.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )
    require_claim_access(http_request, identity, job.request.claim_id)
    return job


def _review_packet(
    job: Job,
    review_service: ClaimsOfficerReviewService,
) -> ClaimReviewPacket:
    if job.state is not JobState.READY or job.result is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Claim processing is not complete",
        )
    if job.request.claim_id.strip() != job.result.evidence.claim_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Claim ID does not match the extracted evidence",
        )
    try:
        return review_service.present_claim(
            job.result.evidence,
            job.result.fraud_signals,
            job.result.adjudication,
            job.result.policy_reasoning,
            claim_type=job.result.claim_type,
            rules_version=job.rules_version,
            network_status=job.request.network,
            unresolved_reasons=job.result.unresolved_reasons,
            page_classifications=job.result.page_classifications,
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to prepare claim review packet",
        ) from None
