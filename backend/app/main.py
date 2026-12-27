from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import secrets

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.cors import CORSMiddleware

from app.auth.repository import (
    InMemoryIdentityRepository,
    SQLAlchemyIdentityRepository,
)
from app.auth.routes import auth_router
from app.auth.service import IdentityService
from app.api.routes import router
from app.claim_adjudication import ClaimAdjudicationService
from app.core_decisions import (
    CoreDecisionSubmissionService,
    InMemoryDecisionSubmissionStore,
)
from app.claims_officer_review import (
    ClaimsOfficerReviewService,
    InMemoryReviewAuditStore,
)
from app.core.config import Settings
from app.dataset.service import DatasetService
from app.document_processing.ocr import create_ocr_adapter
from app.document_processing.processor import DocumentProcessor
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalService
from app.jobs import ClaimJobService, InMemoryJobQueue, InMemoryJobStore
from app.persistence import (
    SQLAlchemyDecisionSubmissionStore,
    SQLAlchemyJobStore,
    SQLAlchemyReviewAuditStore,
    create_postgres_engine,
)
from app.policy_context import (
    PolicyContextResolver,
    StarrPolicyMemberLookup,
    UnavailableMemberPolicyLookup,
)
from app.policy_reasoning import (
    PolicyClauseReasoningService,
    create_policy_reasoning_provider,
)
from app.test_hook import test_hook_router
from app.starr_soap import StarrSoapAdapter, UrllibStarrSoapTransport
from app.worker import ClaimProcessingWorker

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings()
    database_engine = None
    if app_settings.database_url is None:
        if app_settings.environment == "production":
            raise RuntimeError(
                "PostgreSQL persistence is required in production"
            )
        logger.warning(
            "CLAIMGRAPH_DATABASE_URL is unset; using in-memory job and audit "
            "stores. Data will not survive application restarts."
        )
        job_store = InMemoryJobStore()
        audit_store = InMemoryReviewAuditStore()
    else:
        try:
            database_engine = create_postgres_engine(
                app_settings.database_url.get_secret_value()
            )
        except (ValueError, SQLAlchemyError):
            raise RuntimeError(
                "Unable to configure PostgreSQL persistence"
            ) from None
        job_store = SQLAlchemyJobStore(database_engine)
        audit_store = SQLAlchemyReviewAuditStore(database_engine)
    identity_repository = (
        SQLAlchemyIdentityRepository(database_engine)
        if database_engine is not None
        else InMemoryIdentityRepository()
    )
    signing_secret = (
        app_settings.auth_token_signing_secret.get_secret_value()
        if app_settings.auth_token_signing_secret is not None
        else secrets.token_urlsafe(48)
    )
    identity_service = IdentityService(
        identity_repository,
        signing_secret,
        app_settings.auth_access_token_lifetime_seconds,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if database_engine is not None:
            app.state.claim_worker.start_recovery()
        try:
            yield
        finally:
            job_service.stop_accepting_submissions()
            await app.state.claim_worker.shutdown(
                app_settings.job_shutdown_grace_seconds
            )
            if database_engine is not None:
                database_engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        debug=app_settings.debug,
        lifespan=lifespan,
        docs_url=None if app_settings.environment == "production" else "/docs",
        redoc_url=None if app_settings.environment == "production" else "/redoc",
        openapi_url=(
            None
            if app_settings.environment == "production"
            else "/openapi.json"
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        _: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        detail = [
            {
                "loc": error.get("loc", ()),
                "msg": "Invalid request value",
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _: Request,
        exc: Exception,
    ) -> JSONResponse:
        logger.error(
            "Unhandled API error; error_type=%s",
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    job_queue = InMemoryJobQueue()
    job_service = ClaimJobService(store=job_store, queue=job_queue)
    project_root = Path(__file__).resolve().parents[2]
    app.state.job_service = job_service
    app.state.job_queue = job_queue
    app.state.database_engine = database_engine
    app.state.environment = app_settings.environment
    app.state.test_hook_enabled = app_settings.test_hook_enabled
    app.state.identity_service = identity_service
    app.state.claims_officer_review_service = ClaimsOfficerReviewService(
        audit_store=audit_store
    )
    soap_adapter = None
    decision_submission_service = None
    if app_settings.effective_starr_soap_base_url is not None:
        soap_adapter = StarrSoapAdapter(
            UrllibStarrSoapTransport(),
            app_settings,
        )
        decision_store = (
            SQLAlchemyDecisionSubmissionStore(database_engine)
            if database_engine is not None
            else InMemoryDecisionSubmissionStore()
        )
        decision_submission_service = CoreDecisionSubmissionService(
            decision_store,
            soap_adapter,
            lease_seconds=app_settings.job_lease_seconds,
        )
    app.state.starr_soap_adapter = soap_adapter
    app.state.core_decision_submission_service = decision_submission_service
    upload_root = app_settings.document_upload_root
    if upload_root is None:
        upload_root = project_root / "data" / "uploads"
    elif not upload_root.is_absolute():
        upload_root = project_root / upload_root
    dataset_service = DatasetService(
        project_root / "data",
        max_document_size_bytes=app_settings.max_document_size_bytes,
        allowed_document_extensions=app_settings.allowed_document_extensions,
        upload_root=upload_root,
    )
    document_processor = DocumentProcessor(
        create_ocr_adapter(app_settings),
        max_document_size_bytes=app_settings.max_document_size_bytes,
        max_document_pages=app_settings.max_document_pages,
        max_image_pixels=app_settings.max_image_pixels,
        allowed_document_extensions=app_settings.allowed_document_extensions,
    )
    app.state.dataset_service = dataset_service
    app.state.document_processor = document_processor
    evidence_extractor = EvidenceExtractor()
    app.state.evidence_extractor = evidence_extractor
    app.state.claim_worker = ClaimProcessingWorker(
        job_service=job_service,
        queue=job_queue,
        dataset_service=dataset_service,
        document_processor=document_processor,
        evidence_extractor=evidence_extractor,
        fraud_signal_service=FraudSignalService(),
        policy_context_resolver=PolicyContextResolver(
            StarrPolicyMemberLookup(soap_adapter)
            if soap_adapter is not None
            else UnavailableMemberPolicyLookup()
        ),
        claim_adjudication_service=ClaimAdjudicationService(),
        policy_reasoning_service=PolicyClauseReasoningService(
            create_policy_reasoning_provider(app_settings)
        ),
        lease_seconds=app_settings.job_lease_seconds,
        recovery_poll_seconds=app_settings.job_recovery_poll_seconds,
        decision_submission_service=decision_submission_service,
        max_processing_attempts=(
            app_settings.document_processing_max_attempts
        ),
    )
    app.include_router(auth_router)
    app.include_router(router)
    if app_settings.test_hook_enabled:
        app.include_router(test_hook_router)
    return app


app = create_app()
