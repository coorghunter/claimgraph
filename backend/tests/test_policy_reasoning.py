import json
import socket
from dataclasses import dataclass
from urllib.error import URLError

import pytest
from pydantic import SecretStr, ValidationError

from app.document_processing import ExtractionMethod
from app.evidence.models import (
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)
from app.policy_reasoning import (
    ClauseReasoningDraft,
    OpenAICompatiblePolicyReasoningProvider,
    PolicyReasoningHttpResponse,
    PolicyReasoningDraft,
    PolicyReasoningPrompt,
    PolicyClauseReasoningService,
    PolicyReasoningProviderError,
    PolicyReasoningStatus,
)
from app.core.config import Settings


_HOSPITALISATION_QUOTE = (
    "Hospitalisation means admission for at least 24 consecutive hours, "
    "except day care procedures listed in Annexure II."
)


@dataclass
class FakeReasoningProvider:
    draft: PolicyReasoningDraft
    prompt: PolicyReasoningPrompt | None = None

    def generate(self, prompt: PolicyReasoningPrompt) -> PolicyReasoningDraft:
        self.prompt = prompt
        return self.draft


@dataclass
class FakeReasoningTransport:
    response: PolicyReasoningHttpResponse | None = None
    error: Exception | None = None
    request: tuple[str, dict[str, str], bytes, float] | None = None

    def post(
        self,
        endpoint: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> PolicyReasoningHttpResponse:
        self.request = (endpoint, headers, body, timeout_seconds)
        if self.error is not None:
            raise self.error
        if self.response is None:
            raise AssertionError("Fake transport has no response")
        return self.response


def _provider_response(
    *,
    clause_id: str = "1.1",
    quotation: str = _HOSPITALISATION_QUOTE,
    evidence_ids: list[str] | None = None,
    extra: dict[str, object] | None = None,
) -> PolicyReasoningHttpResponse:
    output: dict[str, object] = {
        "reasoning": "The cited wording describes the hospitalization threshold.",
        "citations": [
            {
                "clause_id": clause_id,
                "quotation": quotation,
                "interpretation": "The evidence should be checked against this clause.",
                "supporting_evidence_ids": evidence_ids or ["E1"],
            }
        ],
        "uncertainty": None,
        "review_recommended": False,
        "review_reason": None,
    }
    if extra:
        output.update(extra)
    completion = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(output),
                }
            }
        ]
    }
    return PolicyReasoningHttpResponse(
        status_code=200,
        body=json.dumps(completion).encode(),
    )


def _provider(
    transport: FakeReasoningTransport,
) -> OpenAICompatiblePolicyReasoningProvider:
    return OpenAICompatiblePolicyReasoningProvider(
        model_name="mock-model",
        endpoint="https://llm.example/v1/chat/completions",
        api_key="mock-api-key",
        timeout_seconds=3,
        transport=transport,
    )


def _evidence() -> EvidenceExtractionResult:
    admission_date = EvidenceCandidate(
        field_name=EvidenceField.ADMISSION_DATE,
        extracted_value="2026-01-02",
        normalized_value="2026-01-02",
        original_text="Admission: 2026-01-02",
        supporting_text="Admission: 2026-01-02",
        source_filename="discharge.pdf",
        page_number=1,
        extraction_method=ExtractionMethod.PDF_TEXT,
    )
    return EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=None,
        hospital_names=None,
        admission_dates=[admission_date],
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=None,
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )


def _evidence_with_policy_identity() -> EvidenceExtractionResult:
    policy_number = EvidenceCandidate(
        field_name=EvidenceField.POLICY_NUMBER,
        extracted_value="STH2402257",
        normalized_value="STH2402257",
        original_text="Policy Number: STH2402257",
        supporting_text="Policy Number: STH2402257",
        source_filename="policy_card.pdf",
        page_number=2,
        extraction_method=ExtractionMethod.OCR,
        confidence=0.97,
    )
    policy_product = EvidenceCandidate(
        field_name=EvidenceField.POLICY_PRODUCT,
        extracted_value="Starr Senior Care",
        normalized_value="Starr Senior Care",
        original_text="Product: Starr Senior Care",
        supporting_text="Product: Starr Senior Care",
        source_filename="policy_card.pdf",
        page_number=2,
        extraction_method=ExtractionMethod.OCR,
        confidence=0.94,
    )
    member_name = EvidenceCandidate(
        field_name=EvidenceField.PATIENT_NAME,
        extracted_value="Asha Rao",
        normalized_value="Asha Rao",
        original_text="Member Name: Asha Rao",
        supporting_text="Member Name: Asha Rao",
        source_filename="policy_card.pdf",
        page_number=2,
        extraction_method=ExtractionMethod.OCR,
        confidence=0.93,
    )
    return _evidence().model_copy(
        update={
            "policy_numbers": [policy_number],
            "policy_products": [policy_product],
            "patient_names": [member_name],
        }
    )


def _draft(
    *,
    clause_id: str = "1.1",
    quotation: str = _HOSPITALISATION_QUOTE,
    needs_review: bool = False,
) -> PolicyReasoningDraft:
    return PolicyReasoningDraft(
        reasoning="The admission duration should be checked against the clause.",
        citations=(
            ClauseReasoningDraft(
                clause_id=clause_id,
                quotation=quotation,
                interpretation=(
                    "The wording sets a 24-hour threshold; day-care eligibility "
                    "depends on the unavailable annexure."
                ),
                supporting_evidence_ids=("E1",),
            ),
        ),
        needs_review=needs_review,
        review_reason=(
            "Annexure II is unavailable." if needs_review else None
        ),
    )


def test_valid_clause_citation_is_grounded_in_catalog_and_evidence() -> None:
    provider = FakeReasoningProvider(_draft())
    service = PolicyClauseReasoningService(provider)

    result = service.reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert provider.prompt is not None
    assert [clause.clause_id for clause in provider.prompt.clauses] == ["1.1"]
    assert result.status is PolicyReasoningStatus.ANSWERED
    assert result.reasoning == (
        "The admission duration should be checked against the clause."
    )
    assert len(result.citations) == 1
    citation = result.citations[0]
    assert citation.clause_id == "1.1"
    assert citation.product_name == "Starr Senior Care"
    assert citation.source_document == "senior_policy_wording.pdf"
    assert citation.source_page == 1
    assert citation.policy_fact == _HOSPITALISATION_QUOTE
    assert citation.quotation == _HOSPITALISATION_QUOTE
    assert citation.model_interpretation.startswith(
        "The wording sets a 24-hour threshold"
    )
    assert citation.supporting_evidence[0].source_filename == "discharge.pdf"
    assert citation.supporting_evidence[0].evidence_id == "E1"
    assert result.review_reasons == ()


def test_policy_identity_evidence_reaches_provider_with_source_metadata() -> None:
    provider = FakeReasoningProvider(_draft())

    PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence_with_policy_identity(),
        product_name="Starr Senior Care",
    )

    assert provider.prompt is not None
    policy_number = next(
        item
        for item in provider.prompt.supporting_evidence
        if item.field_name == EvidenceField.POLICY_NUMBER.value
    )
    assert policy_number.value == "STH2402257"
    assert policy_number.source_filename == "policy_card.pdf"
    assert policy_number.source_page == 2
    assert policy_number.quotation == "Policy Number: STH2402257"
    assert policy_number.extraction_method == ExtractionMethod.OCR.value
    assert policy_number.confidence == 0.97
    assert {
        item.field_name for item in provider.prompt.supporting_evidence
    } >= {
        EvidenceField.POLICY_NUMBER.value,
        EvidenceField.POLICY_PRODUCT.value,
        EvidenceField.PATIENT_NAME.value,
    }


def test_policy_identity_evidence_bypasses_evidence_field_filter() -> None:
    provider = FakeReasoningProvider(_draft())

    PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence_with_policy_identity(),
        product_name="Starr Senior Care",
        evidence_fields=(EvidenceField.DIAGNOSIS,),
    )

    assert provider.prompt is not None
    prompt_fields = {
        item.field_name for item in provider.prompt.supporting_evidence
    }
    assert prompt_fields == {
        EvidenceField.POLICY_NUMBER.value,
        EvidenceField.POLICY_PRODUCT.value,
        EvidenceField.PATIENT_NAME.value,
    }
    assert any(
        item.value == "STH2402257"
        for item in provider.prompt.supporting_evidence
    )


@pytest.mark.parametrize(
    ("clause_id", "quotation"),
    [
        ("9.9", _HOSPITALISATION_QUOTE),
        ("1.1", "At least 24 hours are required."),
    ],
)
def test_invalid_clause_or_quotation_requires_review(
    clause_id: str,
    quotation: str,
) -> None:
    provider = FakeReasoningProvider(
        _draft(clause_id=clause_id, quotation=quotation)
    )
    result = PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.citations == ()
    assert result.review_reasons


def test_insufficient_evidence_returns_review_without_calling_provider() -> None:
    provider = FakeReasoningProvider(_draft())
    empty_evidence = EvidenceExtractionResult(
        claim_id="CLM001",
        patient_names=None,
        hospital_names=None,
        admission_dates=None,
        discharge_dates=None,
        diagnoses=None,
        doctor_names=None,
        bill_line_items=None,
        total_billed=None,
        invoice_numbers=None,
        conflicting_fields=[],
        financial_validations=[],
    )

    result = PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        empty_evidence,
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.citations == ()
    assert "evidence" in result.review_reasons[0]
    assert provider.prompt is None


def test_model_identified_insufficient_policy_wording_requires_review() -> None:
    provider = FakeReasoningProvider(_draft(needs_review=True))

    result = PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.citations
    assert result.review_reasons == ("Annexure II is unavailable.",)


def test_no_provider_configured_never_makes_an_external_call() -> None:
    result = PolicyClauseReasoningService().reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.citations == ()
    assert "provider is configured" in result.review_reasons[0]


def test_missing_product_is_not_inferred_from_question_text() -> None:
    provider = FakeReasoningProvider(_draft())

    result = PolicyClauseReasoningService(provider).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "policy_context_unavailable"
    assert provider.prompt is None


def test_openai_compatible_provider_sends_only_retrieved_context() -> None:
    transport = FakeReasoningTransport(response=_provider_response())
    service = PolicyClauseReasoningService(_provider(transport))

    result = service.reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.ANSWERED
    assert result.provider_name == "openai_compatible"
    assert result.model_name == "mock-model"
    assert transport.request is not None
    endpoint, headers, body, timeout = transport.request
    assert endpoint == "https://llm.example/v1/chat/completions"
    assert headers["Authorization"] == "Bearer mock-api-key"
    assert headers["User-Agent"] == "ClaimGraph/0.1"
    assert timeout == 3
    request_data = json.loads(body)
    user_content = json.loads(request_data["messages"][1]["content"])
    assert [clause["clause_id"] for clause in user_content["clauses"]] == [
        "1.1"
    ]
    assert [
        item["evidence_id"]
        for item in user_content["supporting_evidence"]
    ] == ["E1"]
    assert "patient_name" not in request_data["messages"][1]["content"]


@pytest.mark.parametrize(
    ("uncertainty", "expected"),
    [
        (False, None),
        (True, "The reasoning provider reported uncertainty."),
        ("The wording is unclear.", "The wording is unclear."),
    ],
)
def test_provider_normalizes_boolean_uncertainty_safely(
    uncertainty: bool | str,
    expected: str | None,
) -> None:
    transport = FakeReasoningTransport(
        response=_provider_response(extra={"uncertainty": uncertainty})
    )
    provider = _provider(transport)
    prompt = PolicyReasoningPrompt(
        question="Synthetic response-format check.",
        product_name="Starr Senior Care",
        clauses=(),
        supporting_evidence=(),
    )

    result = provider.generate(prompt)

    assert result.uncertainty == expected


def test_provider_timeout_falls_back_to_needs_review_without_leaking_error() -> None:
    transport = FakeReasoningTransport(error=TimeoutError("secret details"))
    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "timeout"
    assert result.provider_name == "openai_compatible"
    assert result.model_name == "mock-model"
    assert result.diagnostic_code == "timeout"
    assert result.http_status is None
    assert all("secret details" not in reason for reason in result.review_reasons)


def test_provider_error_falls_back_to_needs_review_safely() -> None:
    transport = FakeReasoningTransport(
        response=PolicyReasoningHttpResponse(
            status_code=503,
            body=b"credential=do-not-store",
        )
    )
    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "provider_http_error"
    assert result.diagnostic_code == "http_status"
    assert result.http_status == 503
    assert "do-not-store" not in " ".join(result.review_reasons)


def test_provider_transport_failure_retains_only_safe_diagnostic(caplog) -> None:
    transport = FakeReasoningTransport(
        error=URLError(socket.gaierror(-2, "private transport detail"))
    )
    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "transport_error"
    assert result.diagnostic_code == "dns_resolution_failed"
    assert result.http_status is None
    assert "private transport detail" not in caplog.text
    assert "openai_compatible" in caplog.text
    assert "mock-model" in caplog.text


def test_malformed_structured_output_falls_back_to_needs_review() -> None:
    transport = FakeReasoningTransport(
        response=_provider_response(extra={"payable_amount": 50000})
    )
    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "invalid_output"
    assert result.diagnostic_code == "invalid_structured_response"
    assert result.citations == ()


def test_provider_uncertainty_and_review_recommendation_are_preserved() -> None:
    transport = FakeReasoningTransport(
        response=_provider_response(
            extra={
                "uncertainty": "The cited wording is incomplete.",
                "review_recommended": True,
                "review_reason": "Manual review is required.",
            }
        )
    )

    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.uncertainty == "The cited wording is incomplete."
    assert result.review_recommended
    assert result.review_reasons == ("Manual review is required.",)


@pytest.mark.parametrize(
    ("clause_id", "evidence_ids"),
    [
        ("9.9", ["E1"]),
        ("1.1", ["E404"]),
    ],
)
def test_provider_cannot_cite_unretrieved_clause_or_evidence(
    clause_id: str,
    evidence_ids: list[str],
) -> None:
    transport = FakeReasoningTransport(
        response=_provider_response(
            clause_id=clause_id,
            evidence_ids=evidence_ids,
        )
    )
    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        _evidence(),
        product_name="Starr Senior Care",
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "citation_validation"
    assert result.diagnostic_code == "citation_validation_failed"
    assert result.citations == ()


def test_conflicting_relevant_facts_skip_provider_call() -> None:
    evidence = _evidence().model_copy(
        update={
            "admission_dates": [
                _evidence().admission_dates[0],
                EvidenceCandidate(
                    field_name=EvidenceField.ADMISSION_DATE,
                    extracted_value="2026-01-03",
                    normalized_value="2026-01-03",
                    original_text="Admission: 2026-01-03",
                    supporting_text="Admission: 2026-01-03",
                    source_filename="second.pdf",
                    page_number=1,
                    extraction_method=ExtractionMethod.PDF_TEXT,
                ),
            ]
        }
    )
    transport = FakeReasoningTransport(response=_provider_response())

    result = PolicyClauseReasoningService(_provider(transport)).reason(
        "Does Starr Senior Care require at least 24 consecutive hours "
        "for hospitalization?",
        evidence,
        product_name="Starr Senior Care",
        evidence_fields=(EvidenceField.ADMISSION_DATE,),
    )

    assert result.status is PolicyReasoningStatus.NEEDS_REVIEW
    assert result.failure_code == "conflicting_evidence"
    assert transport.request is None


def test_provider_settings_require_model_endpoint_and_api_key() -> None:
    settings = Settings(
        _env_file=None,
        policy_reasoning_provider="openai_compatible",
        policy_reasoning_model="mock-model",
        policy_reasoning_endpoint="https://llm.example/v1/chat/completions",
        policy_reasoning_api_key=SecretStr("mock-api-key"),
    )

    assert settings.policy_reasoning_provider == "openai_compatible"
    assert settings.policy_reasoning_api_key is not None

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            policy_reasoning_provider="openai_compatible",
            policy_reasoning_model="mock-model",
            policy_reasoning_endpoint=(
                "https://llm.example/v1/chat/completions"
            ),
        )
