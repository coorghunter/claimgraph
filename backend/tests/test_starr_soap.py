from collections.abc import Iterator
from datetime import date
from decimal import Decimal
import socket
from uuid import uuid4
import xml.etree.ElementTree as ET

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.starr_soap import (
    CORE_NAMESPACE,
    SOAP_NAMESPACE,
    CoreDecision,
    MemberPolicyLookupRequest,
    SoapHttpResponse,
    StarrConnectionError,
    StarrClaimStatus,
    StarrDecisionSubmission,
    StarrInvalidRequestError,
    StarrPolicyNotFoundError,
    StarrSessionExpiredError,
    StarrSoapAdapter,
    StarrSoapConfigurationError,
    StarrSoapFaultError,
    StarrSoapHttpError,
    StarrSoapResponseError,
    StarrSystemBusyError,
    UrllibStarrSoapTransport,
)


_ACTIONS = {
    "Login": "urn:configured:Login",
    "GetPolicy": "urn:configured:GetPolicy",
    "SubmitClaimDecision": "urn:configured:SubmitClaimDecision",
    "GetClaimStatus": "urn:configured:GetClaimStatus",
}
_WRAPPERS = {
    "Login": "LoginResponse",
    "GetPolicy": "GetPolicyResponse",
    "SubmitClaimDecision": "SubmitClaimDecisionResponse",
    "GetClaimStatus": "GetClaimStatusResponse",
}


@pytest.fixture
def clear_starr_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    for name in (
        "CLAIMGRAPH_STARR_SOAP_BASE_URL",
        "CLAIMGRAPH_STARR_SOAP_ENDPOINT_PATH",
        "CLAIMGRAPH_STARR_SOAP_ENDPOINT",
        "CLAIMGRAPH_STARR_SOAP_TIMEOUT_SECONDS",
        "CLAIMGRAPH_STARR_SOAP_USERNAME",
        "CLAIMGRAPH_STARR_SOAP_PASSWORD",
        "CLAIMGRAPH_STARR_SOAP_ACTIONS",
        "CLAIMGRAPH_STARR_SOAP_RESPONSE_WRAPPERS",
    ):
        monkeypatch.delenv(name, raising=False)
    yield


class MockSoapTransport:
    def __init__(
        self,
        responses: list[SoapHttpResponse | Exception],
    ) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, bytes, float]] = []

    def post(
        self,
        endpoint: str,
        soap_action: str,
        body: bytes,
        timeout_seconds: float,
    ) -> SoapHttpResponse:
        self.calls.append((endpoint, soap_action, body, timeout_seconds))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _configured_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "starr_soap_base_url": "https://soap.example.invalid/sandbox",
        "starr_soap_endpoint_path": "/core",
        "starr_soap_timeout_seconds": 1.25,
        "starr_soap_username": SecretStr("test-user"),
        "starr_soap_password": SecretStr("test-password"),
        "starr_soap_actions": _ACTIONS,
        "starr_soap_response_wrappers": _WRAPPERS,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _response(
    operation: str,
    fields: dict[str, str],
    status_code: int = 200,
) -> SoapHttpResponse:
    root = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
    body = ET.SubElement(root, f"{{{SOAP_NAMESPACE}}}Body")
    wrapper = ET.SubElement(
        body,
        f"{{{CORE_NAMESPACE}}}{_WRAPPERS[operation]}",
    )
    for name, value in fields.items():
        element = ET.SubElement(wrapper, f"{{{CORE_NAMESPACE}}}{name}")
        element.text = value
    return SoapHttpResponse(
        status_code,
        ET.tostring(root, encoding="utf-8", xml_declaration=True),
    )


def _fault(code: str, status_code: int = 500) -> SoapHttpResponse:
    root = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
    body = ET.SubElement(root, f"{{{SOAP_NAMESPACE}}}Body")
    fault = ET.SubElement(body, f"{{{SOAP_NAMESPACE}}}Fault")
    ET.SubElement(fault, "faultcode").text = "soap:Server"
    ET.SubElement(fault, "faultstring").text = "Core operation failed"
    detail = ET.SubElement(fault, "detail")
    ET.SubElement(detail, "Code").text = code
    return SoapHttpResponse(
        status_code,
        ET.tostring(root, encoding="utf-8", xml_declaration=True),
    )


def _operation(call: tuple[str, str, bytes, float]) -> ET.Element:
    root = ET.fromstring(call[2])
    return root.find(
        f"./{{{SOAP_NAMESPACE}}}Body/{{{CORE_NAMESPACE}}}*"
    )


def _field(operation: ET.Element, name: str) -> str | None:
    element = operation.find(f"{{{CORE_NAMESPACE}}}{name}")
    return element.text if element is not None else None


def _client(
    responses: list[SoapHttpResponse | Exception],
    *,
    settings: Settings | None = None,
    clock=lambda: 0.0,
    sleeper=lambda _: None,
    random_value=lambda: 0.0,
) -> tuple[StarrSoapAdapter, MockSoapTransport]:
    transport = MockSoapTransport(responses)
    return (
        StarrSoapAdapter(
            transport,
            settings or _configured_settings(),
            clock=clock,
            sleeper=sleeper,
            random_value=random_value,
        ),
        transport,
    )


def test_login_and_get_policy_build_soap11_xml_and_map_typed_response() -> None:
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            _response(
                "GetPolicy",
                {
                    "PolicyNumber": "POL-1",
                    "Plan": "Family Floater",
                    "MemberName": "Test Member",
                    "Age": "42",
                    "Gender": "F",
                    "DateOfBirth": "1984-02-03",
                    "SumInsured": "500000.00",
                    "FirstPolicyStartDate": "2020-01-01",
                },
            ),
        ]
    )

    policy = client.lookup(MemberPolicyLookupRequest("POL-1"))

    assert policy.policy_number == "POL-1"
    assert policy.plan == "Family Floater"
    assert policy.member_name == "Test Member"
    assert policy.age == 42
    assert policy.gender == "F"
    assert policy.date_of_birth == date(1984, 2, 3)
    assert policy.sum_insured == Decimal("500000.00")
    assert policy.first_policy_start_date == date(2020, 1, 1)
    assert transport.calls[0][0] == "https://soap.example.invalid/sandbox/core"
    assert [call[1] for call in transport.calls] == [
        _ACTIONS["Login"],
        _ACTIONS["GetPolicy"],
    ]
    assert all(call[3] == 1.25 for call in transport.calls)
    login_operation = _operation(transport.calls[0])
    assert login_operation.tag == f"{{{CORE_NAMESPACE}}}Login"
    assert _field(login_operation, "Username") == "test-user"
    assert _field(login_operation, "Password") == "test-password"
    policy_operation = _operation(transport.calls[1])
    assert _field(policy_operation, "SessionToken") == "session-1"
    assert _field(policy_operation, "PolicyNumber") == "POL-1"


def test_get_policy_accepts_nested_policy_element() -> None:
    client, _ = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            SoapHttpResponse(
                200,
                (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
                    'xmlns:core="http://starrhealth.example/core/v1">'
                    '<soap:Body><core:GetPolicyResponse><core:Policy>'
                    '<core:PolicyNumber>POL-1</core:PolicyNumber>'
                    '<core:Plan>Family Floater</core:Plan>'
                    '<core:Age>42</core:Age>'
                    '</core:Policy></core:GetPolicyResponse></soap:Body>'
                    '</soap:Envelope>'
                ).encode("utf-8"),
            ),
        ]
    )

    policy = client.lookup(MemberPolicyLookupRequest("POL-1"))

    assert policy.policy_number == "POL-1"
    assert policy.plan == "Family Floater"
    assert policy.age == 42


@pytest.mark.parametrize(
    ("responses", "operation", "status_code", "call_count"),
    [
        ([SoapHttpResponse(401, b"secret response body")], "Login", 401, 1),
        (
            [
                _response("Login", {"SessionToken": "session-1"}),
                SoapHttpResponse(503, b"secret response body"),
            ],
            "GetPolicy",
            503,
            2,
        ),
    ],
)
def test_http_failures_preserve_safe_operation_and_status(
    responses: list[SoapHttpResponse | Exception],
    operation: str,
    status_code: int,
    call_count: int,
) -> None:
    client, transport = _client(responses)

    with pytest.raises(StarrSoapHttpError) as raised:
        client.lookup(MemberPolicyLookupRequest("POL-1"))

    assert raised.value.operation == operation
    assert raised.value.http_status == status_code
    assert raised.value.diagnostic_code == "http_error"
    assert len(transport.calls) == call_count
    assert "secret response body" not in str(raised.value)


def test_submit_decision_and_get_status_use_contract_fields() -> None:
    request_id = uuid4()
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            _response(
                "SubmitClaimDecision",
                {"ReferenceNumber": "REF-1", "Status": "ACCEPTED"},
            ),
            _response(
                "GetClaimStatus",
                {
                    "Status": "ACCEPTED",
                    "ReferenceNumber": "REF-1",
                    "PayableAmount": "420.50",
                },
            ),
        ]
    )

    result = client.submit_claim_decision(
        StarrDecisionSubmission(
            claim_id="CLM-1",
            decision=CoreDecision.PARTIAL,
            payable_amount=Decimal("420.50"),
            remarks="Reviewed",
            request_id=request_id,
        )
    )
    claim_status = client.get_claim_status("CLM-1")

    assert result.reference_number == "REF-1"
    assert result.status == "ACCEPTED"
    assert claim_status == StarrClaimStatus(
        status="ACCEPTED",
        reference_number="REF-1",
        payable_amount=Decimal("420.50"),
    )
    submit_operation = _operation(transport.calls[1])
    assert submit_operation.tag == (
        f"{{{CORE_NAMESPACE}}}SubmitClaimDecision"
    )
    assert [
        child.tag.rsplit("}", 1)[-1]
        for child in list(submit_operation)
    ] == [
        "SessionToken",
        "ClaimId",
        "Decision",
        "PayableAmount",
        "Remarks",
        "RequestId",
    ]
    assert _field(submit_operation, "Decision") == "PARTIAL"
    assert _field(submit_operation, "PayableAmount") == "420.50"
    assert _field(submit_operation, "RequestId") == str(request_id)
    assert _field(_operation(transport.calls[2]), "ClaimId") == "CLM-1"


def test_get_claim_status_maps_status_reference_number_and_payable_amount() -> None:
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            _response(
                "GetClaimStatus",
                {
                    "Status": "ACCEPTED",
                    "ReferenceNumber": "REF-1",
                    "PayableAmount": "420.50",
                },
            ),
        ]
    )

    result = client.get_claim_status("CLM-1")

    assert result == StarrClaimStatus(
        status="ACCEPTED",
        reference_number="REF-1",
        payable_amount=Decimal("420.50"),
    )
    assert [call[1] for call in transport.calls] == [
        _ACTIONS["Login"],
        _ACTIONS["GetClaimStatus"],
    ]
    operation = _operation(transport.calls[1])
    assert _field(operation, "SessionToken") == "session-1"
    assert _field(operation, "ClaimId") == "CLM-1"


def test_get_claim_status_maps_unknown_claim_fault_safely() -> None:
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            _fault("POLICY_NOT_FOUND"),
        ]
    )

    with pytest.raises(StarrPolicyNotFoundError) as raised:
        client.get_claim_status("CLM-1")

    assert raised.value.fault_code == "POLICY_NOT_FOUND"
    assert raised.value.operation == "GetClaimStatus"
    assert raised.value.http_status == 500
    assert "Core operation failed" not in str(raised.value)
    assert [call[1] for call in transport.calls] == [
        _ACTIONS["Login"],
        _ACTIONS["GetClaimStatus"],
    ]


@pytest.mark.parametrize(
    "response",
    [
        _response("GetClaimStatus", {"ReferenceNumber": "REF-1"}),
        _response(
            "GetClaimStatus",
            {"Status": "ACCEPTED", "PayableAmount": "not-an-amount"},
        ),
        SoapHttpResponse(200, b"<Envelope><Body>"),
    ],
)
def test_get_claim_status_rejects_malformed_responses(
    response: SoapHttpResponse,
) -> None:
    client, _ = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            response,
        ]
    )

    with pytest.raises(StarrSoapResponseError) as raised:
        client.get_claim_status("CLM-1")
    assert raised.value.operation == "GetClaimStatus"
    assert raised.value.diagnostic_code == "invalid_response"
    assert raised.value.http_status == 200


def test_urllib_transport_sends_soapaction_and_soap11_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            assert size > 0
            return b"<response/>"

    def fake_urlopen(request, timeout: float):
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr("app.starr_soap.urlopen", fake_urlopen)
    response = UrllibStarrSoapTransport().post(
        "https://soap.example.invalid/core",
        "urn:configured:SubmitClaimDecision",
        b"<soap/>",
        2.5,
    )

    request, timeout = requests[0]
    assert response.status_code == 200
    assert request.get_header("Soapaction") == (
        "urn:configured:SubmitClaimDecision"
    )
    assert request.get_header("Content-type") == "text/xml; charset=utf-8"
    assert request.data == b"<soap/>"
    assert timeout == 2.5


def test_urllib_transport_can_omit_soapaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            assert size > 0
            return b"<response/>"

    def fake_urlopen(request, timeout: float):
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr("app.starr_soap.urlopen", fake_urlopen)
    UrllibStarrSoapTransport().post(
        "https://soap.example.invalid/core",
        "",
        b"<soap/>",
        2.5,
    )

    request, _ = requests[0]
    assert request.get_header("Soapaction") is None
    assert request.get_header("Content-type") == "text/xml; charset=utf-8"


@pytest.mark.parametrize(
    ("fault_code", "expected_error"),
    [
        ("POLICY_NOT_FOUND", StarrPolicyNotFoundError),
        ("INVALID_REQUEST", StarrInvalidRequestError),
        ("SESSION_EXPIRED", StarrSessionExpiredError),
        ("SYSTEM_BUSY", StarrSystemBusyError),
    ],
)
def test_fault_codes_are_classified_without_returning_fault_text(
    fault_code: str,
    expected_error: type[StarrSoapFaultError],
) -> None:
    settings = (
        _configured_settings(starr_soap_retry_attempts=1)
        if fault_code == "SYSTEM_BUSY"
        else _configured_settings()
    )
    fault_responses = (
        [
            _response("Login", {"SessionToken": "session-1"}),
            _fault(fault_code),
            _response("Login", {"SessionToken": "session-2"}),
            _fault(fault_code),
        ]
        if fault_code == "SESSION_EXPIRED"
        else [
            _response("Login", {"SessionToken": "session-1"}),
            _fault(fault_code),
        ]
    )
    client, transport = _client(
        fault_responses,
        settings=settings,
    )

    with pytest.raises(expected_error) as raised:
        client.get_claim_status("CLM-1")

    assert raised.value.fault_code == fault_code
    assert "Core operation failed" not in str(raised.value)
    if fault_code in {"POLICY_NOT_FOUND", "INVALID_REQUEST"}:
        assert [call[1] for call in transport.calls] == [
            _ACTIONS["Login"],
            _ACTIONS["GetClaimStatus"],
        ]


def test_session_expired_logs_in_and_retries_operation_once() -> None:
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "expired"}),
            _fault("SESSION_EXPIRED"),
            _response("Login", {"SessionToken": "renewed"}),
            _response(
                "GetClaimStatus",
                {"Status": "PENDING", "ReferenceNumber": ""},
            ),
        ]
    )

    status = client.get_claim_status("CLM-1")

    assert status.status == "PENDING"
    assert [call[1] for call in transport.calls] == [
        _ACTIONS["Login"],
        _ACTIONS["GetClaimStatus"],
        _ACTIONS["Login"],
        _ACTIONS["GetClaimStatus"],
    ]
    assert _field(_operation(transport.calls[1]), "SessionToken") == "expired"
    assert _field(_operation(transport.calls[3]), "SessionToken") == "renewed"


def test_session_renews_after_25_calls_and_five_minutes() -> None:
    responses = [_response("Login", {"SessionToken": "s1"})]
    responses.extend(
        _response("GetClaimStatus", {"Status": "PENDING"})
        for _ in range(25)
    )
    responses.extend(
        [
            _response("Login", {"SessionToken": "s2"}),
            _response("GetClaimStatus", {"Status": "PENDING"}),
        ]
    )
    client, transport = _client(responses)
    for _ in range(26):
        client.get_claim_status("CLM-1")
    assert sum(call[1] == _ACTIONS["Login"] for call in transport.calls) == 2
    assert _field(_operation(transport.calls[27]), "SessionToken") == "s2"

    now = [0.0]
    timed_client, timed_transport = _client(
        [
            _response("Login", {"SessionToken": "t1"}),
            _response("GetClaimStatus", {"Status": "PENDING"}),
            _response("Login", {"SessionToken": "t2"}),
            _response("GetClaimStatus", {"Status": "PENDING"}),
        ],
        clock=lambda: now[0],
    )
    timed_client.get_claim_status("CLM-1")
    now[0] = 300.0
    timed_client.get_claim_status("CLM-1")
    assert sum(
        call[1] == _ACTIONS["Login"] for call in timed_transport.calls
    ) == 2


def test_system_busy_retries_with_bounded_exponential_backoff() -> None:
    delays: list[float] = []
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "s1"}),
            _fault("SYSTEM_BUSY"),
            _fault("SYSTEM_BUSY"),
            _response("GetClaimStatus", {"Status": "PENDING"}),
        ],
        sleeper=delays.append,
    )

    assert client.get_claim_status("CLM-1").status == "PENDING"
    assert delays == [0.05, 0.1]
    assert len(transport.calls) == 4


def test_system_busy_retry_exhaustion_and_timeout_are_safe() -> None:
    settings = _configured_settings(starr_soap_retry_attempts=2)
    busy_client, _ = _client(
        [
            _response("Login", {"SessionToken": "s1"}),
            _fault("SYSTEM_BUSY"),
            _fault("SYSTEM_BUSY"),
        ],
        settings=settings,
    )
    with pytest.raises(StarrSystemBusyError):
        busy_client.get_claim_status("CLM-1")

    timeout_client, _ = _client(
        [
            _response("Login", {"SessionToken": "secret-session"}),
            socket.timeout("sensitive transport details"),
        ]
    )
    with pytest.raises(StarrConnectionError) as raised:
        timeout_client.get_claim_status("CLM-1")
    assert "sensitive transport details" not in str(raised.value)
    assert "secret-session" not in str(raised.value)
    assert raised.value.operation == "GetClaimStatus"
    assert raised.value.transport_diagnostic_code == "timeout"


def test_response_wrapper_mapping_is_configurable() -> None:
    wrappers = {**_WRAPPERS, "GetClaimStatus": "StatusEnvelope"}
    settings = _configured_settings(starr_soap_response_wrappers=wrappers)
    response = _response(
        "GetClaimStatus",
        {"Status": "PENDING"},
    )
    root = ET.fromstring(response.body)
    body = root.find(f"{{{SOAP_NAMESPACE}}}Body")
    wrapper = body[0]
    wrapper.tag = f"{{{CORE_NAMESPACE}}}StatusEnvelope"
    transport = MockSoapTransport(
        [
            _response("Login", {"SessionToken": "s1"}),
            SoapHttpResponse(
                200,
                ET.tostring(root, encoding="utf-8", xml_declaration=True),
            ),
        ]
    )
    client = StarrSoapAdapter(transport, settings)

    assert client.get_claim_status("CLM-1").status == "PENDING"


def test_soap_configuration_requires_explicit_actions_and_credentials(
    clear_starr_settings: None,
) -> None:
    with pytest.raises(ValidationError):
        _configured_settings(starr_soap_actions={})

    settings = Settings(_env_file=None)
    with pytest.raises(StarrSoapConfigurationError):
        StarrSoapAdapter(MockSoapTransport([]), settings)

    with pytest.raises(ValidationError):
        _configured_settings(
            starr_soap_password=None,
        )


def test_empty_soap_actions_explicitly_disable_unverified_headers(
    clear_starr_settings: None,
) -> None:
    settings = _configured_settings(
        starr_soap_actions={
            "Login": "",
            "GetPolicy": "",
            "SubmitClaimDecision": "",
            "GetClaimStatus": "",
        },
    )

    client, transport = _client(
        [
            _response("Login", {"SessionToken": "session-1"}),
            _response("GetClaimStatus", {"Status": "PENDING"}),
        ],
        settings=settings,
    )

    assert client.get_claim_status("CLM-1").status == "PENDING"
    assert all(call[1] == "" for call in transport.calls)


def test_legacy_endpoint_setting_is_used_as_an_exact_endpoint_url() -> None:
    settings = _configured_settings(
        starr_soap_base_url=None,
        starr_soap_endpoint="https://soap.example.invalid/service",
    )
    client, transport = _client(
        [
            _response("Login", {"SessionToken": "legacy"}),
            _response("GetClaimStatus", {"Status": "PENDING"}),
        ],
        settings=settings,
    )

    client.get_claim_status("CLM-1")

    assert all(
        call[0] == "https://soap.example.invalid/service"
        for call in transport.calls
    )
