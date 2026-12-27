import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event, Lock
from uuid import uuid4

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from app.claim_adjudication import ClaimAdjudicationService
from app.auth.models import UserRole
from app.core_decisions import (
    CoreDecisionSubmissionService,
    DecisionSubmission,
)
from app.claims_officer_review import (
    OfficerDecision,
    ReviewAuditRecord,
)
from app.core.config import Settings
from app.dataset.models import ClaimManifest
from app.dataset.service import DatasetService
from app.document_processing.models import ClaimProcessingResult
from app.document_processing.ocr import create_ocr_adapter
from app.document_processing.processor import DocumentProcessor
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalService
from app.jobs import JobState
from app.schemas import ClaimEvaluationRequest
from app.main import create_app
from app.persistence import (
    SQLAlchemyDecisionSubmissionStore,
    SQLAlchemyReviewAuditStore,
)
from app.policy_context import (
    PolicyContextResolver,
    UnavailableMemberPolicyLookup,
)
from app.policy_reasoning import PolicyClauseReasoningService
from app.rules import RulesVersion
from app.starr_soap import CoreDecision, StarrClaimStatus
from app.worker import ClaimProcessingWorker


def _configured_test_database_url() -> str:
    database_url = os.getenv("CLAIMGRAPH_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("CLAIMGRAPH_TEST_DATABASE_URL is not configured")
    parsed_url = make_url(database_url)
    if parsed_url.get_backend_name() != "postgresql":
        pytest.skip("CLAIMGRAPH_TEST_DATABASE_URL must target PostgreSQL")
    if not parsed_url.database or not re.search(
        r"(?:^|[_-])test(?:$|[_-])",
        parsed_url.database.casefold(),
    ):
        pytest.skip(
            "Use a dedicated PostgreSQL database whose name contains 'test'"
        )
    return database_url


def _migrate_test_database(database_url: str) -> set[str]:
    backend_root = Path(__file__).resolve().parents[1]
    alembic_config = Config(str(backend_root / "alembic.ini"))
    alembic_config.set_main_option(
        "script_location",
        str(backend_root / "migrations"),
    )
    alembic_config.set_main_option(
        "sqlalchemy.url",
        database_url.replace("%", "%%"),
    )
    command.upgrade(alembic_config, "head")

    engine = create_engine(database_url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _write_claim_fixture(
    root: Path,
    claim_id: str,
    policy_number: str,
) -> None:
    claim_directory = root / "claims" / claim_id
    claim_directory.mkdir(parents=True)
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text(
        (72, 72),
        "Patient Name: Integration Test\nInvoice Number: ITEST-001",
    )
    document.save(claim_directory / "bill.pdf")
    document.close()
    (root / "claims_index.json").write_text(
        json.dumps(
            [
                {
                    "claim_id": claim_id,
                    "policy_number": policy_number,
                    "files": ["bill.pdf"],
                }
            ]
        ),
        encoding="utf-8",
    )


def _install_fixture_worker(
    app,
    settings: Settings,
    dataset_root: Path,
    document_processor: DocumentProcessor | None = None,
) -> None:
    app.state.claim_worker = ClaimProcessingWorker(
        job_service=app.state.job_service,
        queue=app.state.job_queue,
        dataset_service=DatasetService(dataset_root),
        document_processor=document_processor
        or DocumentProcessor(create_ocr_adapter(settings)),
        evidence_extractor=EvidenceExtractor(),
        fraud_signal_service=FraudSignalService(),
        policy_context_resolver=PolicyContextResolver(
            UnavailableMemberPolicyLookup()
        ),
        claim_adjudication_service=ClaimAdjudicationService(),
        policy_reasoning_service=PolicyClauseReasoningService(),
        lease_seconds=settings.job_lease_seconds,
        recovery_poll_seconds=settings.job_recovery_poll_seconds,
    )


class SlowDocumentProcessor(DocumentProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self._lock = Lock()

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        with self._lock:
            self.calls += 1
        time.sleep(0.35)
        return super().process_claim(claim)


class PausedDocumentProcessor(DocumentProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.started = Event()
        self.resume = Event()
        self.finished = Event()

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        self.started.set()
        try:
            if not self.resume.wait(timeout=10):
                raise TimeoutError("test processor was not resumed")
            return super().process_claim(claim)
        finally:
            self.finished.set()


def test_postgres_job_result_and_officer_audit_survive_app_restart(
    tmp_path: Path,
) -> None:
    database_url = _configured_test_database_url()
    tables = _migrate_test_database(database_url)
    assert {"claim_jobs", "claim_review_audit"} <= tables
    engine = create_engine(database_url)
    try:
        assert "rules_version" in {
            column["name"]
            for column in inspect(engine).get_columns("claim_jobs")
        }
    finally:
        engine.dispose()

    settings = Settings(
        database_url=SecretStr(database_url),
        auth_token_signing_secret=SecretStr(
            "integration-auth-signing-secret-2026-7f6a3d8e"
        ),
        ocr_engine="unavailable",
    )
    claim_id = f"ITEST_{uuid4().hex}"
    policy_number = f"POL_ITEST_{uuid4().hex}"
    _write_claim_fixture(tmp_path, claim_id, policy_number)

    app = create_app(settings)
    _install_fixture_worker(app, settings, tmp_path)
    status_url = ""
    saved_result = None
    job_id = ""
    reviewer_id = f"reviewer-{uuid4().hex}"
    reviewer_password = "Integration-Test-Account-2026!"
    admin = app.state.identity_service.create_user(
        f"admin-{uuid4().hex}",
        reviewer_password,
        UserRole.ADMIN,
    )
    reviewer = app.state.identity_service.create_user(
        reviewer_id,
        reviewer_password,
        UserRole.CLAIMS_OFFICER,
    )
    app.state.identity_service.grant_claim_access(
        reviewer.user_id,
        claim_id,
        admin.user_id,
    )
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "username": reviewer_id,
                "password": reviewer_password,
            },
        )
        assert login.status_code == 200
        original_access_token = login.json()["access_token"]
        client.headers.update(
            {"Authorization": f"Bearer {original_access_token}"}
        )
        submission = client.post(
            "/api/eval/claims",
            json={
                "claim_id": claim_id,
                "policy_number": policy_number,
                "files": ["bill.pdf"],
                "network": False,
            },
        )
        assert submission.status_code == 202
        job_id = submission.json()["job_id"]
        status_url = submission.json()["status_url"]

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status_response = client.get(status_url)
            assert status_response.status_code == 200
            state = status_response.json()["status"]
            if state not in {JobState.QUEUED.value, JobState.PROCESSING.value}:
                break
            time.sleep(0.05)

        assert state == JobState.READY.value
        completed_job = app.state.job_service.get(job_id)
        assert completed_job is not None
        assert completed_job.result is not None
        assert completed_job.result.evidence.claim_id == claim_id
        saved_result = jsonable_encoder(completed_job.result)

        packet_response = client.get(
            f"/api/eval/claims/{job_id}/review"
        )
        assert packet_response.status_code == 200
        decision_response = client.post(
            f"/api/eval/claims/{job_id}/review",
            json={
                "claim_id": claim_id,
                "decision": "query",
            },
        )
        assert decision_response.status_code == 201
        audit_record_id = decision_response.json()["record_id"]
        logout = client.post("/api/auth/logout")
        assert logout.status_code == 204
        assert client.get("/api/auth/me").status_code == 401

    restarted_app = create_app(settings)
    _install_fixture_worker(restarted_app, settings, tmp_path)
    restored_reviewer = restarted_app.state.identity_service.get_user(
        reviewer.user_id
    )
    assert restored_reviewer is not None
    assert restored_reviewer.role is UserRole.CLAIMS_OFFICER
    assert restarted_app.state.identity_service.has_claim_access(
        reviewer.user_id,
        claim_id,
    )
    with TestClient(restarted_app) as restarted_client:
        old_token_status = restarted_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {original_access_token}"},
        )
        assert old_token_status.status_code == 401
        login = restarted_client.post(
            "/api/auth/login",
            json={
                "username": reviewer_id,
                "password": reviewer_password,
            },
        )
        assert login.status_code == 200
        restarted_client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        restored_status = restarted_client.get(status_url)
        assert restored_status.status_code == 200
        assert restored_status.json()["status"] == JobState.READY.value

        restored_job = restarted_app.state.job_service.get(job_id)
        assert restored_job is not None
        assert restored_job.attempt_count == 1
        assert restored_job.progress_stage == "complete"
        assert restored_job.progress_completed == restored_job.progress_total
        assert restored_job.result is not None
        assert jsonable_encoder(restored_job.result) == saved_result

        restored_history = restarted_client.get(
            f"/api/eval/claims/{job_id}/review/history"
        )
        assert restored_history.status_code == 200
        history = restored_history.json()
        assert len(history) == 1
        assert history[0]["record_id"] == audit_record_id
        assert history[0]["claim_id"] == claim_id
        assert history[0]["reviewer_id"] == reviewer_id
        assert history[0]["decision"] == "query"


def test_postgres_uploaded_documents_survive_queue_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(
        database_url=SecretStr(database_url),
        auth_token_signing_secret=SecretStr(
            "integration-auth-signing-secret-2026-7f6a3d8e"
        ),
        ocr_engine="unavailable",
        document_upload_root=tmp_path / "durable-uploads",
    )
    app = create_app(settings)
    client = TestClient(app)
    admin_username = f"upload-admin-{uuid4().hex}"
    admin_password = "Integration-Upload-Admin-2026!"
    app.state.identity_service.create_user(
        admin_username,
        admin_password,
        UserRole.ADMIN,
    )
    login = client.post(
        "/api/auth/login",
        json={
            "username": admin_username,
            "password": admin_password,
        },
    )
    assert login.status_code == 200
    client.headers.update(
        {"Authorization": f"Bearer {login.json()['access_token']}"}
    )

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    pdf = pymupdf.open()
    page = pdf.new_page(width=400, height=400)
    page.insert_text(
        (20, 20),
        "Hospital Bill Invoice Number: INT-1",
    )
    page.insert_text((20, 40), "Admission Date: 2027-01-03")
    content = pdf.tobytes()
    pdf.close()
    claim_id = f"UPLOAD_RECOVERY_{uuid4().hex}"
    submission = client.post(
        f"/api/claims/{claim_id}/documents",
        data={"policy_number": f"POL_{uuid4().hex}", "network": "true"},
        files=[("files", ("recovery-bill.pdf", content, "application/pdf"))],
    )
    assert submission.status_code == 202
    job_id = submission.json()["job_id"]
    queued_job = app.state.job_service.get(job_id)
    assert queued_job is not None
    assert queued_job.rules_version.value == "m7"
    assert queued_job.request.files[0].startswith("upload:")

    client.close()
    app.state.database_engine.dispose()

    restarted_app = create_app(settings)
    restarted_app.state.claim_worker.process_queued_job(job_id)
    recovered = restarted_app.state.job_service.get(job_id)
    assert recovered is not None
    assert recovered.state is JobState.READY
    assert recovered.rules_version is queued_job.rules_version
    assert recovered.attempt_count == 1
    assert recovered.result is not None
    assert recovered.result.page_classifications[0].source_filename == (
        "recovery-bill.pdf"
    )
    assert recovered.result.page_classifications[0].document_type.value == "bill"
    restarted_app.state.database_engine.dispose()


def test_postgres_migration_creates_required_tables() -> None:
    database_url = _configured_test_database_url()
    tables = _migrate_test_database(database_url)

    assert {
        "claim_jobs",
        "claim_review_audit",
        "core_decision_submissions",
        "auth_users",
        "claim_user_access",
        "auth_revoked_tokens",
        "alembic_version",
    } <= tables
    engine = create_engine(database_url)
    try:
        job_columns = {
            column["name"]
            for column in inspect(engine).get_columns("claim_jobs")
        }
    finally:
        engine.dispose()
    assert {
        "lease_owner",
        "lease_token",
        "lease_expires_at",
        "attempt_count",
        "progress_stage",
        "progress_completed",
        "progress_total",
    } <= job_columns


def test_postgres_core_decision_request_recovers_after_restart() -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(
        database_url=SecretStr(database_url),
        ocr_engine="unavailable",
        job_lease_seconds=1.0,
    )
    interrupted_app = create_app(settings)
    store = SQLAlchemyDecisionSubmissionStore(
        interrupted_app.state.database_engine
    )
    audit_record = ReviewAuditRecord(
        record_id=str(uuid4()),
        claim_id="CLM_CORE_RESTART",
        reviewer_id="integration-officer",
        timestamp=datetime.now(timezone.utc),
        decision=OfficerDecision.APPROVE,
        reason=None,
        automated_recommendation=OfficerDecision.APPROVE,
        overrides_automated_recommendation=False,
    )
    pending = DecisionSubmission(
        submission_id=str(uuid4()),
        audit_record_id=audit_record.record_id,
        request_id=uuid4(),
        claim_id="CLM_CORE_RESTART",
        decision=CoreDecision.APPROVE,
        payable_amount=Decimal("125.00"),
        remarks="Officer approved.",
        status="queued",
        reconciliation_required=False,
        attempts=0,
    )
    SQLAlchemyReviewAuditStore(
        interrupted_app.state.database_engine
    ).append_with_submission(audit_record, pending)
    queued = store.get(pending.submission_id)
    assert queued is not None
    claimed = store.claim(queued.submission_id, "stopped-worker", 1.0)
    assert claimed is not None and claimed.lease_token is not None
    assert store.begin_submission(
        queued.submission_id,
        claimed.lease_token,
    )
    interrupted_app.state.database_engine.dispose()
    time.sleep(1.1)

    restarted_app = create_app(settings)
    restarted_store = SQLAlchemyDecisionSubmissionStore(
        restarted_app.state.database_engine
    )

    class ReconciledCore:
        def get_claim_status(self, claim_id: str) -> StarrClaimStatus:
            assert claim_id == "CLM_CORE_RESTART"
            return StarrClaimStatus(
                status="ACCEPTED",
                reference_number="CORE-RESTART-REF",
                payable_amount=Decimal("120.00"),
            )

        def submit_claim_decision(self, submission):
            raise AssertionError(
                "A recovered submission must reconcile before retrying"
            )

    service = CoreDecisionSubmissionService(
        restarted_store,
        ReconciledCore(),
        lease_seconds=1,
    )
    assert queued.submission_id in service.recoverable_ids()
    service.process(queued.submission_id)
    recovered = service.get(queued.submission_id)

    assert recovered is not None
    assert recovered.status == "submitted"
    assert recovered.request_id == queued.request_id
    assert recovered.core_reference_number == "CORE-RESTART-REF"
    assert recovered.core_status == "ACCEPTED"
    assert recovered.core_payable_amount == Decimal("120.00")
    restarted_app.state.database_engine.dispose()


def test_postgres_core_decision_outbox_has_one_concurrent_lease_holder() -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(database_url=SecretStr(database_url))
    app = create_app(settings)
    first_store = SQLAlchemyDecisionSubmissionStore(app.state.database_engine)
    second_store = SQLAlchemyDecisionSubmissionStore(app.state.database_engine)
    audit_record = ReviewAuditRecord(
        record_id=str(uuid4()),
        claim_id="CLM_CORE_CONCURRENT",
        reviewer_id="integration-officer",
        timestamp=datetime.now(timezone.utc),
        decision=OfficerDecision.QUERY,
        reason=None,
        automated_recommendation=OfficerDecision.QUERY,
        overrides_automated_recommendation=False,
    )
    pending = DecisionSubmission(
        submission_id=str(uuid4()),
        audit_record_id=audit_record.record_id,
        request_id=uuid4(),
        claim_id="CLM_CORE_CONCURRENT",
        decision=CoreDecision.QUERY,
        payable_amount=None,
        remarks="",
        status="queued",
        reconciliation_required=False,
        attempts=0,
    )
    SQLAlchemyReviewAuditStore(app.state.database_engine).append_with_submission(
        audit_record,
        pending,
    )
    queued = first_store.get(pending.submission_id)
    assert queued is not None
    barrier = Barrier(3)

    def claim(store: SQLAlchemyDecisionSubmissionStore):
        barrier.wait()
        return store.claim(queued.submission_id, str(uuid4()), 5)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(claim, first_store)
            second = executor.submit(claim, second_store)
            barrier.wait()
            results = (first.result(timeout=10), second.result(timeout=10))
        assert sum(result is not None for result in results) == 1
    finally:
        app.state.database_engine.dispose()


def test_postgres_recovers_queued_and_expired_processing_jobs(
    tmp_path: Path,
) -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(
        database_url=SecretStr(database_url),
        ocr_engine="unavailable",
        job_lease_seconds=1,
        job_recovery_poll_seconds=0.05,
    )
    claim_id = f"ITEST_{uuid4().hex}"
    policy_number = f"POL_ITEST_{uuid4().hex}"
    _write_claim_fixture(tmp_path, claim_id, policy_number)

    interrupted_app = create_app(settings)
    request = ClaimEvaluationRequest(
        claim_id=claim_id,
        policy_number=policy_number,
        files=["bill.pdf"],
        network=False,
    )
    queued_job = interrupted_app.state.job_service.submit(request)
    expired_job = interrupted_app.state.job_service.submit(request)
    interrupted_claim = interrupted_app.state.job_service.claim_for_processing(
        expired_job.job_id,
        "crashed-worker",
        0.05,
    )
    assert interrupted_claim is not None
    assert interrupted_claim.state is JobState.PROCESSING
    interrupted_app.state.database_engine.dispose()
    time.sleep(0.1)

    restarted_app = create_app(settings)
    _install_fixture_worker(restarted_app, settings, tmp_path)
    with TestClient(restarted_app):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            queued_restored = restarted_app.state.job_service.get(
                queued_job.job_id
            )
            expired_restored = restarted_app.state.job_service.get(
                expired_job.job_id
            )
            if (
                queued_restored is not None
                and expired_restored is not None
                and queued_restored.state is JobState.READY
                and expired_restored.state is JobState.READY
            ):
                break
            time.sleep(0.05)

    assert queued_restored is not None
    assert queued_restored.state is JobState.READY
    assert queued_restored.attempt_count == 1
    assert queued_restored.progress_stage == "complete"
    assert expired_restored is not None
    assert expired_restored.state is JobState.READY
    assert expired_restored.attempt_count == 2
    assert expired_restored.progress_stage == "complete"
    assert queued_restored.result is not None
    assert expired_restored.result is not None


def test_postgres_concurrent_workers_claim_one_job_once(
    tmp_path: Path,
) -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(
        database_url=SecretStr(database_url),
        ocr_engine="unavailable",
        job_lease_seconds=3,
    )
    claim_id = f"ITEST_{uuid4().hex}"
    policy_number = f"POL_ITEST_{uuid4().hex}"
    _write_claim_fixture(tmp_path, claim_id, policy_number)

    first_app = create_app(settings)
    second_app = create_app(settings)
    processor = SlowDocumentProcessor()
    _install_fixture_worker(first_app, settings, tmp_path, processor)
    _install_fixture_worker(second_app, settings, tmp_path, processor)
    queued = first_app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id=claim_id,
            policy_number=policy_number,
            files=["bill.pdf"],
            network=False,
        )
    )

    barrier = Barrier(3)

    def process(worker_app) -> None:
        barrier.wait()
        worker_app.state.claim_worker.process_queued_job(queued.job_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(process, first_app)
            second = executor.submit(process, second_app)
            barrier.wait()
            first.result(timeout=30)
            second.result(timeout=30)

        completed = first_app.state.job_service.get(queued.job_id)
        assert completed is not None
        assert completed.state is JobState.READY
        assert completed.result is not None
        assert processor.calls == 1
    finally:
        first_app.state.database_engine.dispose()
        second_app.state.database_engine.dispose()


def test_postgres_transient_document_retry_preserves_pinned_version() -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    app = create_app(Settings(database_url=SecretStr(database_url)))
    service = app.state.job_service
    queued = service.submit(
        ClaimEvaluationRequest(
            claim_id=f"ITEST_RETRY_{uuid4().hex}",
            policy_number=f"POL_RETRY_{uuid4().hex}",
            files=["bill.pdf"],
            network=False,
        ),
        rules_version=RulesVersion.M7,
    )
    first = service.claim_for_processing(
        queued.job_id,
        "retry-worker-one",
        5,
    )
    assert first is not None
    requeued = service.retry_claimed(
        queued.job_id,
        first.lease_token,
        "TransientDocumentProcessingError",
    )
    assert requeued is not None
    assert requeued.state is JobState.QUEUED
    assert requeued.rules_version is queued.rules_version
    assert requeued.attempt_count == 1

    second = service.claim_for_processing(
        queued.job_id,
        "retry-worker-two",
        5,
    )
    assert second is not None
    assert second.rules_version is queued.rules_version
    assert second.attempt_count == 2
    assert service.retry_claimed(
        queued.job_id,
        first.lease_token,
        "stale worker retry",
    ) is None
    app.state.database_engine.dispose()


def test_postgres_shutdown_timeout_recovers_job_after_restart(
    tmp_path: Path,
) -> None:
    database_url = _configured_test_database_url()
    _migrate_test_database(database_url)
    settings = Settings(
        database_url=SecretStr(database_url),
        ocr_engine="unavailable",
        job_lease_seconds=0.4,
        job_recovery_poll_seconds=0.02,
        job_shutdown_grace_seconds=0.05,
    )
    claim_id = f"ITEST_{uuid4().hex}"
    policy_number = f"POL_ITEST_{uuid4().hex}"
    _write_claim_fixture(tmp_path, claim_id, policy_number)

    interrupted_app = create_app(settings)
    paused_processor = PausedDocumentProcessor()
    _install_fixture_worker(
        interrupted_app,
        settings,
        tmp_path,
        paused_processor,
    )
    queued = interrupted_app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id=claim_id,
            policy_number=policy_number,
            files=["bill.pdf"],
            network=False,
        )
    )

    try:
        with TestClient(interrupted_app):
            assert paused_processor.started.wait(timeout=10)
    finally:
        paused_processor.resume.set()

    assert paused_processor.finished.wait(timeout=10)
    interrupted = interrupted_app.state.job_service.get(queued.job_id)
    assert interrupted is not None
    assert interrupted.state is JobState.PROCESSING
    assert interrupted.result is None

    recovery_deadline = time.monotonic() + 5
    while (
        queued.job_id
        not in interrupted_app.state.job_service.recoverable_job_ids()
        and time.monotonic() < recovery_deadline
    ):
        time.sleep(0.02)
    assert (
        queued.job_id
        in interrupted_app.state.job_service.recoverable_job_ids()
    )

    restarted_app = create_app(settings)
    _install_fixture_worker(restarted_app, settings, tmp_path)
    with TestClient(restarted_app):
        deadline = time.monotonic() + 30
        recovered = None
        while time.monotonic() < deadline:
            recovered = restarted_app.state.job_service.get(queued.job_id)
            if recovered is not None and recovered.state is JobState.READY:
                break
            time.sleep(0.05)

    assert recovered is not None
    assert recovered.state is JobState.READY
    assert recovered.result is not None
    assert recovered.result.evidence.claim_id == claim_id
