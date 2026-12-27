from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
import random
import socket
import ssl
import time
from threading import RLock
from typing import Protocol, TypeVar
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID
import xml.etree.ElementTree as ET

from app.core.config import Settings


SOAP_NAMESPACE = "http://schemas.xmlsoap.org/soap/envelope/"
CORE_NAMESPACE = "http://starrhealth.example/core/v1"
MAX_SOAP_RESPONSE_BYTES = 2 * 1024 * 1024
_SOAP = f"{{{SOAP_NAMESPACE}}}"
_CORE = f"{{{CORE_NAMESPACE}}}"
_KNOWN_FAULT_CODES = {
    "SESSION_EXPIRED",
    "POLICY_NOT_FOUND",
    "INVALID_REQUEST",
    "SYSTEM_BUSY",
}
ResponseT_co = TypeVar("ResponseT_co", covariant=True)


@dataclass(frozen=True)
class MemberPolicyLookupRequest:
    policy_number: str

    def __post_init__(self) -> None:
        if not self.policy_number.strip():
            raise ValueError("policy_number must not be empty")


class MemberPolicyLookup(Protocol[ResponseT_co]):
    def lookup(self, request: MemberPolicyLookupRequest) -> ResponseT_co: ...


class CoreDecision(str, Enum):
    APPROVE = "APPROVE"
    PARTIAL = "PARTIAL"
    REJECT = "REJECT"
    QUERY = "QUERY"


@dataclass(frozen=True)
class StarrPolicyResponse:
    policy_number: str
    plan: str | None
    member_name: str | None
    age: int | None
    gender: str | None
    date_of_birth: date | None
    sum_insured: Decimal | None
    first_policy_start_date: date | None


@dataclass(frozen=True)
class StarrDecisionSubmission:
    claim_id: str
    decision: CoreDecision
    payable_amount: Decimal | None
    remarks: str
    request_id: UUID

    def __post_init__(self) -> None:
        if not self.claim_id.strip():
            raise ValueError("claim_id must not be empty")
        if self.payable_amount is not None and (
            not self.payable_amount.is_finite()
            or self.payable_amount < 0
        ):
            raise ValueError(
                "payable_amount must be finite and nonnegative"
            )


@dataclass(frozen=True)
class StarrDecisionSubmissionResult:
    reference_number: str | None
    status: str


@dataclass(frozen=True)
class StarrClaimStatus:
    status: str
    reference_number: str | None
    payable_amount: Decimal | None


@dataclass(frozen=True)
class SoapHttpResponse:
    status_code: int
    body: bytes


class _SoapOperationFields(dict[str, ET.Element]):
    def __init__(
        self,
        fields: dict[str, ET.Element],
        http_status: int,
    ) -> None:
        super().__init__(fields)
        self.http_status = http_status


class StarrSoapTransport(Protocol):
    def post(
        self,
        endpoint: str,
        soap_action: str,
        body: bytes,
        timeout_seconds: float,
    ) -> SoapHttpResponse: ...


class UrllibStarrSoapTransport:
    def post(
        self,
        endpoint: str,
        soap_action: str,
        body: bytes,
        timeout_seconds: float,
    ) -> SoapHttpResponse:
        headers = {"Content-Type": "text/xml; charset=utf-8"}
        if soap_action:
            headers["SOAPAction"] = soap_action
        request = Request(
            endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                body = response.read(MAX_SOAP_RESPONSE_BYTES + 1)
                return SoapHttpResponse(response.status, body)
        except HTTPError as exc:
            body = exc.read(MAX_SOAP_RESPONSE_BYTES + 1)
            return SoapHttpResponse(exc.code, body)
        except (TimeoutError, socket.timeout):
            raise StarrConnectionError(
                transport_diagnostic_code="timeout"
            ) from None
        except (URLError, OSError) as exc:
            raise StarrConnectionError(
                transport_diagnostic_code=_transport_diagnostic_code(exc)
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


class StarrLookupError(Exception):
    safe_message = "Starr member/policy lookup failed"
    diagnostic_code = "lookup_error"

    def __init__(
        self,
        _detail: object | None = None,
        *,
        operation: str | None = None,
        http_status: int | None = None,
        transport_diagnostic_code: str | None = None,
    ) -> None:
        self.operation = operation
        self.http_status = (
            http_status
            if http_status is not None and 100 <= http_status <= 599
            else None
        )
        self.transport_diagnostic_code = (
            transport_diagnostic_code
            if transport_diagnostic_code
            in {
                "connection_refused",
                "connection_reset",
                "dns_resolution_failed",
                "tls_error",
                "timeout",
                "transport_error",
            }
            else None
        )
        self.fault_code: str | None = None
        super().__init__(self.safe_message)


class StarrConnectionError(StarrLookupError):
    safe_message = "Starr SOAP connection failed"
    diagnostic_code = "connection_error"


class StarrSoapHttpError(StarrLookupError):
    safe_message = "Starr SOAP request returned an HTTP error"
    diagnostic_code = "http_error"

    def __init__(
        self,
        status_code: int,
        *,
        operation: str | None = None,
    ) -> None:
        super().__init__(operation=operation, http_status=status_code)


class StarrSoapFaultError(StarrLookupError):
    safe_message = "Starr SOAP request returned a fault"
    diagnostic_code = "soap_fault"

    def __init__(
        self,
        fault_code: str = "UNKNOWN",
        *,
        operation: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(operation=operation, http_status=http_status)
        self.fault_code = (
            fault_code if fault_code in _KNOWN_FAULT_CODES else "UNKNOWN"
        )


class StarrSessionExpiredError(StarrSoapFaultError):
    safe_message = "Starr SOAP session expired"
    diagnostic_code = "session_expired"


class StarrPolicyNotFoundError(StarrSoapFaultError):
    safe_message = "Starr policy was not found"
    diagnostic_code = "policy_not_found"


class StarrInvalidRequestError(StarrSoapFaultError):
    safe_message = "Starr SOAP request is invalid"
    diagnostic_code = "invalid_request"


class StarrSystemBusyError(StarrSoapFaultError):
    safe_message = "Starr SOAP service is busy"
    diagnostic_code = "system_busy"


class StarrSoapResponseError(StarrLookupError):
    safe_message = "Starr SOAP response could not be validated"
    diagnostic_code = "invalid_response"


class StarrSoapConfigurationError(ValueError):
    pass


class StarrSoapNotConfiguredError(StarrSoapConfigurationError):
    def __init__(self) -> None:
        super().__init__("Starr SOAP endpoint is not configured")


class StarrSoapAdapter(MemberPolicyLookup[StarrPolicyResponse]):
    """SOAP 1.1 client for the configured Starr Health Core v1 contract."""

    def __init__(
        self,
        transport: StarrSoapTransport,
        settings: Settings,
        *,
        clock=time.monotonic,
        sleeper=time.sleep,
        random_value=random.random,
    ) -> None:
        base_url = settings.effective_starr_soap_base_url
        if base_url is None:
            raise StarrSoapNotConfiguredError()
        if settings.starr_soap_username is None or settings.starr_soap_password is None:
            raise StarrSoapConfigurationError(
                "Both Starr SOAP username and password must be configured"
            )
        required_operations = {
            "Login",
            "GetPolicy",
            "SubmitClaimDecision",
            "GetClaimStatus",
        }
        if not required_operations <= settings.starr_soap_actions.keys():
            raise StarrSoapConfigurationError(
                "All Starr SOAPAction mappings must be configured"
            )
        if not required_operations <= settings.starr_soap_response_wrappers.keys():
            raise StarrSoapConfigurationError(
                "All Starr SOAP response wrapper mappings must be configured"
            )
        self._transport = transport
        self._endpoint = (
            str(settings.starr_soap_endpoint)
            if (
                settings.starr_soap_base_url is None
                and settings.starr_soap_endpoint is not None
            )
            else _endpoint_url(
                str(base_url),
                settings.starr_soap_endpoint_path,
            )
        )
        self._timeout_seconds = settings.starr_soap_timeout_seconds
        self._username = settings.starr_soap_username.get_secret_value()
        self._password = settings.starr_soap_password.get_secret_value()
        self._actions = dict(settings.starr_soap_actions)
        self._wrappers = dict(settings.starr_soap_response_wrappers)
        self._retry_attempts = settings.starr_soap_retry_attempts
        self._retry_base = settings.starr_soap_retry_base_delay_seconds
        self._retry_max = settings.starr_soap_retry_max_delay_seconds
        self._session_max_age = settings.starr_soap_session_max_age_seconds
        self._session_max_calls = settings.starr_soap_session_max_calls
        self._clock = clock
        self._sleeper = sleeper
        self._random_value = random_value
        self._session_token: str | None = None
        self._session_created_at: float | None = None
        self._session_calls = 0
        self._lock = RLock()

    def lookup(self, request: MemberPolicyLookupRequest) -> StarrPolicyResponse:
        response = self._invoke(
            "GetPolicy",
            (("SessionToken", None), ("PolicyNumber", request.policy_number)),
        )
        try:
            return StarrPolicyResponse(
                policy_number=_required_text(response, "PolicyNumber"),
                plan=_optional_text(response, "Plan"),
                member_name=_optional_text(response, "MemberName"),
                age=_optional_integer(response, "Age"),
                gender=_optional_text(response, "Gender"),
                date_of_birth=_optional_date(response, "DateOfBirth"),
                sum_insured=_optional_decimal(response, "SumInsured"),
                first_policy_start_date=_optional_date(
                    response,
                    "FirstPolicyStartDate",
                ),
            )
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = "GetPolicy"
            if exc.http_status is None:
                exc.http_status = response.http_status
            raise

    def submit_claim_decision(
        self,
        submission: StarrDecisionSubmission,
    ) -> StarrDecisionSubmissionResult:
        response = self._invoke(
            "SubmitClaimDecision",
            (
                ("SessionToken", None),
                ("ClaimId", submission.claim_id),
                ("Decision", submission.decision.value),
                ("PayableAmount", _decimal_text(submission.payable_amount)),
                ("Remarks", submission.remarks),
                ("RequestId", str(submission.request_id)),
            ),
        )
        try:
            return StarrDecisionSubmissionResult(
                reference_number=_optional_text(response, "ReferenceNumber"),
                status=_required_text(response, "Status"),
            )
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = "SubmitClaimDecision"
            if exc.http_status is None:
                exc.http_status = response.http_status
            raise

    def get_claim_status(self, claim_id: str) -> StarrClaimStatus:
        if not claim_id.strip():
            raise ValueError("claim_id must not be empty")
        response = self._invoke(
            "GetClaimStatus",
            (
                ("SessionToken", None),
                ("ClaimId", claim_id),
            ),
        )
        try:
            return StarrClaimStatus(
                status=_required_text(response, "Status"),
                reference_number=_optional_text(response, "ReferenceNumber"),
                payable_amount=_optional_decimal(response, "PayableAmount"),
            )
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = "GetClaimStatus"
            if exc.http_status is None:
                exc.http_status = response.http_status
            raise

    def _ensure_session(self) -> None:
        now = self._clock()
        expired = (
            self._session_token is None
            or self._session_created_at is None
            or now - self._session_created_at >= self._session_max_age
            or self._session_calls >= self._session_max_calls
        )
        if expired:
            self._login_locked()

    def _login_locked(self) -> None:
        response = self._invoke_without_session(
            "Login",
            (
                ("Username", self._username),
                ("Password", self._password),
            ),
        )
        try:
            token = _required_text(response, "SessionToken")
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = "Login"
            if exc.http_status is None:
                exc.http_status = response.http_status
            raise
        self._session_token = token
        self._session_created_at = self._clock()
        self._session_calls = 0

    def _invoke(
        self,
        operation: str,
        fields: tuple[tuple[str, str | None], ...],
    ) -> dict[str, ET.Element]:
        for session_attempt in range(2):
            with self._lock:
                self._ensure_session()
                try:
                    return self._invoke_with_busy_retry(operation, fields)
                except StarrSessionExpiredError:
                    self._session_token = None
                    self._session_created_at = None
                    self._session_calls = 0
                    if session_attempt == 1:
                        raise
        raise StarrSessionExpiredError()

    def _invoke_without_session(
        self,
        operation: str,
        fields: tuple[tuple[str, str | None], ...],
    ) -> dict[str, ET.Element]:
        return self._invoke_with_busy_retry(operation, fields)

    def _invoke_with_busy_retry(
        self,
        operation: str,
        fields: tuple[tuple[str, str | None], ...],
    ) -> dict[str, ET.Element]:
        for attempt in range(self._retry_attempts):
            if operation != "Login":
                self._ensure_session()
                self._session_calls += 1
            try:
                request_fields = fields
                if operation != "Login":
                    if self._session_token is None:
                        raise StarrSoapResponseError()
                    request_fields = tuple(
                        (
                            name,
                            self._session_token
                            if name == "SessionToken"
                            else value,
                        )
                        for name, value in fields
                    )
                return self._post(operation, request_fields)
            except StarrSystemBusyError:
                if attempt + 1 >= self._retry_attempts:
                    raise
                delay = min(
                    self._retry_max,
                    self._retry_base * (2**attempt),
                )
                self._sleeper(
                    min(
                        self._retry_max,
                        delay * (0.5 + self._random_value()),
                    )
                )
        raise StarrSystemBusyError()

    def _post(
        self,
        operation: str,
        fields: tuple[tuple[str, str | None], ...],
    ) -> _SoapOperationFields:
        body = _build_envelope(operation, fields)
        try:
            response = self._transport.post(
                self._endpoint,
                self._actions[operation],
                body,
                self._timeout_seconds,
            )
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = operation
            raise
        except OSError as exc:
            raise StarrConnectionError(
                operation=operation,
                transport_diagnostic_code=_transport_diagnostic_code(exc),
            ) from None
        try:
            if len(response.body) > MAX_SOAP_RESPONSE_BYTES:
                raise StarrSoapResponseError(
                    operation=operation,
                    http_status=response.status_code,
                )
            if response.status_code < 200 or response.status_code >= 300:
                parsed_fault = _parse_fault(response.body)
                if parsed_fault is not None:
                    parsed_fault.operation = operation
                    parsed_fault.http_status = response.status_code
                    raise parsed_fault
                raise StarrSoapHttpError(
                    response.status_code,
                    operation=operation,
                )
            root = _parse_xml(response.body)
            fault = _parse_fault_root(root)
            if fault is not None:
                fault.operation = operation
                fault.http_status = response.status_code
                raise fault
            body_element = root.find(f"{_SOAP}Body")
            if body_element is None or len(body_element) != 1:
                raise StarrSoapResponseError(
                    operation=operation,
                    http_status=response.status_code,
                )
            wrapper_name = self._wrappers[operation]
            wrapper = next(
                (
                    child
                    for child in list(body_element)
                    if _local_name(child.tag) == wrapper_name
                ),
                None,
            )
            if wrapper is None:
                raise StarrSoapResponseError(
                    operation=operation,
                    http_status=response.status_code,
                )
            field_parent = wrapper
            if operation == "GetPolicy":
                policy = next(
                    (
                        child
                        for child in list(wrapper)
                        if _local_name(child.tag) == "Policy"
                    ),
                    None,
                )
                if policy is not None:
                    field_parent = policy
            return _SoapOperationFields(
                {
                    _local_name(child.tag): child
                    for child in list(field_parent)
                },
                response.status_code,
            )
        except StarrLookupError as exc:
            if exc.operation is None:
                exc.operation = operation
            if exc.http_status is None:
                exc.http_status = response.status_code
            raise


def _build_envelope(
    operation: str,
    fields: tuple[tuple[str, str | None], ...],
) -> bytes:
    envelope = ET.Element(f"{_SOAP}Envelope")
    body = ET.SubElement(envelope, f"{_SOAP}Body")
    operation_element = ET.SubElement(body, f"{_CORE}{operation}")
    for name, value in fields:
        child = ET.SubElement(operation_element, f"{_CORE}{name}")
        child.text = value
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def _parse_xml(body: bytes) -> ET.Element:
    try:
        return ET.fromstring(body)
    except (ET.ParseError, ValueError):
        raise StarrSoapResponseError() from None


def _parse_fault(body: bytes) -> StarrSoapFaultError | None:
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return None
    return _parse_fault_root(root)


def _parse_fault_root(root: ET.Element) -> StarrSoapFaultError | None:
    fault = next(
        (element for element in root.iter() if _local_name(element.tag) == "Fault"),
        None,
    )
    if fault is None:
        return None
    code = next(
        (
            element.text.strip().split(":")[-1]
            for element in fault.iter()
            if element.text
            and element.text.strip().split(":")[-1] in _KNOWN_FAULT_CODES
        ),
        "UNKNOWN",
    )
    errors: dict[str, type[StarrSoapFaultError]] = {
        "SESSION_EXPIRED": StarrSessionExpiredError,
        "POLICY_NOT_FOUND": StarrPolicyNotFoundError,
        "INVALID_REQUEST": StarrInvalidRequestError,
        "SYSTEM_BUSY": StarrSystemBusyError,
    }
    return errors.get(code, StarrSoapFaultError)(code)


def _required_text(
    fields: dict[str, ET.Element],
    name: str,
) -> str:
    value = _optional_text(fields, name)
    if value is None:
        raise StarrSoapResponseError()
    return value


def _optional_text(
    fields: dict[str, ET.Element],
    name: str,
) -> str | None:
    element = fields.get(name)
    if element is None or element.text is None or not element.text.strip():
        return None
    return element.text.strip()


def _optional_integer(
    fields: dict[str, ET.Element],
    name: str,
) -> int | None:
    text = _optional_text(fields, name)
    if text is None:
        return None
    try:
        value = int(text)
    except ValueError:
        raise StarrSoapResponseError() from None
    if value < 0:
        raise StarrSoapResponseError()
    return value


def _optional_decimal(
    fields: dict[str, ET.Element],
    name: str,
) -> Decimal | None:
    text = _optional_text(fields, name)
    if text is None:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise StarrSoapResponseError() from None
    if not value.is_finite() or value < 0:
        raise StarrSoapResponseError()
    return value


def _optional_date(
    fields: dict[str, ET.Element],
    name: str,
) -> date | None:
    text = _optional_text(fields, name)
    if text is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise StarrSoapResponseError() from None


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if not value.is_finite() or value < 0:
        raise ValueError("Payable amount must be a finite nonnegative number")
    return format(value, "f")


def _endpoint_url(base_url: str, endpoint_path: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parsed = urlsplit(base_url)
    path = f"{parsed.path.rstrip('/')}/{endpoint_path.lstrip('/')}"
    return urlunsplit(
        (parsed.scheme, parsed.netloc, path, "", "")
    )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]
