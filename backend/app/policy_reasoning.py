from __future__ import annotations

import json
import logging
import re
import socket
import ssl
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from app.core.config import Settings
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
)

MAX_PROVIDER_RESPONSE_BYTES = 1_000_000
_PROVIDER_FAILURE_CODES = {
    "timeout",
    "transport_error",
    "provider_http_error",
    "response_too_large",
    "invalid_output",
}
_PROVIDER_DIAGNOSTIC_CODES = {
    "connection_refused",
    "connection_reset",
    "dns_resolution_failed",
    "http_status",
    "invalid_structured_response",
    "tls_error",
    "timeout",
    "transport_error",
    "citation_validation_failed",
    "response_too_large",
}
logger = logging.getLogger(__name__)


class PolicyReasoningStatus(str, Enum):
    ANSWERED = "answered"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True)
class PolicyClause:
    product_name: str
    source_document: str
    clause_id: str
    section_heading: str | None
    clause_heading: str | None
    source_page: int
    source_wording: str
    structured_interpretation: str
    uncertainty_or_missing_information: str | None


@dataclass(frozen=True)
class SupportingEvidence:
    evidence_id: str
    claim_id: str
    field_name: str
    value: str
    source_filename: str
    source_page: int
    quotation: str
    extraction_method: str
    confidence: float | None


@dataclass(frozen=True)
class PolicyReasoningPrompt:
    question: str
    product_name: str
    clauses: tuple[PolicyClause, ...]
    supporting_evidence: tuple[SupportingEvidence, ...]
    instructions: str = (
        "Use only the supplied policy wording and extracted evidence. "
        "Keep quoted policy facts separate from interpretation. Cite only "
        "supplied clause IDs and exact quotations. If wording or evidence is "
        "insufficient or uncertain, request review. Return JSON with "
        "reasoning, citations (clause_id, quotation, interpretation, "
        "supporting_evidence_ids), uncertainty (string or null), "
        "review_recommended (boolean), and review_reason (string or null). "
        "Do not calculate payable amounts, co-pay, or "
        "deductions or decide the claim. Deterministic adjudication is "
        "authoritative."
    )


@dataclass(frozen=True)
class ClauseReasoningDraft:
    clause_id: str
    quotation: str
    interpretation: str
    supporting_evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class PolicyReasoningDraft:
    reasoning: str
    citations: tuple[ClauseReasoningDraft, ...]
    needs_review: bool = False
    review_reason: str | None = None
    uncertainty: str | None = None
    review_recommended: bool | None = None


class PolicyReasoningProviderError(Exception):
    def __init__(
        self,
        failure_code: str,
        *,
        diagnostic_code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        safe_code = (
            failure_code
            if failure_code in _PROVIDER_FAILURE_CODES
            else "provider_error"
        )
        self.failure_code = safe_code
        self.diagnostic_code = (
            diagnostic_code
            if diagnostic_code in _PROVIDER_DIAGNOSTIC_CODES
            else None
        )
        self.http_status = (
            http_status
            if http_status is not None and 100 <= http_status <= 599
            else None
        )
        super().__init__(safe_code)


@dataclass(frozen=True)
class PolicyReasoningHttpResponse:
    status_code: int
    body: bytes


class PolicyReasoningTransport(Protocol):
    def post(
        self,
        endpoint: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> PolicyReasoningHttpResponse: ...


class UrllibPolicyReasoningTransport:
    def post(
        self,
        endpoint: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> PolicyReasoningHttpResponse:
        request = Request(
            endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        opener = build_opener(_NoRedirectHandler)
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                return PolicyReasoningHttpResponse(
                    response.status,
                    response.read(MAX_PROVIDER_RESPONSE_BYTES + 1),
                )
        except HTTPError as exc:
            return PolicyReasoningHttpResponse(
                exc.code,
                exc.read(MAX_PROVIDER_RESPONSE_BYTES + 1),
            )
        except (TimeoutError, socket.timeout):
            raise PolicyReasoningProviderError(
                "timeout",
                diagnostic_code="timeout",
            ) from None
        except (URLError, OSError) as exc:
            raise PolicyReasoningProviderError(
                "transport_error",
                diagnostic_code=_transport_diagnostic_code(exc),
            ) from None


def _transport_diagnostic_code(error: BaseException) -> str:
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(cause, socket.gaierror):
        return "dns_resolution_failed"
    if isinstance(cause, ConnectionRefusedError):
        return "connection_refused"
    if isinstance(cause, ConnectionResetError):
        return "connection_reset"
    if isinstance(cause, ssl.SSLError):
        return "tls_error"
    return "transport_error"


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


class _ProviderCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    clause_id: StrictStr
    quotation: StrictStr
    interpretation: StrictStr
    supporting_evidence_ids: list[StrictStr]


class _ProviderStructuredOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reasoning: StrictStr
    citations: list[_ProviderCitation]
    uncertainty: StrictStr | StrictBool | None
    review_recommended: StrictBool
    review_reason: StrictStr | None


class OpenAICompatiblePolicyReasoningProvider:
    provider_name = "openai_compatible"

    def __init__(
        self,
        model_name: str,
        endpoint: str,
        api_key: str,
        timeout_seconds: float,
        transport: PolicyReasoningTransport | None = None,
    ) -> None:
        if not model_name.strip() or not endpoint.strip() or not api_key.strip():
            raise ValueError("Provider model, endpoint, and API key are required")
        if timeout_seconds <= 0:
            raise ValueError("Provider timeout must be greater than zero")
        self.model_name = model_name
        self._endpoint = endpoint
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._transport = transport or UrllibPolicyReasoningTransport()

    def generate(
        self,
        prompt: PolicyReasoningPrompt,
    ) -> PolicyReasoningDraft:
        request_body = json.dumps(
            {
                "model": self.model_name,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": prompt.instructions
                        + "\nReturn exactly the required JSON fields. "
                        + "Do not add financial decisions or amounts.",
                    },
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "question": prompt.question,
                                "product_name": prompt.product_name,
                                "clauses": [
                                    _clause_payload(clause)
                                    for clause in prompt.clauses
                                ],
                                "supporting_evidence": [
                                    _evidence_payload(item)
                                    for item in prompt.supporting_evidence
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    },
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            response = self._transport.post(
                self._endpoint,
                {
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "ClaimGraph/0.1",
                },
                request_body,
                self._timeout_seconds,
            )
        except PolicyReasoningProviderError:
            raise
        except TimeoutError:
            raise PolicyReasoningProviderError(
                "timeout",
                diagnostic_code="timeout",
            ) from None
        except (URLError, OSError) as exc:
            raise PolicyReasoningProviderError(
                "transport_error",
                diagnostic_code=_transport_diagnostic_code(exc),
            ) from None

        if response.status_code < 200 or response.status_code >= 300:
            raise PolicyReasoningProviderError(
                "provider_http_error",
                diagnostic_code="http_status",
                http_status=response.status_code,
            )
        if len(response.body) > MAX_PROVIDER_RESPONSE_BYTES:
            raise PolicyReasoningProviderError(
                "response_too_large",
                diagnostic_code="response_too_large",
                http_status=response.status_code,
            )
        try:
            envelope = json.loads(response.body)
            content = envelope["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("Provider content must be a JSON string")
            output = _ProviderStructuredOutput.model_validate_json(content)
        except (
            IndexError,
            KeyError,
            TypeError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValidationError,
        ):
            raise PolicyReasoningProviderError(
                "invalid_output",
                diagnostic_code="invalid_structured_response",
                http_status=response.status_code,
            ) from None

        citations = tuple(
            ClauseReasoningDraft(
                clause_id=item.clause_id,
                quotation=item.quotation,
                interpretation=item.interpretation,
                supporting_evidence_ids=tuple(
                    item.supporting_evidence_ids
                ),
            )
            for item in output.citations
        )
        uncertainty = output.uncertainty
        if isinstance(uncertainty, bool):
            uncertainty = (
                "The reasoning provider reported uncertainty."
                if uncertainty
                else None
            )
        return PolicyReasoningDraft(
            reasoning=output.reasoning,
            citations=citations,
            needs_review=output.review_recommended,
            review_reason=output.review_reason,
            uncertainty=uncertainty,
            review_recommended=output.review_recommended,
        )


def create_policy_reasoning_provider(
    settings: Settings,
    transport: PolicyReasoningTransport | None = None,
) -> PolicyReasoningProvider | None:
    if settings.policy_reasoning_provider == "disabled":
        return None
    if (
        settings.policy_reasoning_model is None
        or settings.policy_reasoning_endpoint is None
        or settings.policy_reasoning_api_key is None
    ):
        raise ValueError("Policy reasoning provider configuration is incomplete")
    return OpenAICompatiblePolicyReasoningProvider(
        model_name=settings.policy_reasoning_model,
        endpoint=str(settings.policy_reasoning_endpoint),
        api_key=settings.policy_reasoning_api_key.get_secret_value(),
        timeout_seconds=settings.policy_reasoning_timeout_seconds,
        transport=transport,
    )


class PolicyReasoningProvider(Protocol):
    def generate(
        self,
        prompt: PolicyReasoningPrompt,
    ) -> PolicyReasoningDraft: ...


@dataclass(frozen=True)
class ClauseReasoning:
    clause_id: str
    product_name: str
    source_document: str
    source_page: int
    policy_fact: str
    quotation: str
    model_interpretation: str
    supporting_evidence: tuple[SupportingEvidence, ...]


@dataclass(frozen=True)
class PolicyReasoningResult:
    status: PolicyReasoningStatus
    reasoning: str | None
    citations: tuple[ClauseReasoning, ...]
    review_reasons: tuple[str, ...]
    provider_name: str | None = None
    model_name: str | None = None
    uncertainty: str | None = None
    review_recommended: bool = False
    failure_code: str | None = None
    diagnostic_code: str | None = None
    http_status: int | None = None


class PolicyClauseReasoningService:
    def __init__(
        self,
        provider: PolicyReasoningProvider | None = None,
        catalog_path: Path | None = None,
    ) -> None:
        self._provider = provider
        path = catalog_path or _default_catalog_path()
        self._clauses = _load_catalog(path)

    def reason(
        self,
        question: str,
        evidence: EvidenceExtractionResult,
        product_name: str | None = None,
        evidence_fields: tuple[EvidenceField, ...] | None = None,
        product_conflict: bool = False,
    ) -> PolicyReasoningResult:
        normalized_question = question.strip()
        if not normalized_question:
            raise ValueError("A claim question is required")

        provider_name, model_name = _provider_metadata(self._provider)
        if (
            product_conflict
            or EvidenceField.POLICY_PRODUCT in evidence.conflicting_fields
        ):
            return _needs_review(
                "Policy product evidence conflicts and requires review.",
                provider_name,
                model_name,
                failure_code="conflicting_evidence",
            )
        product = _resolve_product(
            product_name,
            self._clauses,
        )
        if product is None:
            return _needs_review(
                "A unique policy product must be identified before reasoning.",
                provider_name,
                model_name,
                failure_code="policy_context_unavailable",
            )

        if _has_conflicting_evidence(evidence, evidence_fields):
            return _needs_review(
                "Relevant extracted facts conflict and require review.",
                provider_name,
                model_name,
                failure_code="conflicting_evidence",
            )
        evidence_references = _evidence_references(
            evidence,
            evidence_fields,
        )
        if not evidence_references:
            return _needs_review(
                "No source-backed extracted evidence is available.",
                provider_name,
                model_name,
                failure_code="missing_evidence",
            )

        clauses = _retrieve_relevant_clauses(
            normalized_question,
            product,
            self._clauses,
        )
        if not clauses:
            return _needs_review(
                "No relevant clause was found in the supplied policy wording.",
                provider_name,
                model_name,
                failure_code="no_relevant_clause",
            )
        if self._provider is None:
            return _needs_review(
                "No policy reasoning provider is configured.",
                failure_code="provider_disabled",
            )

        try:
            draft = self._provider.generate(
                PolicyReasoningPrompt(
                    question=normalized_question,
                    product_name=product,
                    clauses=clauses,
                    supporting_evidence=evidence_references,
                )
            )
        except PolicyReasoningProviderError as exc:
            _log_provider_failure(
                provider_name,
                model_name,
                exc.failure_code,
                exc.diagnostic_code,
                exc.http_status,
            )
            return _needs_review(
                _provider_failure_message(exc.failure_code),
                provider_name,
                model_name,
                failure_code=exc.failure_code,
                diagnostic_code=exc.diagnostic_code,
                http_status=exc.http_status,
            )
        except TimeoutError:
            _log_provider_failure(
                provider_name,
                model_name,
                "timeout",
                "timeout",
                None,
            )
            return _needs_review(
                "Policy reasoning provider timed out.",
                provider_name,
                model_name,
                failure_code="timeout",
                diagnostic_code="timeout",
            )
        except (URLError, OSError) as exc:
            diagnostic_code = _transport_diagnostic_code(exc)
            _log_provider_failure(
                provider_name,
                model_name,
                "transport_error",
                diagnostic_code,
                None,
            )
            return _needs_review(
                "Policy reasoning provider is unavailable.",
                provider_name,
                model_name,
                failure_code="transport_error",
                diagnostic_code=diagnostic_code,
            )
        try:
            result = _validate_draft(
                draft,
                clauses,
                evidence_references,
                provider_name,
                model_name,
            )
            if result.failure_code is not None:
                _log_provider_failure(
                    provider_name,
                    model_name,
                    result.failure_code,
                    result.diagnostic_code,
                    None,
                )
            return result
        except (AttributeError, TypeError, ValueError):
            _log_provider_failure(
                provider_name,
                model_name,
                "invalid_output",
                "invalid_structured_response",
                None,
            )
            return _needs_review(
                "Policy reasoning provider returned invalid structured output.",
                provider_name,
                model_name,
                failure_code="invalid_output",
                diagnostic_code="invalid_structured_response",
            )


def _default_catalog_path() -> Path:
    return (
        Path(__file__).resolve().parents[2]
        / "data"
        / "policies"
        / "structured_policy_catalog.json"
    )


def _load_catalog(path: Path) -> tuple[PolicyClause, ...]:
    catalog = json.loads(path.read_text(encoding="utf-8"))
    policies = catalog.get("policies") if isinstance(catalog, dict) else None
    if not isinstance(policies, list):
        raise ValueError("Policy catalog must contain a policies list")

    clauses: list[PolicyClause] = []
    for policy in policies:
        if not isinstance(policy, dict):
            raise ValueError("Each policy catalog entry must be an object")
        product_name = policy.get("product_name")
        rules = policy.get("rules")
        if not isinstance(product_name, str) or not product_name.strip():
            raise ValueError("Every catalog policy needs a product name")
        if not isinstance(rules, list):
            raise ValueError(f"{product_name} must contain a rules list")

        for rule in rules:
            if not isinstance(rule, dict):
                raise ValueError(f"{product_name} contains an invalid rule")
            source_document = rule.get("source_document")
            clause_id = rule.get("clause_number")
            source_page = rule.get("pdf_page")
            source_wording = rule.get("source_wording")
            interpretation = rule.get("interpretation", {})
            if (
                not isinstance(source_document, str)
                or not source_document.strip()
                or not isinstance(clause_id, str)
                or not clause_id.strip()
                or not isinstance(source_page, int)
                or source_page < 1
                or not isinstance(source_wording, str)
                or not source_wording.strip()
                or not isinstance(interpretation, dict)
            ):
                raise ValueError(
                    f"{product_name} contains a rule missing source metadata"
                )
            clauses.append(
                PolicyClause(
                    product_name=product_name,
                    source_document=source_document,
                    clause_id=clause_id,
                    section_heading=_optional_string(
                        rule.get("section_heading")
                    ),
                    clause_heading=_optional_string(
                        rule.get("clause_heading")
                    ),
                    source_page=source_page,
                    source_wording=source_wording,
                    structured_interpretation=json.dumps(
                        interpretation,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    uncertainty_or_missing_information=_optional_string(
                        rule.get("uncertainty_or_missing_information")
                    ),
                )
            )
    return tuple(clauses)


def _resolve_product(
    explicit_product: str | None,
    clauses: tuple[PolicyClause, ...],
) -> str | None:
    products = tuple(dict.fromkeys(clause.product_name for clause in clauses))
    if explicit_product is None:
        return None
    normalized = _normalize_text(explicit_product)
    return next(
        (
            product
            for product in products
            if _normalize_text(product) == normalized
        ),
        None,
    )


def _retrieve_relevant_clauses(
    question: str,
    product: str,
    catalog_clauses: tuple[PolicyClause, ...],
) -> tuple[PolicyClause, ...]:
    clauses = tuple(
        clause for clause in catalog_clauses if clause.product_name == product
    )
    explicit_ids = set(
        re.findall(r"\b(?:clause\s*)?(\d+\.\d+)\b", question, re.IGNORECASE)
    )
    if explicit_ids:
        return tuple(
            clause for clause in clauses if clause.clause_id in explicit_ids
        )

    question_terms = _keyword_terms(question)
    if not question_terms:
        return ()
    minimum_matches = 1 if len(question_terms) == 1 else 2
    scored: list[tuple[int, PolicyClause]] = []
    for clause in clauses:
        searchable_text = " ".join(
            (
                clause.section_heading or "",
                clause.clause_heading or "",
                clause.source_wording,
                clause.structured_interpretation,
            )
        )
        score = len(question_terms & _keyword_terms(searchable_text))
        if score >= minimum_matches:
            scored.append((score, clause))
    scored.sort(key=lambda pair: (-pair[0], pair[1].clause_id))
    return tuple(clause for _, clause in scored)


def _evidence_references(
    evidence: EvidenceExtractionResult,
    evidence_fields: tuple[EvidenceField, ...] | None = None,
) -> tuple[SupportingEvidence, ...]:
    source_items: list[EvidenceCandidate | BillLineItemEvidence] = []
    for identity_candidates in (
        evidence.policy_numbers,
        evidence.policy_products,
        evidence.patient_names,
    ):
        source_items.extend(identity_candidates or ())

    for field_candidates in (
        evidence.hospital_names,
        evidence.admission_dates,
        evidence.discharge_dates,
        evidence.diagnoses,
        evidence.doctor_names,
        evidence.total_billed,
        evidence.invoice_numbers,
    ):
        source_items.extend(
            item
            for item in field_candidates or ()
            if evidence_fields is None or item.field_name in evidence_fields
        )
    source_items.extend(
        item
        for item in evidence.bill_line_items or ()
        if evidence_fields is None
        or item.field_name in evidence_fields
    )

    references: list[SupportingEvidence] = []
    for index, item in enumerate(source_items, start=1):
        if isinstance(item, EvidenceCandidate):
            field_name = item.field_name.value
            value = item.extracted_value
            extraction_method = item.extraction_method.value
        else:
            field_name = item.field_name.value
            value = f"{item.description}: {item.amount}"
            extraction_method = item.extraction_method.value
        references.append(
            SupportingEvidence(
                evidence_id=f"E{index}",
                claim_id=evidence.claim_id,
                field_name=field_name,
                value=value,
                source_filename=item.source_filename,
                source_page=item.page_number,
                quotation=item.supporting_text,
                extraction_method=extraction_method,
                confidence=item.confidence,
            )
        )
    return tuple(references)


def _has_conflicting_evidence(
    evidence: EvidenceExtractionResult,
    evidence_fields: tuple[EvidenceField, ...] | None,
) -> bool:
    if EvidenceField.POLICY_PRODUCT in evidence.conflicting_fields:
        return True
    relevant_fields = set(
        EvidenceField if evidence_fields is None else evidence_fields
    )
    if set(evidence.conflicting_fields) & relevant_fields:
        return True

    candidates_by_field: dict[EvidenceField, set[str]] = {}
    for candidates in (
        evidence.patient_names,
        evidence.hospital_names,
        evidence.admission_dates,
        evidence.discharge_dates,
        evidence.diagnoses,
        evidence.doctor_names,
        evidence.total_billed,
        evidence.invoice_numbers,
    ):
        for candidate in candidates or ():
            if candidate.field_name not in relevant_fields:
                continue
            candidates_by_field.setdefault(candidate.field_name, set()).add(
                candidate.normalized_value
            )
    return any(len(values) > 1 for values in candidates_by_field.values())


def _clause_payload(clause: PolicyClause) -> dict[str, object]:
    return {
        "product_name": clause.product_name,
        "source_document": clause.source_document,
        "clause_id": clause.clause_id,
        "section_heading": clause.section_heading,
        "clause_heading": clause.clause_heading,
        "source_page": clause.source_page,
        "source_wording": clause.source_wording,
        "structured_interpretation": clause.structured_interpretation,
        "uncertainty_or_missing_information": (
            clause.uncertainty_or_missing_information
        ),
    }


def _evidence_payload(item: SupportingEvidence) -> dict[str, object]:
    return {
        "evidence_id": item.evidence_id,
        "claim_id": item.claim_id,
        "field_name": item.field_name,
        "value": item.value,
        "source_filename": item.source_filename,
        "source_page": item.source_page,
        "quotation": item.quotation,
        "extraction_method": item.extraction_method,
        "confidence": item.confidence,
    }


def _provider_metadata(
    provider: PolicyReasoningProvider | None,
) -> tuple[str | None, str | None]:
    if provider is None:
        return None, None
    name = getattr(provider, "provider_name", type(provider).__name__)
    model = getattr(provider, "model_name", None)
    return (
        name if isinstance(name, str) else type(provider).__name__,
        model if isinstance(model, str) else None,
    )


def _validate_draft(
    draft: PolicyReasoningDraft,
    clauses: tuple[PolicyClause, ...],
    evidence: tuple[SupportingEvidence, ...],
    provider_name: str | None,
    model_name: str | None,
) -> PolicyReasoningResult:
    clauses_by_id = {clause.clause_id: clause for clause in clauses}
    evidence_by_id = {item.evidence_id: item for item in evidence}
    validated: list[ClauseReasoning] = []
    reasons: list[str] = []
    if not draft.reasoning.strip():
        reasons.append("The reasoning provider returned no explanation.")

    for citation in draft.citations:
        clause = clauses_by_id.get(citation.clause_id)
        if clause is None:
            reasons.append(
                f"Unretrieved or unknown clause citation: {citation.clause_id}."
            )
            continue
        if (
            not citation.quotation
            or citation.quotation not in clause.source_wording
        ):
            reasons.append(
                f"Quotation does not exactly match clause "
                f"{citation.clause_id} in the catalog."
            )
            continue
        if not citation.interpretation.strip():
            reasons.append(
                f"No model interpretation was supplied for clause "
                f"{citation.clause_id}."
            )
            continue
        if not citation.supporting_evidence_ids:
            reasons.append(
                f"No supporting evidence was cited for clause "
                f"{citation.clause_id}."
            )
            continue
        if any(
            evidence_id not in evidence_by_id
            for evidence_id in citation.supporting_evidence_ids
        ):
            reasons.append(
                f"Unknown supporting evidence reference for clause "
                f"{citation.clause_id}."
            )
            continue

        validated.append(
            ClauseReasoning(
                clause_id=clause.clause_id,
                product_name=clause.product_name,
                source_document=clause.source_document,
                source_page=clause.source_page,
                policy_fact=clause.source_wording,
                quotation=citation.quotation,
                model_interpretation=citation.interpretation,
                supporting_evidence=tuple(
                    evidence_by_id[evidence_id]
                    for evidence_id in citation.supporting_evidence_ids
                ),
            )
        )

    review_recommended = (
        draft.needs_review
        or draft.review_recommended is True
        or bool(draft.uncertainty and draft.uncertainty.strip())
    )
    if review_recommended:
        reasons.append(
            draft.review_reason
            or (
                "The reasoning provider reported uncertainty."
                if draft.uncertainty and draft.uncertainty.strip()
                else "The reasoning provider identified insufficient information."
            )
        )
    if not draft.citations:
        reasons.append("The reasoning provider cited no policy clauses.")
    if reasons:
        citation_failure = any(
            "citation" in reason.casefold()
            or "quotation" in reason.casefold()
            or "evidence reference" in reason.casefold()
            for reason in reasons
        )
        return PolicyReasoningResult(
            status=PolicyReasoningStatus.NEEDS_REVIEW,
            reasoning=draft.reasoning or None,
            citations=tuple(validated),
            review_reasons=tuple(dict.fromkeys(reasons)),
            provider_name=provider_name,
            model_name=model_name,
            uncertainty=draft.uncertainty,
            review_recommended=True,
            failure_code=(
                "citation_validation"
                if citation_failure
                else "invalid_output"
                if not review_recommended
                else None
            ),
            diagnostic_code=(
                "citation_validation_failed"
                if citation_failure
                else "invalid_structured_response"
                if not review_recommended
                else None
            ),
        )
    return PolicyReasoningResult(
        status=PolicyReasoningStatus.ANSWERED,
        reasoning=draft.reasoning,
        citations=tuple(validated),
        review_reasons=(),
        provider_name=provider_name,
        model_name=model_name,
        uncertainty=draft.uncertainty,
        review_recommended=False,
    )


def _needs_review(
    reason: str,
    provider_name: str | None = None,
    model_name: str | None = None,
    *,
    failure_code: str | None = None,
    diagnostic_code: str | None = None,
    http_status: int | None = None,
) -> PolicyReasoningResult:
    return PolicyReasoningResult(
        status=PolicyReasoningStatus.NEEDS_REVIEW,
        reasoning=None,
        citations=(),
        review_reasons=(reason,),
        provider_name=provider_name,
        model_name=model_name,
        review_recommended=True,
        failure_code=failure_code,
        diagnostic_code=(
            diagnostic_code
            if diagnostic_code in _PROVIDER_DIAGNOSTIC_CODES
            else None
        ),
        http_status=(
            http_status
            if http_status is not None and 100 <= http_status <= 599
            else None
        ),
    )


def _log_provider_failure(
    provider_name: str | None,
    model_name: str | None,
    failure_code: str,
    diagnostic_code: str | None,
    http_status: int | None,
) -> None:
    logger.warning(
        "Policy reasoning provider failed; provider=%s model=%s "
        "failure_code=%s diagnostic_code=%s http_status=%s",
        provider_name,
        model_name,
        failure_code,
        diagnostic_code,
        http_status,
    )


def _provider_failure_message(failure_code: str) -> str:
    return {
        "timeout": "Policy reasoning provider timed out.",
        "transport_error": "Policy reasoning provider is unavailable.",
        "provider_http_error": "Policy reasoning provider returned an error.",
        "response_too_large": "Policy reasoning provider response was too large.",
        "invalid_output": (
            "Policy reasoning provider returned invalid structured output."
        ),
    }.get(failure_code, "Policy reasoning provider failed.")


def _optional_string(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Optional catalog headings must be strings or null")
    return value


_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_STOP_WORDS = {
    "a",
    "about",
    "an",
    "and",
    "any",
    "are",
    "as",
    "at",
    "be",
    "by",
    "can",
    "claim",
    "does",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "our",
    "policy",
    "should",
    "starr",
    "the",
    "this",
    "to",
    "we",
    "what",
    "when",
    "which",
    "with",
    "would",
    "you",
}


def _keyword_terms(value: str) -> set[str]:
    terms: set[str] = set()
    for token in _TOKEN_PATTERN.findall(value.casefold()):
        if token.isdigit() or token in _STOP_WORDS:
            continue
        if token.endswith("ization"):
            token = f"{token[:-7]}isation"
        if token.endswith("s") and len(token) > 4:
            token = token[:-1]
        terms.add(token)
    return terms


def _normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())
