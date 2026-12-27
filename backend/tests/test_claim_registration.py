import pymupdf
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


_PASSWORD = "ClaimGraph-Test-Account-2026!"


def _pdf_bytes(text: str) -> bytes:
    pdf = pymupdf.open()
    page = pdf.new_page(width=400, height=400)
    page.insert_text((20, 20), text)
    content = pdf.tobytes()
    pdf.close()
    return content


def _admin_client() -> TestClient:
    app = create_app(Settings(_env_file=None, database_url=None))
    client = TestClient(app)
    bootstrap = client.post(
        "/api/auth/bootstrap-admin",
        json={"username": "registration-admin", "password": _PASSWORD},
    )
    assert bootstrap.status_code == 201
    login = client.post(
        "/api/auth/login",
        json={"username": "registration-admin", "password": _PASSWORD},
    )
    assert login.status_code == 200
    client.headers.update(
        {"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    return client


def test_admin_registers_claim_using_document_extracted_policy_number() -> None:
    client = _admin_client()
    policy_document = _pdf_bytes(
        "Policy\nNumber:\nPOL-REG-123\nPatient Name: Riya Sharma"
    )
    bill_document = _pdf_bytes(
        "Hospital Bill\nInvoice Number: INV-REG-1\nTotal Billed: Rs. 1200"
    )

    preview = client.post(
        "/api/admin/claims/registration/preview",
        files=[
            ("files", ("policy.pdf", policy_document, "application/pdf")),
            ("files", ("bill.pdf", bill_document, "application/pdf")),
        ],
    )

    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["policy_numbers"][0]["value"] == "POL-REG-123"
    assert preview_body["patient_names"][0]["value"] == "Riya Sharma"
    assert preview_body["policy_numbers"][0]["source_filename"] == "policy.pdf"
    assert preview_body["policy_numbers"][0]["page_number"] == 1
    assert preview_body["policy_numbers"][0]["original_text"] == (
        "POL-REG-123"
    )
    assert preview_body["policy_numbers"][0]["supporting_text"] == (
        "Policy Number: POL-REG-123"
    )

    registered = client.post(
        "/api/admin/claims/registration",
        data={
            "patient_name": "Riya S. Sharma",
        },
        files=[
            ("files", ("policy.pdf", policy_document, "application/pdf")),
            ("files", ("bill.pdf", bill_document, "application/pdf")),
        ],
    )

    assert registered.status_code == 202
    response_body = registered.json()
    assert response_body["claim_id"].startswith("CLM-")
    assert response_body["job_id"]
    assert response_body["status"] in {"queued", "processing", "ready"}

    queue = client.get("/api/claims?page_size=10")
    assert queue.status_code == 200
    registered_claim = next(
        item
        for item in queue.json()["items"]
        if item["claim_id"] == response_body["claim_id"]
    )
    assert registered_claim["policy_number"] == "POL-REG-123"
    assert registered_claim["patient_name"] == "Riya S. Sharma"
    job = client.app.state.job_service.get(response_body["job_id"])
    assert job is not None
    assert job.result is not None
    evidence = job.result.evidence.policy_numbers
    assert evidence is not None
    assert evidence[0].extracted_value == "POL-REG-123"
    assert evidence[0].source_filename == "policy.pdf"
    assert evidence[0].page_number == 1
    assert evidence[0].supporting_text == (
        "Policy Number: POL-REG-123"
    )


def test_registration_accepts_missing_policy_number_for_officer_review() -> None:
    client = _admin_client()
    bill_document = _pdf_bytes(
        "Hospital Bill\nInvoice Number: INV-REG-2\nTotal Billed: Rs. 1200"
    )

    registered = client.post(
        "/api/admin/claims/registration",
        data={"patient_name": ""},
        files=[
            ("files", ("bill.pdf", bill_document, "application/pdf")),
        ],
    )

    assert registered.status_code == 202
    job = client.app.state.job_service.get(registered.json()["job_id"])
    assert job is not None
    assert job.result is not None
    assert job.request.policy_number is None
    assert job.result.evidence.policy_numbers is None
    assert job.result.adjudication.policy_context.context is None
    assert job.result.adjudication.decision.value == "review"
    assert any(
        "officer review is required" in reason.casefold()
        for reason in job.result.adjudication.policy_context.review_reasons
    )


def test_registration_preview_is_admin_only() -> None:
    client = _admin_client()
    created = client.post(
        "/api/admin/users",
        json={
            "username": "registration-officer",
            "password": _PASSWORD,
            "role": "claims_officer",
        },
    )
    assert created.status_code == 201

    officer = TestClient(client.app)
    login = officer.post(
        "/api/auth/login",
        json={"username": "registration-officer", "password": _PASSWORD},
    )
    assert login.status_code == 200
    officer.headers.update(
        {"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    policy_upload = (
        "files",
        ("policy.pdf", _pdf_bytes("Policy Number: POL-1"), "application/pdf"),
    )
    response = officer.post(
        "/api/admin/claims/registration/preview",
        files=[policy_upload],
    )

    assert response.status_code == 403
    registration = officer.post(
        "/api/admin/claims/registration",
        data={"patient_name": ""},
        files=[policy_upload],
    )
    assert registration.status_code == 403
