from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import os
from types import SimpleNamespace
import time
from uuid import uuid4

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adjudication import (
    AdjudicationContext,
    AdjudicationResult,
    Decision,
    PolicyProduct,
)
from app.claim_adjudication import ClaimAdjudicationOutcome
from app.auth.models import UserRole
from app.claims_officer_review import OfficerDecision
from app.core.config import Settings
from app.core_decisions import (
    CoreDecisionSubmissionService,
    DecisionSubmission,
    InMemoryDecisionSubmissionStore,
)
from app.document_processing.models import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    PageProcessingResult,
)
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import (
    FraudSignal,
    FraudSignalReport,
    FraudSignalType,
    SignalClassification,
    SignalProvenance,
    SignalSeverity,
)
from app.jobs import (
    ClaimJobResult,
    ClaimJobService,
    InMemoryJobQueue,
    InMemoryJobStore,
    Job,
)
from app.main import create_app
from app.policy_context import PolicyContextResolution, PolicyContextStatus
from app.policy_reasoning import (
    ClauseReasoningDraft,
    PolicyClauseReasoningService,
    PolicyReasoningDraft,
    PolicyReasoningPrompt,
    PolicyReasoningStatus,
)
from app.rules import ClaimType, RulesVersion
from app.schemas import ClaimEvaluationRequest, JobState
from app.starr_soap import CoreDecision


_API_TEST_PASSWORD = "ClaimGraph-Test-Account-2026!"
_TEST_RUN_ID = uuid4().hex


def _test_username(prefix: str) -> str:
    return f"{prefix}-{_TEST_RUN_ID}"


def _authenticated_client(
    app: FastAPI,
    *,
    username: str = os.getenv(
        "CLAIMGRAPH_TEST_ADMIN_USERNAME",
        "test-admin",
    ),
    password: str = os.getenv(
        "CLAIMGRAPH_TEST_ADMIN_PASSWORD",
        _API_TEST_PASSWORD,
    ),
    raise_server_exceptions: bool = True,
) -> TestClient:
    client = TestClient(
        app,
        raise_server_exceptions=raise_server_exceptions,
    )
    bootstrap = client.post(
        "/api/auth/bootstrap-admin",
        json={"username": username, "password": password},
    )
    if bootstrap.status_code == 409:
        login_username = os.getenv("CLAIMGRAPH_TEST_ADMIN_USERNAME")
        login_password = os.getenv("CLAIMGRAPH_TEST_ADMIN_PASSWORD")
        assert login_username and login_password, (
            "CLAIMGRAPH_TEST_ADMIN_USERNAME and "
            "CLAIMGRAPH_TEST_ADMIN_PASSWORD must be set when the test "
            "Admin account already exists"
        )
    else:
        assert bootstrap.status_code == 201
        login_username = username
        login_password = password

    login = client.post(
        "/api/auth/login",
        json={"username": login_username, "password": login_password},
    )
    assert login.status_code == 200
    client.headers.update(
        {"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    return client


def test_authenticated_client_reuses_existing_admin_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    password = uuid4().hex
    username = _test_username("test-admin")
    bootstrap_client = TestClient(app)
    bootstrap = bootstrap_client.post(
        "/api/auth/bootstrap-admin",
        json={"username": username, "password": password},
    )
    assert bootstrap.status_code == 201
    monkeypatch.setenv("CLAIMGRAPH_TEST_ADMIN_USERNAME", username)
    monkeypatch.setenv("CLAIMGRAPH_TEST_ADMIN_PASSWORD", password)

    client = _authenticated_client(app, username=username)

    assert client.headers["Authorization"].startswith("Bearer ")
    assert client.get("/api/admin/audit-events").status_code == 200


def _login_client(
    app: FastAPI,
    username: str,
    password: str = _API_TEST_PASSWORD,
) -> TestClient:
    client = TestClient(app)
    login = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200
    client.headers.update(
        {"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    return client


def _pdf_bytes(text: str) -> bytes:
    pdf = pymupdf.open()
    page = pdf.new_page(width=400, height=400)
    if text:
        page.insert_text((20, 20), text)
    content = pdf.tobytes()
    pdf.close()
    return content


def test_health() -> None:
    client = TestClient(create_app())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_policy_catalog_is_read_only_source_grounded_and_authenticated() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    anonymous = TestClient(app)
    assert anonymous.get("/api/policies").status_code == 401

    admin = _authenticated_client(app)
    officer_username = _test_username("policy-browser.officer")
    officer_created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer = _login_client(app, officer_username)

    for client in (admin, officer):
        response = client.get("/api/policies")
        assert response.status_code == 200
        catalog = response.json()
        assert catalog["catalog_title"] == (
            "ClaimGraph source-grounded policy clause inventory"
        )
        assert {policy["product_name"] for policy in catalog["policies"]} == {
            "Starr Senior Care",
            "Starr Family Floater",
            "Starr Smart Health",
        }
        assert all(
            rule["source_document"]
            and rule["clause_number"]
            and rule["pdf_page"] >= 1
            for policy in catalog["policies"]
            for rule in policy["rules"]
        )
        assert catalog["rules_versions"] == [
            {
                "version": "m6",
                "admission_date_before": "2027-01-01",
            },
            {
                "version": "m7",
                "admission_date_on_or_after": "2027-01-01",
            },
            {
                "version": "unresolved",
                "condition": "Admission date is unavailable or ambiguous.",
            },
        ]
    assert officer_created.status_code == 201


def test_test_hook_is_not_registered_when_disabled() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    client = TestClient(app)

    response = client.get("/api/eval/claims/CLM001/status")
    submission = client.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": True,
        },
    )

    assert response.status_code == 404
    assert submission.status_code == 401


def test_authenticated_multi_document_upload_queues_and_persists_page_results(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url=None,
            document_upload_root=tmp_path / "uploads",
        )
    )
    client = _authenticated_client(app)

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    submission = client.post(
        "/api/claims/CLM-UPLOAD-1/documents",
        data={"network": "true"},
        files=[
            (
                "files",
                ("hospital-bill.pdf", _pdf_bytes(
                    "Hospital Bill Invoice Number INV-1 Total Billed"
                ), "application/pdf"),
            ),
            (
                "files",
                ("discharge.pdf", _pdf_bytes(
                    "Discharge Summary Discharge Date Final Diagnosis"
                ), "application/pdf"),
            ),
            (
                "files",
                ("uncertain.pdf", _pdf_bytes("short"), "application/pdf"),
            ),
        ],
    )

    assert submission.status_code == 202
    status_url = submission.json()["status_url"]
    job_id = submission.json()["job_id"]
    queued_job = app.state.job_service.get(job_id)
    assert queued_job is not None
    assert queued_job.state is JobState.QUEUED
    assert queued_job.progress_stage == "documents"
    assert queued_job.progress_completed == 1

    app.state.claim_worker.process_queued_job(job_id)
    status_response = client.get(status_url)

    assert status_response.status_code == 200
    payload = status_response.json()
    assert payload["status"] == "ready"
    assert payload["attempt_count"] == 1
    assert payload["progress_stage"] == "complete"
    assert {
        (page["source_filename"], page["document_type"])
        for page in payload["page_classifications"]
    } == {
        ("hospital-bill.pdf", "bill"),
        ("discharge.pdf", "discharge_summary"),
        ("uncertain.pdf", "other"),
    }
    uncertain = next(
        page
        for page in payload["page_classifications"]
        if page["source_filename"] == "uncertain.pdf"
    )
    assert uncertain["uncertain"]
    bill = next(
        page
        for page in payload["page_classifications"]
        if page["source_filename"] == "hospital-bill.pdf"
    )
    assert bill["page_number"] == 1
    assert bill["extraction_method"] == "pdf_text"
    assert "extraction_confidence" in bill
    assert any(
        "uncertain.pdf page 1" in reason
        for reason in app.state.job_service.get(job_id)
        .result.unresolved_reasons
    )
    review = client.get(f"{status_url}/review")
    assert review.status_code == 200
    assert len(review.json()["page_classifications"]) == 3

    preview = client.get(
        f"/api/eval/claims/{job_id}/documents/hospital-bill.pdf"
    )
    unknown_document = client.get(
        f"/api/eval/claims/{job_id}/documents/not-part-of-this-claim.pdf"
    )
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.headers["content-disposition"].startswith("inline;")
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.content.startswith(b"%PDF-")
    assert unknown_document.status_code == 404

    officer_username = _test_username("preview-unassigned")
    created_officer = client.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer = _login_client(app, officer_username)
    assert created_officer.status_code == 201
    assert officer.get(
        f"/api/eval/claims/{job_id}/documents/hospital-bill.pdf"
    ).status_code == 404
    assert TestClient(app).get(
        f"/api/eval/claims/{job_id}/documents/hospital-bill.pdf"
    ).status_code == 401


def test_upload_requires_authentication_and_rejects_unsafe_or_invalid_files(
    tmp_path,
) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url=None,
            document_upload_root=tmp_path / "uploads",
        )
    )
    anonymous = TestClient(app)
    unauthorized = anonymous.post(
        "/api/claims/CLM-UPLOAD-2/documents",
        data={"policy_number": "POL-UPLOAD-2"},
        files=[("files", ("bill.pdf", _pdf_bytes("invoice"), "application/pdf"))],
    )
    assert unauthorized.status_code == 401

    client = _authenticated_client(app)
    unsafe_name = client.post(
        "/api/claims/CLM-UPLOAD-2/documents",
        data={"policy_number": "POL-UPLOAD-2"},
        files=[("files", ("../bill.pdf", _pdf_bytes("invoice"), "application/pdf"))],
    )
    invalid_content = client.post(
        "/api/claims/CLM-UPLOAD-2/documents",
        data={"policy_number": "POL-UPLOAD-2"},
        files=[("files", ("bill.pdf", b"not a pdf", "application/pdf"))],
    )

    assert unsafe_name.status_code == 422
    assert invalid_content.status_code == 422


def test_upload_obeys_claim_assignment_access(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url=None,
            document_upload_root=tmp_path / "uploads",
        )
    )
    admin = _authenticated_client(app)
    officer_username = _test_username("upload.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = created.json()["user_id"]
    admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": "CLM-UPLOAD-A"},
    )
    officer = _login_client(app, officer_username)

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    document = (
        "bill.pdf",
        _pdf_bytes("Hospital Bill Invoice Number INV-1 Total Billed"),
        "application/pdf",
    )
    denied = officer.post(
        "/api/claims/CLM-UPLOAD-B/documents",
        data={"policy_number": "POL-UPLOAD-B"},
        files=[("files", document)],
    )
    allowed = officer.post(
        "/api/claims/CLM-UPLOAD-A/documents",
        data={"policy_number": "POL-UPLOAD-A"},
        files=[("files", document)],
    )

    assert denied.status_code == 404
    assert allowed.status_code == 202


def test_test_hook_api_preserves_exact_request_and_response_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAIMGRAPH_TEST_HOOK_ENABLED", "true")
    app = create_app(Settings(_env_file=None, database_url=None))
    client = TestClient(app)

    def submit_without_preflight(request: ClaimEvaluationRequest) -> Job:
        return app.state.job_service.submit(
            request,
            rules_version=RulesVersion.M7,
        )

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "submit_claim",
        submit_without_preflight,
    )
    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    request_payload = {
        "claim_id": "CLM001",
        "policy_number": "POL-001",
        "files": ["scan_01.pdf"],
        "network": True,
    }

    submission = client.post("/api/eval/claims", json=request_payload)

    assert set(request_payload) == {
        "claim_id",
        "policy_number",
        "files",
        "network",
    }
    assert submission.status_code == 202
    assert submission.json() == {
        "status_url": "/api/eval/claims/CLM001/status",
    }
    assert set(submission.json()) == {"status_url"}

    status_url = submission.json()["status_url"]
    queued_response = client.get(status_url)
    assert queued_response.status_code == 200
    assert queued_response.json() == {
        "status": "queued",
        "result": None,
    }

    job = app.state.job_service.latest_for_claim("CLM001")
    assert job is not None
    app.state.job_service.mark_processing(job.job_id)
    evidence = _sample_evidence().model_copy(
        update={
            "claim_id": "CLM001",
            "patient_names": [
                EvidenceCandidate(
                    field_name=EvidenceField.PATIENT_NAME,
                    extracted_value="Example Patient",
                    normalized_value="example patient",
                    original_text="Patient Name: Example Patient",
                    supporting_text="Patient Name: Example Patient",
                    source_filename="discharge.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ],
            "admission_dates": [
                EvidenceCandidate(
                    field_name=EvidenceField.ADMISSION_DATE,
                    extracted_value="2027-01-01",
                    normalized_value="2027-01-01",
                    original_text="Admission Date: 2027-01-01",
                    supporting_text="Admission Date: 2027-01-01",
                    source_filename="discharge.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ],
            "discharge_dates": [
                EvidenceCandidate(
                    field_name=EvidenceField.DISCHARGE_DATE,
                    extracted_value="2027-01-02",
                    normalized_value="2027-01-02",
                    original_text="Discharge Date: 2027-01-02",
                    supporting_text="Discharge Date: 2027-01-02",
                    source_filename="discharge.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ],
            "diagnoses": [
                EvidenceCandidate(
                    field_name=EvidenceField.DIAGNOSIS,
                    extracted_value="Example diagnosis",
                    normalized_value="example diagnosis",
                    original_text="Diagnosis: Example diagnosis",
                    supporting_text="Diagnosis: Example diagnosis",
                    source_filename="discharge.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ],
            "total_billed": [
                EvidenceCandidate(
                    field_name=EvidenceField.TOTAL_BILLED,
                    extracted_value="50000",
                    normalized_value="50000",
                    original_text="Total Billed: 50000",
                    supporting_text="Total Billed: 50000",
                    source_filename="bill.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ],
        }
    )
    adjudication = _sample_adjudication(evidence)
    assert adjudication.adjudication_result is not None
    adjudication = replace(
        adjudication,
        adjudication_result=replace(
            adjudication.adjudication_result,
            payable_amount=Decimal("50000"),
        ),
    )
    app.state.job_service.mark_ready(
        job.job_id,
        ClaimJobResult(
            evidence=evidence,
            fraud_signals=FraudSignalReport(
                claim_id="CLM001",
                signals=(
                    FraudSignal(
                        signal_type=FraudSignalType.FINANCIAL_DISCREPANCY,
                        severity=SignalSeverity.MEDIUM,
                        classification=(
                            SignalClassification.CONFIRMED_INCONSISTENCY
                        ),
                        reason="A planted financial mismatch requires review.",
                        supporting_evidence=(),
                    ),
                ),
            ),
            adjudication=adjudication,
            claim_type=ClaimType.DAY_CARE,
        ),
    )

    ready_response = client.get(status_url)

    assert ready_response.status_code == 200
    body = ready_response.json()
    assert set(body) == {"status", "result"}
    assert body["status"] == "ready"
    result = body["result"]
    assert set(result) == {
        "decision",
        "payable_amount",
        "fields",
        "fraud_flags",
        "claim_type",
    }
    assert set(result["fields"]) == {
        "patient_name",
        "admission_date",
        "discharge_date",
        "diagnosis",
        "total_billed",
    }
    assert result == {
        "decision": "approve",
        "payable_amount": 50000,
        "fields": {
            "patient_name": "Example Patient",
            "admission_date": "2027-01-01",
            "discharge_date": "2027-01-02",
            "diagnosis": "Example diagnosis",
            "total_billed": 50000,
        },
        "fraud_flags": ["total_mismatch"],
        "claim_type": "daycare",
    }
    ordinary_status = client.get(
        f"/api/eval/claims/{job.job_id}"
    )
    assert ordinary_status.status_code == 401


def test_test_hook_rejects_unknown_network_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAIMGRAPH_TEST_HOOK_ENABLED", "true")
    app = create_app(Settings(_env_file=None, database_url=None))
    client = TestClient(app)

    response = client.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": None,
        },
    )

    assert response.status_code == 422


def test_ordinary_submission_preserves_unknown_network_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CLAIMGRAPH_TEST_HOOK_ENABLED", raising=False)
    app = create_app(Settings(_env_file=None, database_url=None))

    def submit_without_preflight(request: ClaimEvaluationRequest) -> Job:
        return app.state.job_service.submit(
            request,
            rules_version=RulesVersion.M7,
        )

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "submit_claim",
        submit_without_preflight,
    )
    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    response = _authenticated_client(app).post(
        "/api/eval/claims",
        json={
            "claim_id": "M7_UNKNOWN_NETWORK",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": None,
        },
    )

    assert response.status_code == 202
    job = app.state.job_service.get(response.json()["job_id"])
    assert job is not None
    assert job.request.network is None


def test_test_hook_returns_latest_job_for_sequential_duplicate_claim_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAIMGRAPH_TEST_HOOK_ENABLED", "true")
    app = create_app(Settings(_env_file=None, database_url=None))
    client = TestClient(app)
    submitted_ids: list[str] = []

    def submit_without_preflight(request: ClaimEvaluationRequest) -> Job:
        job = app.state.job_service.submit(
            request,
            rules_version=RulesVersion.M7,
        )
        submitted_ids.append(job.job_id)
        return job

    async def leave_queued(job_id: str) -> None:
        return None

    monkeypatch.setattr(
        app.state.claim_worker,
        "submit_claim",
        submit_without_preflight,
    )
    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        leave_queued,
    )
    request_payload = {
        "claim_id": "CLM001",
        "policy_number": "POL-001",
        "files": ["scan_01.pdf"],
        "network": True,
    }

    first = client.post("/api/eval/claims", json=request_payload)
    time.sleep(0.001)
    second = client.post("/api/eval/claims", json=request_payload)

    assert first.status_code == second.status_code == 202
    assert first.json() == second.json() == {
        "status_url": "/api/eval/claims/CLM001/status"
    }
    assert len(submitted_ids) == 2
    assert submitted_ids[0] != submitted_ids[1]
    latest = app.state.job_service.latest_for_claim("CLM001")
    assert latest is not None
    assert latest.job_id == submitted_ids[-1]
    assert client.get(second.json()["status_url"]).json() == {
        "status": "queued",
        "result": None,
    }


def test_submit_claim_returns_accepted_and_status_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    client = _authenticated_client(app)
    scheduled_jobs: list[str] = []
    async def record_scheduled_job(job_id: str) -> None:
        scheduled_jobs.append(job_id)

    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        record_scheduled_job,
    )

    response = client.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf", "IMG_4265.jpg"],
            "network": True,
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["status_url"].endswith(f"/api/eval/claims/{body['job_id']}")
    assert scheduled_jobs == [body["job_id"]]

    status_response = client.get(body["status_url"])
    assert status_response.status_code == 200
    status_payload = status_response.json()
    assert status_payload == {
        "job_id": body["job_id"],
        "status": "queued",
        "processing_error": None,
        "attempt_count": 0,
        "progress_stage": "documents",
        "progress_completed": 1,
        "progress_total": 5,
    }


def test_submission_is_rejected_after_worker_shutdown_begins() -> None:
    app = create_app(Settings(database_url=None))
    app.state.job_service.stop_accepting_submissions()
    client = _authenticated_client(app)

    response = client.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": False,
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Claim job submission is closed"


def test_request_contract_rejects_extra_and_wrong_types() -> None:
    client = _authenticated_client(create_app())
    valid_request = {
        "claim_id": "CLM001",
        "policy_number": "POL-001",
        "files": ["scan_01.pdf"],
        "network": True,
    }

    extra_response = client.post(
        "/api/eval/claims",
        json={**valid_request, "unexpected": "value"},
    )
    wrong_type_response = client.post(
        "/api/eval/claims",
        json={**valid_request, "network": "true"},
    )
    sensitive_response = client.post(
        "/api/eval/claims",
        json={
            **valid_request,
            "network": "private-document-content-and-token",
        },
    )

    assert extra_response.status_code == 422
    assert wrong_type_response.status_code == 422
    assert sensitive_response.status_code == 422
    assert "private-document-content-and-token" not in sensitive_response.text


def test_unhandled_api_error_is_redacted(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    client = _authenticated_client(
        app,
        raise_server_exceptions=False,
    )

    def fail_submission(_: ClaimEvaluationRequest) -> Job:
        raise RuntimeError("patient-name and bearer-token must stay private")

    monkeypatch.setattr(app.state.job_service, "submit", fail_submission)
    response = client.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": False,
        },
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "patient-name" not in response.text
    assert "bearer-token" not in response.text
    assert "patient-name" not in caplog.text
    assert "bearer-token" not in caplog.text


def test_job_lifecycle_states() -> None:
    service = ClaimJobService(InMemoryJobStore(), InMemoryJobQueue())
    request = ClaimEvaluationRequest(
        claim_id="CLM001",
        policy_number="POL-001",
        files=["scan_01.pdf"],
        network=False,
    )

    queued = service.submit(request)
    assert queued.state is JobState.QUEUED
    assert service.get(queued.job_id) == queued

    processing = service.mark_processing(queued.job_id)
    assert processing.state is JobState.PROCESSING

    ready = service.mark_ready(queued.job_id)
    assert ready.state is JobState.READY

    failed_service = ClaimJobService(InMemoryJobStore(), InMemoryJobQueue())
    failed_queued = failed_service.submit(request)
    failed = failed_service.mark_failed(failed_queued.job_id)
    assert failed.state is JobState.FAILED


def _queued_api_job(app: FastAPI) -> Job:
    return app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id="CLM001",
            policy_number="POL-001",
            files=["bill.pdf"],
            network=False,
        )
    )


def _sample_evidence() -> EvidenceExtractionResult:
    processing = ClaimProcessingResult(
        claim_id="CLM001",
        documents=[
            DocumentProcessingResult(
                filename="bill.pdf",
                pages=[
                    PageProcessingResult(
                        page_number=1,
                        text="Patient Name: Riya Sharma",
                        extraction_method=ExtractionMethod.PDF_TEXT,
                    )
                ],
            )
        ],
    )
    return EvidenceExtractor().extract(processing)


def _queue_test_claim(
    app: FastAPI,
    claim_id: str,
    *,
    policy_number: str,
    status: JobState,
    patient_name: str | None = None,
    hospital_name: str | None = None,
    admission_date: str | None = None,
    fraud_signals: FraudSignalReport | None = None,
    unresolved_reasons: tuple[str, ...] = (),
) -> Job:
    job = app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id=claim_id,
            policy_number=policy_number,
            files=["bill.pdf"],
            network=False,
        )
    )
    if status is JobState.QUEUED:
        return job
    if status is JobState.PROCESSING:
        return app.state.job_service.mark_processing(job.job_id)
    if status is JobState.FAILED:
        app.state.job_service.mark_processing(job.job_id)
        return app.state.job_service.mark_failed(
            job.job_id,
            "DocumentProcessingError",
        )
    app.state.job_service.mark_processing(job.job_id)

    def candidate(
        field: EvidenceField,
        value: str | None,
    ) -> list[EvidenceCandidate] | None:
        if value is None:
            return None
        return [
            EvidenceCandidate(
                field_name=field,
                extracted_value=value,
                normalized_value=value.casefold(),
                original_text=value,
                supporting_text=value,
                source_filename="bill.pdf",
                page_number=1,
                extraction_method=ExtractionMethod.PDF_TEXT,
            )
        ]

    evidence = EvidenceExtractionResult(
        claim_id=claim_id,
        patient_names=candidate(EvidenceField.PATIENT_NAME, patient_name),
        hospital_names=candidate(EvidenceField.HOSPITAL_NAME, hospital_name),
        admission_dates=candidate(
            EvidenceField.ADMISSION_DATE,
            admission_date,
        ),
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=None,
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
        policy_numbers=candidate(EvidenceField.POLICY_NUMBER, policy_number),
    )
    return app.state.job_service.mark_ready(
        job.job_id,
        ClaimJobResult(
            evidence=evidence,
            fraud_signals=fraud_signals
            or FraudSignalReport(claim_id=claim_id, signals=()),
            adjudication=_sample_adjudication(evidence),
            unresolved_reasons=unresolved_reasons,
        ),
    )


def _sample_adjudication(
    evidence: EvidenceExtractionResult,
) -> ClaimAdjudicationOutcome:
    policy_context = PolicyContextResolution(
        status=PolicyContextStatus.COMPLETE,
        context=AdjudicationContext(
            policy_product=PolicyProduct.FAMILY_FLOATER
        ),
        confirmed_missing_fields=(),
        unavailable_fields=(),
        review_reasons=(),
    )
    result = AdjudicationResult(
        policy_product=PolicyProduct.FAMILY_FLOATER,
        decision=Decision.PAYABLE,
        payable_amount=Decimal("1000.00"),
        deductions=(),
        explanations=("Verified bill total is payable.",),
        review_reasons=(),
        fraud_flags=(),
        source_evidence=evidence,
    )
    return ClaimAdjudicationOutcome(
        decision=result.decision,
        adjudication_result=result,
        source_evidence=evidence,
        policy_context=policy_context,
        review_reasons=(),
    )


def _unavailable_adjudication(
    evidence: EvidenceExtractionResult,
) -> ClaimAdjudicationOutcome:
    policy_context = PolicyContextResolution(
        status=PolicyContextStatus.UNAVAILABLE,
        context=None,
        confirmed_missing_fields=(),
        unavailable_fields=("policy_product", "remaining_annual_limit"),
        review_reasons=("Verified policy context is unavailable.",),
    )
    return ClaimAdjudicationOutcome(
        decision=Decision.REVIEW,
        adjudication_result=None,
        source_evidence=evidence,
        policy_context=policy_context,
        review_reasons=policy_context.review_reasons,
    )


class FirstPolicyCitationProvider:
    def generate(
        self,
        prompt: PolicyReasoningPrompt,
    ) -> PolicyReasoningDraft:
        clause = prompt.clauses[0]
        evidence = prompt.supporting_evidence[0]
        return PolicyReasoningDraft(
            reasoning="The wording identifies a condition-specific policy limit.",
            citations=(
                ClauseReasoningDraft(
                    clause_id=clause.clause_id,
                    quotation=clause.source_wording,
                    interpretation="The clause may be relevant to cataract.",
                    supporting_evidence_ids=(evidence.evidence_id,),
                ),
            ),
        )


def _ready_review_job(app: FastAPI) -> tuple[Job, EvidenceExtractionResult]:
    claim_id = f"API_TEST_{uuid4().hex}"
    job = app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id=claim_id,
            policy_number="POL-001",
            files=["bill.pdf"],
            network=False,
        ),
        rules_version=RulesVersion.M7,
    )
    app.state.job_service.mark_processing(job.job_id)
    evidence = _sample_evidence().model_copy(
        update={
            "claim_id": claim_id,
            "diagnoses": [
                EvidenceCandidate(
                    field_name=EvidenceField.DIAGNOSIS,
                    extracted_value="Cataract",
                    normalized_value="cataract",
                    original_text="Diagnosis: Cataract",
                    supporting_text="Diagnosis: Cataract",
                    source_filename="discharge.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                )
            ]
        }
    )
    reasoning = PolicyClauseReasoningService(
        FirstPolicyCitationProvider()
    ).reason(
        "Which disease-specific waiting-period or procedure sub-limit clauses "
        "may apply to the extracted diagnosis terms: Cataract?",
        evidence,
        product_name="Starr Senior Care",
        evidence_fields=(EvidenceField.DIAGNOSIS,),
    )
    app.state.job_service.mark_ready(
        job.job_id,
        ClaimJobResult(
            evidence=evidence,
            fraud_signals=FraudSignalReport(
                claim_id=evidence.claim_id,
                signals=(),
            ),
            adjudication=_sample_adjudication(evidence),
            policy_reasoning=(reasoning,),
            claim_type=ClaimType.DAY_CARE,
            unresolved_reasons=("Day-care evidence needs officer confirmation.",),
        ),
    )
    return job, evidence


def test_status_response_includes_evidence_and_signals_for_ready_job() -> None:
    app = create_app()
    job = _queued_api_job(app)
    service = app.state.job_service
    service.mark_processing(job.job_id)
    evidence = _sample_evidence()
    signals = FraudSignalReport(
        claim_id="CLM001",
        signals=(
            FraudSignal(
                signal_type=FraudSignalType.DUPLICATE_DOCUMENT,
                severity=SignalSeverity.LOW,
                classification=SignalClassification.CONFIRMED_INCONSISTENCY,
                reason="Matching document copies require review.",
                supporting_evidence=(
                    SignalProvenance(
                        source_filename="bill.pdf",
                        claim_id="CLM001",
                        document_sha256="abc123",
                    ),
                    SignalProvenance(
                        source_filename="bill_copy.pdf",
                        claim_id="CLM001",
                        document_sha256="abc123",
                    ),
                ),
            ),
        ),
    )
    service.mark_ready(
        job.job_id,
        ClaimJobResult(
            evidence=evidence,
            fraud_signals=signals,
            adjudication=_sample_adjudication(evidence),
            claim_type=ClaimType.DAY_CARE,
        ),
    )

    response = _authenticated_client(app).get(
        f"/api/eval/claims/{job.job_id}"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["job_id"] == job.job_id
    assert body["status"] == "ready"
    assert body["claim_type"] == "day_care"
    assert body["evidence"] == evidence.model_dump(mode="json")
    assert body["fraud_signals"] == {
        "claim_id": "CLM001",
        "signals": [
            {
                "signal_type": "duplicate_document",
                "severity": "low",
                "classification": "confirmed_inconsistency",
                "reason": "Matching document copies require review.",
                "supporting_evidence": [
                    {
                        "source_filename": "bill.pdf",
                        "claim_id": "CLM001",
                        "field_name": None,
                        "page_number": None,
                        "extraction_method": None,
                        "confidence": None,
                        "document_sha256": "abc123",
                    },
                    {
                        "source_filename": "bill_copy.pdf",
                        "claim_id": "CLM001",
                        "field_name": None,
                        "page_number": None,
                        "extraction_method": None,
                        "confidence": None,
                        "document_sha256": "abc123",
                    },
                ],
            }
        ],
    }


def test_queued_status_response_omits_evidence_and_signals() -> None:
    app = create_app()
    job = _queued_api_job(app)

    response = _authenticated_client(app).get(
        f"/api/eval/claims/{job.job_id}"
    )

    assert response.status_code == 200
    assert response.json() == {
        "job_id": job.job_id,
        "status": "queued",
        "processing_error": None,
        "attempt_count": 0,
        "progress_stage": "queued",
        "progress_completed": 0,
        "progress_total": 5,
    }


def test_document_preview_resolves_only_referenced_dataset_files() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    job = app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id="CLM001",
            policy_number="STH2400074",
            files=["scan_01.pdf"],
            network=True,
        )
    )
    client = _authenticated_client(app)

    preview = client.get(
        f"/api/eval/claims/{job.job_id}/documents/scan_01.pdf"
    )
    unreferenced = client.get(
        f"/api/eval/claims/{job.job_id}/documents/scan_03.pdf"
    )

    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.content.startswith(b"%PDF-")
    assert unreferenced.status_code == 404

    documented_response = app.openapi()["paths"][
        "/api/eval/claims/{job_id}/documents/{filename}"
    ]["get"]["responses"]["200"]
    assert set(documented_response["content"]) == {
        "application/pdf",
        "image/jpeg",
    }
    assert all(
        media_type["schema"] == {"type": "string", "format": "binary"}
        for media_type in documented_response["content"].values()
    )


def test_failed_status_response_omits_evidence_and_signals() -> None:
    app = create_app()
    job = _queued_api_job(app)
    app.state.job_service.mark_failed(
        job.job_id,
        "DocumentProcessingError",
    )

    response = _authenticated_client(app).get(
        f"/api/eval/claims/{job.job_id}"
    )

    assert response.status_code == 200
    assert response.json() == {
        "job_id": job.job_id,
        "status": "failed",
        "processing_error": "DocumentProcessingError",
        "attempt_count": 0,
        "progress_stage": "failed",
        "progress_completed": 0,
        "progress_total": 5,
    }


def test_unknown_job_status_response_remains_not_found() -> None:
    response = _authenticated_client(create_app()).get(
        "/api/eval/claims/unknown"
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Job not found"}


def test_get_claim_review_packet_includes_existing_review_material() -> None:
    app = create_app()
    job, evidence = _ready_review_job(app)

    response = _authenticated_client(app).get(
        f"/api/eval/claims/{job.job_id}/review"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["claim_id"] == evidence.claim_id
    assert body["claim_type"] == "day_care"
    assert body["rules_version"] == "m7"
    assert body["network_status"] is False
    assert body["unresolved_reasons"] == [
        *evidence.bill_review_reasons,
        "Day-care evidence needs officer confirmation."
    ]
    assert body["evidence"] == evidence.model_dump(mode="json")
    assert body["evidence_provenance"][0]["source_filename"] == "bill.pdf"
    assert body["conflicts"] == []
    assert body["fraud_signals"] == {
        "claim_id": evidence.claim_id,
        "signals": [],
    }
    assert body["automated_recommendation"] == "approve"
    assert body["adjudication_explanations"] == [
        "Verified bill total is payable."
    ]
    assert body["adjudication"]["decision"] == "payable"
    assert body["adjudication"]["source_evidence"] == evidence.model_dump(
        mode="json"
    )
    assert body["policy_reasoning"][0]["status"] == "answered"
    citation = body["policy_reasoning"][0]["citations"][0]
    assert citation["clause_id"] in {"3.2", "4.3"}
    assert citation["source_page"] == 1
    assert citation["quotation"] in citation["policy_fact"]
    assert citation["model_interpretation"]
    assert citation["supporting_evidence"][0]["source_filename"] == "bill.pdf"


def test_submit_officer_decision_and_retrieve_audit_history() -> None:
    app = create_app()
    job, evidence = _ready_review_job(app)
    client = _authenticated_client(app)
    review_url = f"/api/eval/claims/{job.job_id}/review"

    approved = client.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "decision": "approve",
        },
    )
    rejected = client.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "decision": "reject",
            "reason": "Source records show a material inconsistency.",
        },
    )

    assert approved.status_code == 201
    assert approved.json()["decision"] == "approve"
    assert approved.json()["reason"] is None
    assert approved.json()["overrides_automated_recommendation"] is False
    assert approved.json()["reviewer_id"] == "test-admin"
    assert rejected.status_code == 201
    assert rejected.json()["overrides_automated_recommendation"] is True
    assert rejected.json()["reviewer_id"] == "test-admin"
    history = client.get(f"{review_url}/history")
    assert history.status_code == 200
    assert [record["decision"] for record in history.json()] == [
        "approve",
        "reject",
    ]
    assert history.json()[1]["reason"] == (
        "Source records show a material inconsistency."
    )
    assert history.json()[0]["policy_reasoning"][0]["provider_name"] == (
        "FirstPolicyCitationProvider"
    )
    assert history.json()[0]["policy_reasoning"][0]["citations"]


def test_global_audit_endpoint_filters_changes_and_requires_admin() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    first_job = _queue_test_claim(
        app,
        "CLM-AUDIT-GLOBAL-1",
        policy_number="POL-AUDIT-1",
        status=JobState.READY,
    )
    second_job = _queue_test_claim(
        app,
        "CLM-AUDIT-GLOBAL-2",
        policy_number="POL-AUDIT-2",
        status=JobState.READY,
    )
    anonymous = TestClient(app)
    assert anonymous.get("/api/admin/audit-events").status_code == 401

    admin = _authenticated_client(app)
    officer_username = _test_username("global-audit.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer = _login_client(app, officer_username)
    assert created.status_code == 201
    assert officer.get("/api/admin/audit-events").status_code == 403

    approved = admin.post(
        f"/api/eval/claims/{first_job.job_id}/review",
        json={"claim_id": "CLM-AUDIT-GLOBAL-1", "decision": "approve"},
    )
    rejected = admin.post(
        f"/api/eval/claims/{second_job.job_id}/review",
        json={
            "claim_id": "CLM-AUDIT-GLOBAL-2",
            "decision": "reject",
            "reason": "A source inconsistency was confirmed.",
        },
    )
    assert approved.status_code == rejected.status_code == 201

    overrides = admin.get(
        "/api/admin/audit-events"
        "?claim_id=GLOBAL-2&reviewer=test-admin&action=override"
        "&start_date=2020-01-01&end_date=2030-12-31&page=1&page_size=1"
    )
    assert overrides.status_code == 200
    body = overrides.json()
    assert body["total"] == 1
    assert body["page"] == 1
    assert body["page_size"] == 1
    assert body["items"][0]["claim_id"] == "CLM-AUDIT-GLOBAL-2"
    assert body["items"][0]["reviewer_id"] == "test-admin"
    assert body["items"][0]["decision"] == "reject"
    assert body["items"][0]["automated_recommendation"] == "approve"
    assert body["items"][0]["overrides_automated_recommendation"] is True
    assert body["items"][0]["reason"] == (
        "A source inconsistency was confirmed."
    )
    assert body["items"][0]["timestamp"]

    paged = admin.get("/api/admin/audit-events?page_size=1")
    assert paged.status_code == 200
    assert paged.json()["total"] == 2
    assert paged.json()["total_pages"] == 2
    second_page = admin.get("/api/admin/audit-events?page=2&page_size=1")
    assert second_page.status_code == 200
    assert second_page.json()["items"][0]["claim_id"] != (
        paged.json()["items"][0]["claim_id"]
    )


def test_authorized_officer_decision_is_queued_for_core_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    job, evidence = _ready_review_job(app)
    queued: list[tuple[object, object]] = []
    background_ids: list[str] = []
    submission: DecisionSubmission | None = None

    class DecisionQueue:
        def prepare(
            self,
            packet,
            audit_record,
        ) -> DecisionSubmission:
            nonlocal submission
            queued.append((packet, audit_record))
            submission = DecisionSubmission(
                submission_id=str(uuid4()),
                audit_record_id=audit_record.record_id,
                request_id=uuid4(),
                claim_id=packet.claim_id,
                decision=CoreDecision(audit_record.decision.value.upper()),
                payable_amount=packet.adjudication.payable_amount,
                remarks=audit_record.reason or "",
                status="queued",
                reconciliation_required=False,
                attempts=0,
            )
            return submission

        def persist(
            self,
            delivery: DecisionSubmission,
        ) -> DecisionSubmission:
            return delivery

    async def process_submission(submission_id: str) -> None:
        background_ids.append(submission_id)

    app.state.core_decision_submission_service = DecisionQueue()
    monkeypatch.setattr(
        app.state.claim_worker,
        "process_decision_submission_background",
        process_submission,
    )
    response = _authenticated_client(app).post(
        f"/api/eval/claims/{job.job_id}/review",
        json={
            "claim_id": evidence.claim_id,
            "decision": "approve",
        },
    )

    assert response.status_code == 201
    assert len(queued) == 1
    assert queued[0][1].reviewer_id == "test-admin"
    assert submission is not None
    assert background_ids == [submission.submission_id]


def test_officer_decision_validates_claim_reviewer_decision_and_override_reason() -> None:
    app = create_app()
    job, evidence = _ready_review_job(app)
    client = _authenticated_client(app)
    review_url = f"/api/eval/claims/{job.job_id}/review"

    missing_override_reason = client.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "decision": "reject",
        },
    )
    mismatched_claim = client.post(
        review_url,
        json={
            "claim_id": "CLM999",
            "decision": "approve",
        },
    )
    caller_supplied_reviewer = client.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "reviewer_id": "  ",
            "decision": "approve",
        },
    )
    invalid_decision = client.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "decision": "defer",
        },
    )

    assert missing_override_reason.status_code == 422
    assert mismatched_claim.status_code == 422
    assert caller_supplied_reviewer.status_code == 422
    assert invalid_decision.status_code == 422


def test_review_packet_preserves_review_when_policy_context_is_unavailable() -> None:
    app = create_app()
    client = _authenticated_client(app)
    queued_job = _queued_api_job(app)

    queued_response = client.get(
        f"/api/eval/claims/{queued_job.job_id}/review"
    )
    app.state.job_service.mark_processing(queued_job.job_id)
    evidence = _sample_evidence()
    app.state.job_service.mark_ready(
        queued_job.job_id,
        ClaimJobResult(
            evidence=evidence,
            fraud_signals=FraudSignalReport(
                claim_id=evidence.claim_id,
                signals=(),
            ),
            adjudication=_unavailable_adjudication(evidence),
        ),
    )
    review_response = client.get(
        f"/api/eval/claims/{queued_job.job_id}/review"
    )

    assert queued_response.status_code == 422
    assert review_response.status_code == 200
    body = review_response.json()
    assert body["adjudication"]["decision"] == "review"
    assert body["adjudication"]["adjudication_result"] is None
    assert body["automated_recommendation"] == "query"
    assert body["adjudication_explanations"] == [
        "Verified policy context is unavailable."
    ]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/api/eval/claims/unknown/review", None),
        (
            "post",
            "/api/eval/claims/unknown/review",
            {
                "claim_id": "CLM001",
                "decision": "approve",
            },
        ),
        ("get", "/api/eval/claims/unknown/review/history", None),
    ],
)
def test_review_endpoints_return_not_found_for_unknown_job(
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    client = _authenticated_client(create_app())
    response = (
        getattr(client, method)(path)
        if body is None
        else getattr(client, method)(path, json=body)
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Job not found"}


def test_claim_and_admin_endpoints_require_authentication_and_role() -> None:
    app = create_app()
    anonymous = TestClient(app)
    assert anonymous.get("/api/admin/users").status_code == 401
    assert anonymous.get("/api/eval/claims/unknown").status_code == 401
    assert anonymous.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": False,
        },
    ).status_code == 401
    assert anonymous.get(
        "/api/eval/claims/unknown/review"
    ).status_code == 401
    assert anonymous.get(
        "/api/eval/claims/unknown/review/history"
    ).status_code == 401
    assert anonymous.post(
        "/api/eval/claims/unknown/review",
        json={"claim_id": "CLM001", "decision": "approve"},
    ).status_code == 401

    admin = _authenticated_client(app)
    officer_username = _test_username("officer.one")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    assert created.status_code == 201
    officer = _login_client(app, officer_username)

    assert officer.get("/api/admin/users").status_code == 403
    assert admin.get("/api/admin/users").status_code == 200


def test_admin_manages_roles_claim_access_and_account_revocation() -> None:
    app = create_app()
    admin = _authenticated_client(app)
    officer_username = _test_username("managed.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = created.json()["user_id"]
    officer = _login_client(app, officer_username)
    assert created.status_code == 201
    assert "password_hash" not in created.json()
    assert _API_TEST_PASSWORD not in created.text
    assert officer.get("/api/admin/users").status_code == 403

    promoted = admin.patch(
        f"/api/admin/users/{officer_id}",
        json={"role": UserRole.ADMIN.value},
    )
    assert promoted.status_code == 200
    assert officer.get("/api/admin/users").status_code == 200
    demoted = admin.patch(
        f"/api/admin/users/{officer_id}",
        json={"role": UserRole.CLAIMS_OFFICER.value},
    )
    assert demoted.status_code == 200
    assert officer.get("/api/admin/users").status_code == 403
    granted = admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": "CLM009"},
    )
    assignments = admin.get(
        f"/api/admin/users/{officer_id}/claim-access"
    )
    revoked = admin.delete(
        f"/api/admin/users/{officer_id}/claim-access/CLM009"
    )
    remaining = admin.get(
        f"/api/admin/users/{officer_id}/claim-access"
    )
    new_password = "Reset-Account-Password-2026!"
    reset_password = admin.post(
        f"/api/admin/users/{officer_id}/password",
        json={"password": new_password},
    )
    refreshed_officer = _login_client(
        app,
        officer_username,
        password=new_password,
    )
    assert granted.status_code == 204
    assert assignments.json()[0]["claim_id"] == "CLM009"
    assert assignments.json()[0]["authorized_by"] == admin.get(
        "/api/auth/me"
    ).json()["user_id"]
    assert revoked.status_code == 204
    assert remaining.json() == []
    assert reset_password.status_code == 204
    assert officer.get("/api/auth/me").status_code == 401
    assert refreshed_officer.get("/api/auth/me").status_code == 200
    deactivated = admin.patch(
        f"/api/admin/users/{officer_id}",
        json={"is_active": False},
    )
    assert deactivated.status_code == 200
    assert refreshed_officer.get("/api/auth/me").status_code == 401


def test_claim_officer_cannot_access_unassigned_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    admin = _authenticated_client(app)
    officer_username = _test_username("assigned.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = created.json()["user_id"]
    grant = admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": "CLM001"},
    )
    assert grant.status_code == 204
    officer = _login_client(app, officer_username)

    assigned_job = _queued_api_job(app)
    unassigned_job = app.state.job_service.submit(
        ClaimEvaluationRequest(
            claim_id="CLM002",
            policy_number="POL-002",
            files=["scan_01.pdf"],
            network=False,
        )
    )
    scheduled_jobs: list[str] = []

    async def record_scheduled_job(job_id: str) -> None:
        scheduled_jobs.append(job_id)

    monkeypatch.setattr(
        app.state.claim_worker,
        "process_queued_job_background",
        record_scheduled_job,
    )
    submit_unassigned = officer.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM002",
            "policy_number": "POL-002",
            "files": ["scan_01.pdf"],
            "network": False,
        },
    )
    submit_assigned = officer.post(
        "/api/eval/claims",
        json={
            "claim_id": "CLM001",
            "policy_number": "POL-001",
            "files": ["scan_01.pdf"],
            "network": False,
        },
    )

    assert submit_unassigned.status_code == 404
    assert submit_assigned.status_code == 202
    assert scheduled_jobs == [submit_assigned.json()["job_id"]]
    assert officer.get(
        f"/api/eval/claims/{assigned_job.job_id}"
    ).status_code == 200
    revoked = admin.delete(
        f"/api/admin/users/{officer_id}/claim-access/CLM001"
    )
    assert revoked.status_code == 204
    assert officer.get(
        f"/api/eval/claims/{assigned_job.job_id}"
    ).status_code == 404
    assert officer.get(
        f"/api/eval/claims/{unassigned_job.job_id}"
    ).status_code == 404
    assert officer.get(
        f"/api/eval/claims/{unassigned_job.job_id}/review"
    ).status_code == 404
    assert officer.get(
        f"/api/eval/claims/{unassigned_job.job_id}/review/history"
    ).status_code == 404
    assert admin.get(
        f"/api/eval/claims/{unassigned_job.job_id}"
    ).status_code == 200


def test_claims_queue_enforces_access_and_supports_filters_and_pagination() -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            database_url=None,
            cors_allowed_origins=(),
        )
    )
    ready_job = _queue_test_claim(
        app,
        "CLM-Q-READY",
        policy_number="POL-Q-001",
        status=JobState.READY,
        patient_name="Riya Sharma",
        hospital_name="City Hospital",
        admission_date="2026-04-12",
    )
    _queue_test_claim(
        app,
        "CLM-Q-QUEUED",
        policy_number="POL-Q-002",
        status=JobState.QUEUED,
    )
    _queue_test_claim(
        app,
        "CLM-Q-FAILED",
        policy_number="POL-Q-003",
        status=JobState.FAILED,
    )

    anonymous = TestClient(app)
    assert anonymous.get("/api/claims").status_code == 401

    admin = _authenticated_client(app)
    officer_username = _test_username("queue-officer")
    officer = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    ).json()
    for claim_id in ("CLM-Q-READY", "CLM-Q-QUEUED"):
        assignment = admin.post(
            f"/api/admin/users/{officer['user_id']}/claim-access",
            json={"claim_id": claim_id},
        )
        assert assignment.status_code == 204

    officer_client = _login_client(app, officer_username)
    response = officer_client.get("/api/claims?page=1&page_size=1")
    assert response.status_code == 200
    page_one = response.json()
    assert page_one["total"] == 2
    assert page_one["page"] == 1
    assert page_one["page_size"] == 1
    assert page_one["total_pages"] == 2
    assert page_one["items"][0]["claim_id"] in {
        "CLM-Q-READY",
        "CLM-Q-QUEUED",
    }

    page_two = officer_client.get("/api/claims?page=2&page_size=1").json()
    assert len(page_two["items"]) == 1
    assert page_two["items"][0]["claim_id"] != page_one["items"][0]["claim_id"]

    filtered = officer_client.get(
        "/api/claims?search=Riya&status=ready&page=1&page_size=10"
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    item = filtered.json()["items"][0]
    assert item == {
        "job_id": ready_job.job_id,
        "claim_id": "CLM-Q-READY",
        "patient_name": "Riya Sharma",
        "hospital_name": "City Hospital",
        "policy_number": "POL-Q-001",
        "admission_date": "2026-04-12",
        "status": "ready",
        "assigned_officers": [officer_username],
    }

    admin_items = admin.get("/api/claims?page_size=10").json()
    assert admin_items["total"] == 3
    assert {row["claim_id"] for row in admin_items["items"]} == {
        "CLM-Q-READY",
        "CLM-Q-QUEUED",
        "CLM-Q-FAILED",
    }


def test_review_queue_reports_review_status_and_enforces_claim_access() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    admin = _authenticated_client(app)
    pending = _queue_test_claim(
        app,
        "CLM-REVIEW-PENDING",
        policy_number="POL-REVIEW-001",
        status=JobState.READY,
        patient_name="Riya Sharma",
        hospital_name="City Hospital",
    )
    reviewed = _queue_test_claim(
        app,
        "CLM-REVIEW-DONE",
        policy_number="POL-REVIEW-002",
        status=JobState.READY,
        patient_name="Aman Rao",
        hospital_name="Central Hospital",
    )
    _queue_test_claim(
        app,
        "CLM-REVIEW-UNASSIGNED",
        policy_number="POL-REVIEW-003",
        status=JobState.READY,
    )

    officer_username = _test_username("review-queue.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = created.json()["user_id"]
    for claim_id in ("CLM-REVIEW-PENDING", "CLM-REVIEW-DONE"):
        assert admin.post(
            f"/api/admin/users/{officer_id}/claim-access",
            json={"claim_id": claim_id},
        ).status_code == 204
    officer = _login_client(app, officer_username)

    assert TestClient(app).get("/api/reviews").status_code == 401
    assert officer.get("/api/reviews").json()["total"] == 2
    assert admin.get("/api/reviews").json()["total"] == 3

    recorded = officer.post(
        f"/api/eval/claims/{reviewed.job_id}/review",
        json={"claim_id": "CLM-REVIEW-DONE", "decision": "approve"},
    )
    assert recorded.status_code == 201

    awaiting = officer.get("/api/reviews?status=awaiting_review").json()
    assert awaiting["total"] == 1
    assert awaiting["items"][0]["claim_id"] == "CLM-REVIEW-PENDING"
    assert awaiting["items"][0]["review_status"] == "awaiting_review"
    assert awaiting["items"][0]["patient_name"] == "Riya Sharma"
    assert awaiting["items"][0]["hospital_name"] == "City Hospital"
    assert awaiting["items"][0]["assigned_officers"] == [
        officer_username
    ]
    assert awaiting["items"][0]["submitted_at"]

    reviewed_response = officer.get(
        "/api/reviews?status=reviewed&search=Aman&page=1&page_size=1"
    )
    assert reviewed_response.status_code == 200
    reviewed_page = reviewed_response.json()
    assert reviewed_page["total"] == 1
    assert reviewed_page["items"][0]["claim_id"] == "CLM-REVIEW-DONE"
    assert reviewed_page["items"][0]["review_status"] == "reviewed"
    assert reviewed_page["page"] == 1
    assert reviewed_page["page_size"] == 1


def test_analytics_uses_persisted_claims_and_respects_access_filters() -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    ready = _queue_test_claim(
        app,
        "CLM-ANALYTICS-READY",
        policy_number="POL-ANALYTICS-001",
        status=JobState.READY,
        fraud_signals=FraudSignalReport(
            claim_id="CLM-ANALYTICS-READY",
            signals=(
                FraudSignal(
                    signal_type=FraudSignalType.FINANCIAL_DISCREPANCY,
                    severity=SignalSeverity.MEDIUM,
                    classification=SignalClassification.POSSIBLE_ANOMALY,
                    reason="A recorded financial discrepancy needs review.",
                    supporting_evidence=(),
                ),
            ),
        ),
        unresolved_reasons=("Admission date requires verification.",),
    )
    _queue_test_claim(
        app,
        "CLM-ANALYTICS-UNASSIGNED",
        policy_number="POL-ANALYTICS-002",
        status=JobState.READY,
    )
    anonymous = TestClient(app)
    assert anonymous.get("/api/analytics").status_code == 401

    admin = _authenticated_client(app)
    officer_username = _test_username("analytics.officer")
    officer_created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = officer_created.json()["user_id"]
    assert admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": "CLM-ANALYTICS-READY"},
    ).status_code == 204
    officer = _login_client(app, officer_username)

    scoped = officer.get("/api/analytics?product=family_floater")
    assert scoped.status_code == 200
    scoped_metrics = scoped.json()
    assert scoped_metrics["total_claims"] == 1
    assert scoped_metrics["pending_reviews"] == 1
    assert scoped_metrics["processing_turnaround_sample_size"] == 1
    assert scoped_metrics["processing_turnaround_seconds"] is not None
    assert scoped_metrics["queue_aging"]["under_24_hours"] == 1
    assert scoped_metrics["fraud_claim_count"] == 1
    assert scoped_metrics["fraud_signal_count"] == 1
    assert scoped_metrics["fraud_signal_breakdown"] == [
        {
            "signal_type": "financial_discrepancy",
            "count": 1,
            "severity_counts": {"medium": 1},
        }
    ]
    assert scoped_metrics["review_signal_claim_count"] == 1
    assert scoped_metrics["review_signal_breakdown"] == [
        {
            "reason": "Admission date requires verification.",
            "claim_count": 1,
        }
    ]

    decision = admin.post(
        f"/api/eval/claims/{ready.job_id}/review",
        json={"claim_id": "CLM-ANALYTICS-READY", "decision": "approve"},
    )
    assert decision.status_code == 201
    reviewed_metrics = officer.get("/api/analytics").json()
    assert reviewed_metrics["total_claims"] == 1
    assert reviewed_metrics["pending_reviews"] == 0
    assert reviewed_metrics["decision_breakdown"] == {
        "approve": 1,
        "partial": 0,
        "reject": 0,
        "query": 0,
    }

    empty_range = admin.get(
        "/api/analytics?start_date=2999-01-01&end_date=2999-01-02"
    )
    assert empty_range.status_code == 200
    assert empty_range.json()["total_claims"] == 0
    assert empty_range.json()["processing_turnaround_seconds"] is None
    assert admin.get(
        "/api/analytics?start_date=2027-01-02&end_date=2027-01-01"
    ).status_code == 422


def test_core_submission_status_api_enforces_claim_access_and_sanitizes_errors(
) -> None:
    app = create_app(Settings(_env_file=None, database_url=None))
    admin = _authenticated_client(app)
    officer_username = _test_username("core-status.officer")
    created = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = created.json()["user_id"]
    assigned = admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": "CLM-CORE-STATUS"},
    )
    assert assigned.status_code == 204
    officer = _login_client(app, officer_username)

    store = InMemoryDecisionSubmissionStore()
    app.state.core_decision_submission_service = (
        CoreDecisionSubmissionService(store, SimpleNamespace())
    )
    created_at = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)
    updated_at = datetime(2026, 12, 25, 1, 5, tzinfo=timezone.utc)
    store.create(
        DecisionSubmission(
            submission_id="submission-assigned",
            audit_record_id="audit-assigned",
            request_id=uuid4(),
            claim_id="CLM-CORE-STATUS",
            decision=CoreDecision.APPROVE,
            payable_amount=Decimal("100.00"),
            remarks="Private claim details must not be returned.",
            status="failed",
            reconciliation_required=False,
            attempts=3,
            core_reference_number="CORE-REF-ASSIGNED",
            error_code="secret bearer token",
            created_at=created_at,
            updated_at=updated_at,
        )
    )
    store.create(
        DecisionSubmission(
            submission_id="submission-unassigned",
            audit_record_id="audit-unassigned",
            request_id=uuid4(),
            claim_id="CLM-CORE-UNASSIGNED",
            decision=CoreDecision.REJECT,
            payable_amount=Decimal("0"),
            remarks="Not visible to the officer.",
            status="submitted",
            reconciliation_required=False,
            attempts=1,
            core_reference_number="CORE-REF-ADMIN",
            error_code=None,
        )
    )

    anonymous = TestClient(app)
    assert (
        anonymous.get(
            "/api/claims/CLM-CORE-STATUS/core-submissions"
        ).status_code
        == 401
    )
    assert (
        officer.get(
            "/api/claims/CLM-CORE-UNASSIGNED/core-submissions"
        ).status_code
        == 404
    )

    officer_response = officer.get(
        "/api/claims/CLM-CORE-STATUS/core-submissions"
    )
    assert officer_response.status_code == 200
    assert officer_response.json() == [
        {
            "submission_id": "submission-assigned",
            "status": "failed",
            "attempt_count": 3,
            "core_reference_number": "CORE-REF-ASSIGNED",
            "last_error": "CORE_SUBMISSION_FAILED",
            "created_at": "2026-12-25T01:00:00Z",
            "updated_at": "2026-12-25T01:05:00Z",
        }
    ]
    assert "secret bearer token" not in officer_response.text
    assert "Private claim details" not in officer_response.text

    admin_response = admin.get(
        "/api/claims/CLM-CORE-UNASSIGNED/core-submissions"
    )
    assert admin_response.status_code == 200
    assert admin_response.json()[0]["core_reference_number"] == (
        "CORE-REF-ADMIN"
    )


def test_review_audit_identity_comes_from_authenticated_account() -> None:
    app = create_app()
    admin = _authenticated_client(app)
    officer_username = _test_username("audit.officer")
    officer_response = admin.post(
        "/api/admin/users",
        json={
            "username": officer_username,
            "password": _API_TEST_PASSWORD,
            "role": UserRole.CLAIMS_OFFICER.value,
        },
    )
    officer_id = officer_response.json()["user_id"]
    job, evidence = _ready_review_job(app)
    admin.post(
        f"/api/admin/users/{officer_id}/claim-access",
        json={"claim_id": evidence.claim_id},
    )
    officer = _login_client(app, officer_username)
    review_url = f"/api/eval/claims/{job.job_id}/review"

    forged_identity = officer.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "reviewer_id": "forged-admin",
            "decision": "approve",
        },
    )
    decision = officer.post(
        review_url,
        json={
            "claim_id": evidence.claim_id,
            "decision": "approve",
        },
    )
    history = officer.get(f"{review_url}/history")

    assert forged_identity.status_code == 422
    assert decision.status_code == 201
    assert decision.json()["reviewer_id"] == officer_username
    assert history.status_code == 200
    assert history.json()[0]["reviewer_id"] == officer_username
