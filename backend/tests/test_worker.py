import asyncio
import json
import logging
import time
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread

import pymupdf
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text

from app.adjudication import Decision, PolicyProduct
from app.claim_adjudication import ClaimAdjudicationService
from app.core.config import Settings
from app.dataset.models import ClaimManifest
from app.dataset.service import DatasetService
from app.document_processing.models import ClaimProcessingResult, ExtractionMethod
from app.document_processing.processor import DocumentProcessor
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalService, FraudSignalType, SignalClassification
from app.jobs import (
    ClaimJobService,
    InMemoryJobQueue,
    InMemoryJobStore,
    JobStore,
)
from app.persistence import SQLAlchemyJobStore, create_test_schema
from app.policy_context import (
    PolicyContextResolver,
    PolicyFieldValue,
    PolicyMemberLookupData,
    StarrPolicyMemberLookup,
    UnavailableMemberPolicyLookup,
)
from app.policy_reasoning import (
    ClauseReasoningDraft,
    PolicyClauseReasoningService,
    PolicyReasoningDraft,
    PolicyReasoningPrompt,
    PolicyReasoningStatus,
)
from app.rules import RulesVersion
from app.schemas import ClaimEvaluationRequest, JobState
from app.starr_soap import (
    CORE_NAMESPACE,
    SOAP_NAMESPACE,
    MemberPolicyLookup,
    MemberPolicyLookupRequest,
    SoapHttpResponse,
    StarrPolicyNotFoundError,
    StarrSoapAdapter,
)
from app.worker import ClaimProcessingWorker


def _write_dataset(
    root: Path,
    *,
    valid_pdf: bool = True,
    duplicate_copy: bool = False,
    document_text: str | None = None,
    policy_number: str = "POL-001",
    document_filename: str = "bill.pdf",
    claim_id: str = "CLM001",
) -> None:
    claim_directory = root / "claims" / claim_id
    claim_directory.mkdir(parents=True)
    document_path = claim_directory / document_filename
    copied_filename = (
        f"{Path(document_filename).stem}_copy{Path(document_filename).suffix}"
    )
    if valid_pdf:
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text(
            (72, 72),
            document_text
            or (
                f"Patient Name: Riya Sharma\nPolicy Number: {policy_number}\n"
                "Invoice Number: INV-123"
            ),
        )
        pdf.save(document_path)
        pdf.close()
        if duplicate_copy:
            (claim_directory / copied_filename).write_bytes(
                document_path.read_bytes()
            )
    else:
        document_path.write_bytes(b"not a PDF")

    files = (
        [document_filename, copied_filename]
        if duplicate_copy
        else [document_filename]
    )
    (root / "claims_index.json").write_text(
        json.dumps(
            [
                {
                    "claim_id": claim_id,
                    "policy_number": policy_number,
                    "files": files,
                }
            ]
        ),
        encoding="utf-8",
    )


def _make_worker(
    dataset_root: Path,
    processor: DocumentProcessor | None = None,
    policy_lookup: MemberPolicyLookup[PolicyMemberLookupData] | None = None,
    evidence_extractor: EvidenceExtractor | None = None,
    policy_reasoning_service: PolicyClauseReasoningService | None = None,
    lease_seconds: float = 60.0,
    max_processing_attempts: int = 3,
    job_store: JobStore | None = None,
) -> tuple[ClaimJobService, InMemoryJobQueue, ClaimProcessingWorker]:
    queue = InMemoryJobQueue()
    job_service = ClaimJobService(job_store or InMemoryJobStore(), queue)
    worker = ClaimProcessingWorker(
        job_service=job_service,
        queue=queue,
        dataset_service=DatasetService(dataset_root),
        document_processor=processor or DocumentProcessor(),
        evidence_extractor=evidence_extractor or EvidenceExtractor(),
        fraud_signal_service=FraudSignalService(),
        policy_context_resolver=PolicyContextResolver(
            policy_lookup
            if policy_lookup is not None
            else UnavailableMemberPolicyLookup()
        ),
        claim_adjudication_service=ClaimAdjudicationService(),
        policy_reasoning_service=(
            policy_reasoning_service or PolicyClauseReasoningService()
        ),
        lease_seconds=lease_seconds,
        max_processing_attempts=max_processing_attempts,
    )
    return job_service, queue, worker


def _request(
    *,
    claim_id: str = "CLM001",
    files: list[str] | None = None,
    policy_number: str | None = "POL-001",
) -> ClaimEvaluationRequest:
    return ClaimEvaluationRequest(
        claim_id=claim_id,
        policy_number=policy_number,
        files=files if files is not None else ["bill.pdf"],
        network=False,
    )


def test_worker_processes_claim_and_stores_extracted_evidence(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    job_service, queue, worker = _make_worker(tmp_path)
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    result = completed.result
    assert result is not None
    assert result.evidence.claim_id == "CLM001"
    assert result.evidence.patient_names is not None
    assert result.evidence.patient_names[0].extracted_value == "Riya Sharma"
    assert result.evidence.patient_names[0].source_filename == "bill.pdf"
    assert result.fraud_signals.claim_id == "CLM001"
    assert result.fraud_signals.signals == ()
    assert result.adjudication is not None
    assert result.adjudication.decision is Decision.REVIEW
    assert result.adjudication.payable_amount is None
    assert result.adjudication.adjudication_result is None
    assert result.adjudication.source_evidence is result.evidence
    assert result.adjudication.policy_context.unavailable_fields
    assert result.policy_reasoning
    assert all(
        reasoning.status is PolicyReasoningStatus.NEEDS_REVIEW
        for reasoning in result.policy_reasoning
    )
    assert all(not reasoning.citations for reasoning in result.policy_reasoning)
    assert queue.dequeue(queued.job_id) is None


def test_uploaded_policy_evidence_reaches_worker_and_database(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'policy-evidence.sqlite'}")
    create_test_schema(engine)
    dataset_root = tmp_path / "dataset"
    dataset_service = DatasetService(dataset_root)
    claim_id = "SYNTHETIC-UPLOADED-POLICY"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Policy\nNumber:\nPOL-UPLOAD-2027-001")
    document = pdf.tobytes()
    pdf.close()
    reference = dataset_service.store_uploaded_document(
        claim_id,
        "member-card.pdf",
        document,
    )
    job_service, _, worker = _make_worker(
        dataset_root,
        job_store=SQLAlchemyJobStore(engine),
    )
    queued = job_service.submit(
        ClaimEvaluationRequest(
            claim_id=claim_id,
            policy_number=None,
            files=[reference],
            network=None,
        )
    )

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    candidates = completed.result.evidence.policy_numbers
    assert candidates is not None
    assert candidates[0].extracted_value == "POL-UPLOAD-2027-001"
    assert candidates[0].source_filename == "member-card.pdf"
    assert candidates[0].page_number == 1
    assert candidates[0].supporting_text == (
        "Policy Number: POL-UPLOAD-2027-001"
    )
    with engine.connect() as connection:
        stored_policy_number = connection.execute(
            text(
                "SELECT policy_number FROM claim_jobs WHERE job_id = :job_id"
            ),
            {"job_id": queued.job_id},
        ).scalar_one()
    assert stored_policy_number == "POL-UPLOAD-2027-001"
    engine.dispose()


def test_worker_completes_claim_with_manifest_policy_number(
    tmp_path: Path,
) -> None:
    policy_number = "STH2400074"
    _write_dataset(
        tmp_path,
        policy_number=policy_number,
        document_filename="scan_01.pdf",
    )
    job_service, _, worker = _make_worker(tmp_path)

    queued = worker.submit_claim(
        _request(
            policy_number=policy_number,
            files=["scan_01.pdf"],
        )
    )
    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY


def test_worker_routes_conflicting_supplied_policy_number_to_review(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        policy_number="STH2400074",
        document_text=(
            "Policy Number: STH2400074\n"
            "Patient Name: Synthetic Member\n"
            "Invoice Number: INV-123"
        ),
        document_filename="scan_01.pdf",
    )
    job_service, _, worker = _make_worker(tmp_path)

    queued = worker.submit_claim(
        _request(
            policy_number="POL-001",
            files=["scan_01.pdf"],
        )
    )
    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert completed.result is not None
    assert completed.result.adjudication.decision is Decision.REVIEW
    assert completed.result.adjudication.policy_context.lookup_operation is None
    assert any(
        "conflicts with document evidence" in reason
        for reason in completed.result.unresolved_reasons
    )


@pytest.mark.parametrize(
    ("admission_date", "expected_rules_version"),
    [
        ("2026-12-31", "m6"),
        ("2027-01-01", "m7"),
    ],
)
def test_worker_pins_rules_version_when_claim_is_queued(
    tmp_path: Path,
    admission_date: str,
    expected_rules_version: str,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Discharge Summary\n"
            "Patient Name: Riya Sharma\n"
            f"Admission Date: {admission_date}\n"
            f"Discharge Date: {admission_date}\n"
            "Diagnosis: Dialysis\n"
            "Day-care dialysis\n"
            "Invoice Number: INV-123"
        ),
    )
    job_service, _, worker = _make_worker(tmp_path)

    queued = worker.submit_claim(_request())

    assert queued.rules_version.value == expected_rules_version
    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.rules_version is queued.rules_version
    assert completed.result is not None
    assert completed.result.claim_type.value == "day_care"


def test_worker_stores_fraud_signals_with_evidence(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path, duplicate_copy=True)
    job_service, _, worker = _make_worker(tmp_path)
    queued = job_service.submit(
        _request(files=["bill.pdf", "bill_copy.pdf"])
    )

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert completed.result is not None
    assert completed.result.evidence.claim_id == "CLM001"
    signal = completed.result.fraud_signals.signals[0]
    assert signal.signal_type is FraudSignalType.DUPLICATE_DOCUMENT
    assert signal.classification is SignalClassification.CONFIRMED_INCONSISTENCY
    assert {
        item.source_filename for item in signal.supporting_evidence
    } == {"bill.pdf", "bill_copy.pdf"}
    assert completed.result.adjudication is not None
    assert completed.result.adjudication.decision is Decision.REVIEW
    assert completed.result.adjudication.source_evidence is (
        completed.result.evidence
    )


class VerifiedMemberPolicyLookup:
    def __init__(self) -> None:
        self.requests: list[MemberPolicyLookupRequest] = []

    def lookup(
        self,
        request: MemberPolicyLookupRequest,
    ) -> PolicyMemberLookupData:
        self.requests.append(request)
        return PolicyMemberLookupData(
            policy_product=PolicyFieldValue.verified(
                PolicyProduct.FAMILY_FLOATER
            ),
            admission_age=PolicyFieldValue.verified(42),
            sum_insured=PolicyFieldValue.verified(Decimal("500000")),
            first_policy_start_date=PolicyFieldValue.verified(
                date(2020, 1, 1)
            ),
            remaining_annual_limit=PolicyFieldValue.verified(
                Decimal("125000")
            ),
            continuous_coverage_confirmed=PolicyFieldValue.verified(True),
        )


class FirstRetrievedClauseProvider:
    provider_name = "mock"
    model_name = "mock-model"

    def __init__(self) -> None:
        self.prompts: list[PolicyReasoningPrompt] = []

    def generate(
        self,
        prompt: PolicyReasoningPrompt,
    ) -> PolicyReasoningDraft:
        self.prompts.append(prompt)
        clause = prompt.clauses[0]
        evidence = prompt.supporting_evidence[0]
        return PolicyReasoningDraft(
            reasoning="The supplied wording identifies a condition-specific limit.",
            citations=(
                ClauseReasoningDraft(
                    clause_id=clause.clause_id,
                    quotation=clause.source_wording,
                    interpretation=(
                        "This clause may apply to the extracted diagnosis."
                    ),
                    supporting_evidence_ids=(evidence.evidence_id,),
                ),
            ),
        )


class FixedEvidenceExtractor(EvidenceExtractor):
    def __init__(self, evidence: EvidenceExtractionResult) -> None:
        self._evidence = evidence

    def extract(
        self,
        processing_result: ClaimProcessingResult,
    ) -> EvidenceExtractionResult:
        return self._evidence


def _diagnosis_evidence() -> EvidenceExtractionResult:
    diagnosis = EvidenceCandidate(
        field_name=EvidenceField.DIAGNOSIS,
        extracted_value="Cataract",
        normalized_value="cataract",
        original_text="Diagnosis: Cataract",
        supporting_text="Diagnosis: Cataract",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    policy_number = EvidenceCandidate(
        field_name=EvidenceField.POLICY_NUMBER,
        extracted_value="POL-001",
        normalized_value="pol-001",
        original_text="POL-001",
        supporting_text="Policy Number: POL-001",
        source_filename="bill.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    return EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=None,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=[diagnosis],
        doctor_names=None,
        bill_line_items=None,
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
        policy_numbers=[policy_number],
    )


def test_worker_uses_verified_policy_context_without_inventing_claim_facts(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    lookup = VerifiedMemberPolicyLookup()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_lookup=lookup,
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    outcome = completed.result.adjudication
    assert outcome is not None
    assert outcome.policy_context.context is not None
    assert outcome.policy_context.context.policy_product is (
        PolicyProduct.FAMILY_FLOATER
    )
    assert outcome.policy_context.context.admission_age == 42
    assert outcome.policy_context.context.sum_insured == Decimal("500000")
    assert outcome.policy_context.context.remaining_annual_limit == (
        Decimal("125000")
    )
    assert outcome.decision is Decision.REVIEW
    assert outcome.payable_amount is None
    assert any(
        "hospitalization duration" in reason.casefold()
        for reason in outcome.review_reasons
    )
    assert lookup.requests == [MemberPolicyLookupRequest("POL-001")]


class SyntheticGetPolicyTransport:
    actions = {
        "Login": "urn:test:Login",
        "GetPolicy": "urn:test:GetPolicy",
        "SubmitClaimDecision": "urn:test:SubmitClaimDecision",
        "GetClaimStatus": "urn:test:GetClaimStatus",
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bytes, float]] = []
        self.requested_policy_number: str | None = None

    def post(
        self,
        endpoint: str,
        soap_action: str,
        body: bytes,
        timeout_seconds: float,
    ) -> SoapHttpResponse:
        self.calls.append((endpoint, soap_action, body, timeout_seconds))
        request_root = ET.fromstring(body)
        operation = request_root.find(
            f"./{{{SOAP_NAMESPACE}}}Body/{{{CORE_NAMESPACE}}}*"
        )
        assert operation is not None
        operation_name = operation.tag.rsplit("}", maxsplit=1)[-1]

        response_root = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
        response_body = ET.SubElement(
            response_root,
            f"{{{SOAP_NAMESPACE}}}Body",
        )
        if operation_name == "Login":
            response = ET.SubElement(
                response_body,
                f"{{{CORE_NAMESPACE}}}LoginResponse",
            )
            ET.SubElement(
                response,
                f"{{{CORE_NAMESPACE}}}SessionToken",
            ).text = "synthetic-session"
        else:
            assert operation_name == "GetPolicy"
            self.requested_policy_number = operation.findtext(
                f"{{{CORE_NAMESPACE}}}PolicyNumber"
            )
            response = ET.SubElement(
                response_body,
                f"{{{CORE_NAMESPACE}}}GetPolicyResponse",
            )
            policy = ET.SubElement(
                response,
                f"{{{CORE_NAMESPACE}}}Policy",
            )
            for name, value in (
                ("PolicyNumber", self.requested_policy_number or ""),
                ("Plan", "Family Floater"),
                ("MemberName", "Synthetic Member"),
                ("Age", "42"),
                ("SumInsured", "500000"),
                ("FirstPolicyStartDate", "2020-01-01"),
            ):
                ET.SubElement(
                    policy,
                    f"{{{CORE_NAMESPACE}}}{name}",
                ).text = value

        return SoapHttpResponse(
            status_code=200,
            body=ET.tostring(
                response_root,
                encoding="utf-8",
                xml_declaration=True,
            ),
        )


def test_worker_uses_extracted_policy_with_synthetic_starr_transport(
    tmp_path: Path,
) -> None:
    policy_number = "POL-SYNTH-77"
    _write_dataset(
        tmp_path,
        policy_number="MANIFEST-METADATA-IGNORED",
        claim_id="SYNTHETIC-POLICY-FLOW",
        document_text=(
            f"Policy Number: {policy_number}\n"
            "Diagnosis: Cataract"
        ),
    )
    transport = SyntheticGetPolicyTransport()
    settings = Settings(
        _env_file=None,
        starr_soap_base_url="https://starr.example.invalid",
        starr_soap_endpoint_path="/core",
        starr_soap_username=SecretStr("synthetic-user"),
        starr_soap_password=SecretStr("synthetic-password"),
        starr_soap_actions=SyntheticGetPolicyTransport.actions,
        starr_soap_retry_attempts=1,
    )
    soap_adapter = StarrSoapAdapter(transport, settings)
    provider = FirstRetrievedClauseProvider()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_lookup=StarrPolicyMemberLookup(soap_adapter),
        policy_reasoning_service=PolicyClauseReasoningService(provider),
    )
    queued = job_service.submit(
        ClaimEvaluationRequest(
            claim_id="SYNTHETIC-POLICY-FLOW",
            files=["bill.pdf"],
            network=False,
        )
    )

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    assert completed.result.evidence.policy_numbers is not None
    evidence = completed.result.evidence.policy_numbers[0]
    assert evidence.extracted_value == policy_number
    assert evidence.source_filename == "bill.pdf"
    assert evidence.page_number == 1
    assert transport.requested_policy_number == policy_number
    assert [call[1] for call in transport.calls] == [
        SyntheticGetPolicyTransport.actions["Login"],
        SyntheticGetPolicyTransport.actions["GetPolicy"],
    ]
    assert all(
        call[0] == "https://starr.example.invalid/core"
        for call in transport.calls
    )
    context = completed.result.adjudication.policy_context.context
    assert context is not None
    assert (
        context.policy_product is PolicyProduct.FAMILY_FLOATER
    )
    assert context.admission_age == 42
    assert context.sum_insured == Decimal("500000")
    assert (
        completed.result.adjudication.policy_context.member_name.value
        == "Synthetic Member"
    )
    assert provider.prompts
    assert provider.prompts[0].product_name == "Starr Family Floater"
    assert all(
        clause.product_name == "Starr Family Floater"
        for clause in provider.prompts[0].clauses
    )
    assert completed.result.adjudication.decision is Decision.REVIEW


def test_worker_does_not_lookup_missing_or_ambiguous_document_policy(
    tmp_path: Path,
) -> None:
    for text, expected_reason in (
        (
            "Diagnosis: Cataract",
            "could not be verified",
        ),
        (
            "Policy Number: POL-SYNTH-1\n"
            "Policy Number: POL-SYNTH-2\n"
            "Diagnosis: Cataract",
            "Conflicting policy numbers",
        ),
    ):
        claim_root = tmp_path / expected_reason.replace(" ", "_")
        _write_dataset(
            claim_root,
            document_text=text,
        )
        lookup = VerifiedMemberPolicyLookup()
        job_service, _, worker = _make_worker(
            claim_root,
            policy_lookup=lookup,
        )
        queued = job_service.submit(
            _request(policy_number=None)
        )

        worker.process_queued_job(queued.job_id)

        completed = job_service.get(queued.job_id)
        assert completed is not None
        assert completed.state is JobState.READY
        assert completed.result is not None
        assert lookup.requests == []
        assert completed.result.adjudication.decision is Decision.REVIEW
        assert any(
            expected_reason in reason
            for reason in completed.result.unresolved_reasons
        )


def test_worker_routes_starr_policy_not_found_to_officer_review(
    tmp_path: Path,
) -> None:
    class PolicyNotFoundLookup:
        def lookup(
            self,
            request: MemberPolicyLookupRequest,
        ) -> PolicyMemberLookupData:
            assert request.policy_number == "POL-SYNTH-404"
            raise StarrPolicyNotFoundError(
                "POLICY_NOT_FOUND",
                operation="GetPolicy",
            )

    _write_dataset(
        tmp_path,
        document_text=(
            "Policy Number: POL-SYNTH-404\n"
            "Diagnosis: Cataract"
        ),
    )
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_lookup=PolicyNotFoundLookup(),
    )
    queued = job_service.submit(_request(policy_number=None))

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert completed.result is not None
    policy_context = completed.result.adjudication.policy_context
    assert policy_context.lookup_failure_code == "policy_not_found"
    assert policy_context.lookup_operation == "GetPolicy"
    assert completed.result.adjudication.decision is Decision.REVIEW
    assert any(
        "did not find" in reason
        for reason in completed.result.unresolved_reasons
    )


def test_worker_stores_validated_policy_reasoning_without_changing_adjudication(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    evidence = _diagnosis_evidence()
    provider = FirstRetrievedClauseProvider()
    reasoning_service = PolicyClauseReasoningService(provider)
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_lookup=VerifiedMemberPolicyLookup(),
        evidence_extractor=FixedEvidenceExtractor(evidence),
        policy_reasoning_service=reasoning_service,
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    result = completed.result
    assert result.evidence is evidence
    assert result.adjudication.source_evidence is evidence
    assert result.adjudication.decision is Decision.REVIEW
    assert result.adjudication.payable_amount is None
    assert provider.prompts
    assert any(
        item.field_name == EvidenceField.DIAGNOSIS.value
        for item in provider.prompts[0].supporting_evidence
    )
    assert "Do not calculate payable amounts" in (
        provider.prompts[0].instructions
    )
    assert result.policy_reasoning[0].status is PolicyReasoningStatus.ANSWERED
    assert result.policy_reasoning[0].provider_name == "mock"
    assert result.policy_reasoning[0].model_name == "mock-model"
    citation = result.policy_reasoning[0].citations[0]
    assert citation.clause_id == provider.prompts[0].clauses[0].clause_id
    assert citation.quotation == provider.prompts[0].clauses[0].source_wording
    assert citation.supporting_evidence[0].claim_id == "CLM001"


def test_worker_uses_document_product_for_reasoning_when_core_is_unavailable(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Starr Smart Health: Policy Wording\n"
            "Policy Number: POL-001\n"
            "Diagnosis: Cataract"
        ),
    )
    provider = FirstRetrievedClauseProvider()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_reasoning_service=PolicyClauseReasoningService(provider),
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    result = completed.result
    policy_context = result.adjudication.policy_context
    assert policy_context.context is None
    assert "policy_product" in policy_context.unavailable_fields
    assert not policy_context.product_conflict
    assert result.adjudication.decision is Decision.REVIEW
    assert result.evidence.policy_products is not None
    product_evidence = result.evidence.policy_products[0]
    assert product_evidence.source_filename == "bill.pdf"
    assert product_evidence.page_number == 1
    assert product_evidence.extraction_method is ExtractionMethod.PDF_TEXT
    assert provider.prompts
    assert all(
        prompt.product_name == "Starr Smart Health"
        for prompt in provider.prompts
    )
    assert any(
        reasoning.status is PolicyReasoningStatus.ANSWERED
        for reasoning in result.policy_reasoning
    )


def test_worker_prefers_core_product_and_reviews_document_conflict(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Starr Smart Health: Policy Wording\n"
            "Policy Number: POL-001\n"
            "Diagnosis: Cataract"
        ),
    )
    provider = FirstRetrievedClauseProvider()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_lookup=VerifiedMemberPolicyLookup(),
        policy_reasoning_service=PolicyClauseReasoningService(provider),
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    result = completed.result
    policy_context = result.adjudication.policy_context
    assert policy_context.context is not None
    assert policy_context.context.policy_product is PolicyProduct.FAMILY_FLOATER
    assert policy_context.product_conflict
    assert any("conflicts" in reason for reason in policy_context.review_reasons)
    assert result.policy_reasoning
    assert all(
        reasoning.status is PolicyReasoningStatus.NEEDS_REVIEW
        and reasoning.failure_code == "conflicting_evidence"
        for reasoning in result.policy_reasoning
    )
    assert provider.prompts == []


def test_worker_keeps_ambiguous_document_product_in_review(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Starr Smart Health: Policy Wording\n"
            "Starr Senior Care: Policy Wording\n"
            "Policy Number: POL-001\n"
            "Diagnosis: Cataract"
        ),
    )
    provider = FirstRetrievedClauseProvider()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_reasoning_service=PolicyClauseReasoningService(provider),
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    result = completed.result
    assert result.adjudication.policy_context.context is None
    assert result.adjudication.policy_context.product_conflict
    assert result.evidence.policy_products is not None
    assert len(result.evidence.policy_products) == 2
    assert EvidenceField.POLICY_PRODUCT in result.evidence.conflicting_fields
    assert result.adjudication.policy_context.context is None
    assert result.policy_reasoning
    assert all(
        reasoning.status is PolicyReasoningStatus.NEEDS_REVIEW
        for reasoning in result.policy_reasoning
    )
    assert provider.prompts == []


def test_worker_requires_review_when_policy_product_is_missing(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Policy Number: POL-001\n"
            "Plan: Premium Plus\n"
            "Diagnosis: Cataract"
        ),
    )
    provider = FirstRetrievedClauseProvider()
    job_service, _, worker = _make_worker(
        tmp_path,
        policy_reasoning_service=PolicyClauseReasoningService(provider),
    )
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.result is not None
    result = completed.result
    policy_context = result.adjudication.policy_context
    assert policy_context.context is None
    assert "policy_product" in policy_context.unavailable_fields
    assert result.adjudication.decision is Decision.REVIEW
    assert result.policy_reasoning
    assert all(
        reasoning.status is PolicyReasoningStatus.NEEDS_REVIEW
        and reasoning.failure_code == "policy_context_unavailable"
        for reasoning in result.policy_reasoning
    )
    assert provider.prompts == []


@pytest.mark.parametrize(
    ("claim_id", "files"),
    [
        ("CLM404", ["bill.pdf"]),
        ("CLM001", ["not-in-manifest.pdf"]),
    ],
)
def test_worker_marks_unknown_claim_or_file_failed(
    tmp_path: Path,
    claim_id: str,
    files: list[str],
) -> None:
    _write_dataset(tmp_path)
    job_service, _, worker = _make_worker(tmp_path)
    queued = job_service.submit(_request(claim_id=claim_id, files=files))

    worker.process_queued_job(queued.job_id)

    failed = job_service.get(queued.job_id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.result is None


class FailingDocumentProcessor(DocumentProcessor):
    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        raise RuntimeError(
            "Patient: Riya Sharma; document text: private invoice contents; "
            "password=not-for-logs"
        )


class PausedDocumentProcessor(DocumentProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.started = Event()
        self.resume = Event()
        self.finished = Event()

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        self.started.set()
        try:
            if not self.resume.wait(timeout=5):
                raise TimeoutError("test processor was not resumed")
            return super().process_claim(claim)
        finally:
            self.finished.set()


def test_worker_marks_document_processing_failure_failed(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_dataset(tmp_path)
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=FailingDocumentProcessor(),
    )
    queued = job_service.submit(_request())

    with caplog.at_level(logging.ERROR, logger="app.worker"):
        worker.process_queued_job(queued.job_id)

    failed = job_service.get(queued.job_id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.result is None
    assert failed.processing_error == "RuntimeError"
    assert failed.attempt_count == 1
    assert "exception_message=<exception message redacted>" in caplog.text
    assert "Traceback (most recent call last):" in caplog.text
    assert "in process_claim" in caplog.text
    assert "Riya Sharma" not in caplog.text
    assert "private invoice contents" not in caplog.text
    assert "password=not-for-logs" not in caplog.text


class FlakyDocumentProcessor(DocumentProcessor):
    def __init__(self, fail_on_calls: set[int]) -> None:
        super().__init__()
        self.fail_on_calls = fail_on_calls
        self.calls = 0

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        self.calls += 1
        if self.calls in self.fail_on_calls:
            raise TimeoutError("temporary storage read timeout")
        return super().process_claim(claim)


class PersistentlyFailingDocumentProcessor(DocumentProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        self.calls += 1
        raise TimeoutError("temporary storage read timeout")


def test_worker_retries_transient_failure_without_changing_pinned_version(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Discharge Summary\n"
            "Patient Name: Riya Sharma\n"
            "Admission Date: 2027-01-03\n"
            "Discharge Date: 2027-01-03\n"
            "Diagnosis: Dialysis\n"
            "Day-care dialysis\n"
            "Invoice Number: INV-123"
        ),
    )
    processor = FlakyDocumentProcessor({1})
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        max_processing_attempts=3,
    )

    queued = job_service.submit(
        _request(),
        rules_version=RulesVersion.M7,
    )
    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert completed.attempt_count == 2
    assert completed.rules_version is queued.rules_version
    assert completed.request == queued.request
    assert completed.processing_error == "TransientDocumentProcessingError"
    assert processor.calls == 2


def test_worker_stops_after_bounded_transient_retries(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    processor = PersistentlyFailingDocumentProcessor()
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        max_processing_attempts=3,
    )
    queued = job_service.submit(
        _request(),
        rules_version=RulesVersion.M7,
    )

    worker.process_queued_job(queued.job_id)

    failed = job_service.get(queued.job_id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.attempt_count == 3
    assert failed.rules_version is queued.rules_version
    assert failed.processing_error == "TransientDocumentProcessingError"
    assert processor.calls == 3


def test_submission_retries_transient_preflight_before_pinning_rules_version(
    tmp_path: Path,
) -> None:
    _write_dataset(
        tmp_path,
        document_text=(
            "Admission Date: 2027-01-03\n"
            "Discharge Date: 2027-01-03\n"
            "Diagnosis: Dialysis"
        ),
    )
    processor = FlakyDocumentProcessor({1})
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        max_processing_attempts=3,
    )

    queued = worker.submit_claim(_request())
    worker.process_queued_job(queued.job_id)

    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert completed.rules_version is RulesVersion.M7
    assert completed.attempt_count == 1
    assert processor.calls == 2


def test_worker_does_not_retry_permanent_dataset_validation_failure(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    job_service, _, worker = _make_worker(tmp_path, max_processing_attempts=3)
    queued = job_service.submit(
        _request(files=["missing.pdf"])
    )

    worker.process_queued_job(queued.job_id)

    failed = job_service.get(queued.job_id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.attempt_count == 1
    assert failed.processing_error == "ValueError"


def test_worker_renews_lease_during_long_processing(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    processor = PausedDocumentProcessor()
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        lease_seconds=0.15,
    )
    queued = job_service.submit(_request())
    worker_thread = Thread(
        target=worker.process_queued_job,
        args=(queued.job_id,),
    )
    worker_thread.start()

    assert processor.started.wait(timeout=5)
    time.sleep(0.2)
    competing_claim = job_service.claim_for_processing(
        queued.job_id,
        "competing-worker",
        1,
    )
    processor.resume.set()
    worker_thread.join(timeout=10)

    assert competing_claim is None
    assert not worker_thread.is_alive()
    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY


def test_worker_shutdown_waits_for_active_job_to_finish(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    processor = PausedDocumentProcessor()
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        lease_seconds=1,
    )
    queued = job_service.submit(_request())

    async def run_lifecycle() -> None:
        processing = asyncio.create_task(
            worker.process_queued_job_background(queued.job_id)
        )
        assert await asyncio.to_thread(processor.started.wait, 5)
        shutdown = asyncio.create_task(worker.shutdown(2))
        await asyncio.sleep(0.05)
        processor.resume.set()
        await shutdown
        await processing

    asyncio.run(run_lifecycle())
    completed = job_service.get(queued.job_id)
    assert completed is not None
    assert completed.state is JobState.READY
    assert processor.finished.is_set()


def test_worker_shutdown_timeout_stops_heartbeat_for_recovery(
    tmp_path: Path,
) -> None:
    _write_dataset(tmp_path)
    processor = PausedDocumentProcessor()
    job_service, _, worker = _make_worker(
        tmp_path,
        processor=processor,
        lease_seconds=1,
    )
    queued = job_service.submit(_request())

    async def run_shutdown() -> None:
        processing = asyncio.create_task(
            worker.process_queued_job_background(queued.job_id)
        )
        assert await asyncio.to_thread(processor.started.wait, 5)
        await worker.shutdown(0.05)
        await asyncio.gather(processing, return_exceptions=True)

    asyncio.run(run_shutdown())
    interrupted = job_service.get(queued.job_id)
    assert interrupted is not None
    assert interrupted.state is JobState.PROCESSING
    assert interrupted.result is None
    lease_expires_at = interrupted.lease_expires_at
    assert lease_expires_at is not None
    time.sleep(0.1)
    unchanged_lease = job_service.get(queued.job_id)
    assert unchanged_lease is not None
    assert unchanged_lease.lease_expires_at == lease_expires_at

    processor.resume.set()
    assert processor.finished.wait(timeout=5)

    time.sleep(1)
    assert queued.job_id in job_service.recoverable_job_ids()


def test_worker_marks_unreadable_document_failed(tmp_path: Path) -> None:
    _write_dataset(tmp_path, valid_pdf=False)
    job_service, _, worker = _make_worker(tmp_path)
    queued = job_service.submit(_request())

    worker.process_queued_job(queued.job_id)

    failed = job_service.get(queued.job_id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.result is None
