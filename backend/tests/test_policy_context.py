from datetime import date
from decimal import Decimal

import pytest

from app.adjudication import AdjudicationContext, PolicyProduct
from app.policy_context import (
    PolicyContextResolver,
    PolicyContextStatus,
    PolicyFieldStatus,
    PolicyFieldValue,
    PolicyMemberLookupData,
    StarrPolicyMemberLookup,
)
from app.starr_soap import (
    MemberPolicyLookupRequest,
    StarrConnectionError,
    StarrPolicyNotFoundError,
    StarrPolicyResponse,
    StarrSoapHttpError,
)


class FakeMemberPolicyLookup:
    def __init__(
        self,
        data: PolicyMemberLookupData | None = None,
        error: Exception | None = None,
    ) -> None:
        self.data = data
        self.error = error
        self.request: MemberPolicyLookupRequest | None = None

    def lookup(
        self,
        request: MemberPolicyLookupRequest,
    ) -> PolicyMemberLookupData:
        self.request = request
        if self.error is not None:
            raise self.error
        if self.data is None:
            raise AssertionError("Fake lookup has no configured result")
        return self.data


def _complete_lookup_data() -> PolicyMemberLookupData:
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


def test_complete_lookup_maps_only_verified_policy_values() -> None:
    lookup = FakeMemberPolicyLookup(_complete_lookup_data())
    resolver = PolicyContextResolver(lookup)

    result = resolver.resolve("POL-TEST-1")

    assert lookup.request == MemberPolicyLookupRequest("POL-TEST-1")
    assert result.status is PolicyContextStatus.COMPLETE
    assert result.confirmed_missing_fields == ()
    assert result.unavailable_fields == ()
    assert isinstance(result.context, AdjudicationContext)
    assert result.context.policy_product is PolicyProduct.FAMILY_FLOATER
    assert result.context.admission_age == 42
    assert result.context.sum_insured == Decimal("500000")
    assert result.context.first_policy_start_date == date(2020, 1, 1)
    assert result.context.remaining_annual_limit == Decimal("125000")
    assert result.context.continuous_coverage_confirmed is True
    assert not result.requires_officer_review


def test_partial_lookup_preserves_missing_and_unavailable_distinction() -> None:
    data = PolicyMemberLookupData(
        policy_product=PolicyFieldValue.verified(PolicyProduct.SMART_HEALTH),
        admission_age=PolicyFieldValue.unavailable(),
        sum_insured=PolicyFieldValue.confirmed_missing(),
        first_policy_start_date=PolicyFieldValue.confirmed_missing(),
    )
    result = PolicyContextResolver(FakeMemberPolicyLookup(data)).resolve(
        "POL-TEST-2"
    )

    assert result.status is PolicyContextStatus.PARTIAL
    assert result.confirmed_missing_fields == (
        "sum_insured",
        "first_policy_start_date",
    )
    assert result.unavailable_fields == (
        "admission_age",
        "remaining_annual_limit",
        "continuous_coverage_confirmed",
    )
    assert result.context is not None
    assert result.context.policy_product is PolicyProduct.SMART_HEALTH
    assert result.context.admission_age is None
    assert result.context.sum_insured is None
    assert result.context.first_policy_start_date is None
    assert result.context.remaining_annual_limit is None
    assert result.requires_officer_review


def test_unavailable_lookup_is_not_reported_as_confirmed_missing() -> None:
    lookup = FakeMemberPolicyLookup(error=StarrConnectionError())

    result = PolicyContextResolver(lookup).resolve("POL-TEST-3")

    assert result.status is PolicyContextStatus.UNAVAILABLE
    assert result.context is None
    assert result.confirmed_missing_fields == ()
    assert "policy_product" in result.unavailable_fields
    assert "remaining_annual_limit" in result.unavailable_fields
    assert result.requires_officer_review
    assert any("lookup is unavailable" in reason for reason in result.review_reasons)


def test_lookup_diagnostics_survive_officer_review_resolution(caplog) -> None:
    error = StarrSoapHttpError(503, operation="GetPolicy")
    result = PolicyContextResolver(
        FakeMemberPolicyLookup(error=error)
    ).resolve(
        "POL-PRIVATE",
        document_product=PolicyProduct.SMART_HEALTH,
    )

    assert result.status is PolicyContextStatus.UNAVAILABLE
    assert result.context is None
    assert result.lookup_failure_code == "http_error"
    assert result.lookup_operation == "GetPolicy"
    assert result.lookup_http_status == 503
    assert result.lookup_fault_code is None
    assert result.lookup_transport_diagnostic_code is None
    assert "POL-PRIVATE" not in caplog.text
    assert "Starr policy lookup failed" in caplog.text


def test_policy_field_value_rejects_unverified_value() -> None:
    with pytest.raises(ValueError, match="Only verified"):
        PolicyFieldValue(
            status=PolicyFieldStatus.UNAVAILABLE,
            value=Decimal("100"),
        )


def test_core_policy_mapping_preserves_only_contract_verified_fields() -> None:
    class CoreLookup:
        def lookup(
            self,
            request: MemberPolicyLookupRequest,
        ) -> StarrPolicyResponse:
            assert request.policy_number == "POL-CORE"
            return StarrPolicyResponse(
                policy_number="POL-CORE",
                plan="Family Floater",
                member_name="Core Member",
                age=42,
                gender="F",
                date_of_birth=date(1984, 2, 3),
                sum_insured=Decimal("500000"),
                first_policy_start_date=date(2020, 1, 1),
            )

    result = PolicyContextResolver(
        StarrPolicyMemberLookup(CoreLookup())
    ).resolve("POL-CORE")

    assert result.status is PolicyContextStatus.PARTIAL
    assert result.context is not None
    assert result.context.policy_product is PolicyProduct.FAMILY_FLOATER
    assert result.context.admission_age == 42
    assert result.context.sum_insured == Decimal("500000")
    assert result.context.first_policy_start_date == date(2020, 1, 1)
    assert result.context.remaining_annual_limit is None
    assert result.unavailable_fields == (
        "remaining_annual_limit",
        "continuous_coverage_confirmed",
    )
    assert result.member_name.status is PolicyFieldStatus.VERIFIED
    assert result.member_name.value == "Core Member"
    assert result.gender.value == "F"
    assert result.date_of_birth.value == date(1984, 2, 3)


def test_unrecognized_core_plan_is_not_guessed() -> None:
    class CoreLookup:
        def lookup(
            self,
            request: MemberPolicyLookupRequest,
        ) -> StarrPolicyResponse:
            return StarrPolicyResponse(
                policy_number=request.policy_number,
                plan="Unlisted Plan",
                member_name=None,
                age=None,
                gender=None,
                date_of_birth=None,
                sum_insured=None,
                first_policy_start_date=None,
            )

    result = PolicyContextResolver(
        StarrPolicyMemberLookup(CoreLookup())
    ).resolve("POL-UNKNOWN")

    assert result.context is None
    assert "policy_product" in result.unavailable_fields


def test_document_product_cannot_fallback_when_core_lookup_is_unavailable() -> None:
    lookup = FakeMemberPolicyLookup(error=StarrConnectionError())
    result = PolicyContextResolver(lookup).resolve(
        "POL-DOCUMENT",
        document_product=PolicyProduct.SMART_HEALTH,
    )

    assert result.status is PolicyContextStatus.UNAVAILABLE
    assert result.context is None
    assert lookup.request == MemberPolicyLookupRequest("POL-DOCUMENT")
    assert not result.product_conflict
    assert any("lookup is unavailable" in reason for reason in result.review_reasons)


def test_missing_document_policy_number_does_not_call_starr() -> None:
    lookup = FakeMemberPolicyLookup(_complete_lookup_data())

    result = PolicyContextResolver(lookup).resolve(None)

    assert lookup.request is None
    assert result.status is PolicyContextStatus.UNAVAILABLE
    assert result.context is None
    assert result.lookup_failure_code is None
    assert any(
        "could not be verified" in reason for reason in result.review_reasons
    )


def test_policy_not_found_requires_officer_review() -> None:
    error = StarrPolicyNotFoundError("POLICY_NOT_FOUND")
    result = PolicyContextResolver(
        FakeMemberPolicyLookup(error=error)
    ).resolve("POL-DOCUMENT")

    assert result.status is PolicyContextStatus.UNAVAILABLE
    assert result.context is None
    assert result.lookup_failure_code == "policy_not_found"
    assert result.lookup_fault_code == "POLICY_NOT_FOUND"
    assert any("did not find" in reason for reason in result.review_reasons)


def test_core_product_is_preferred_and_document_mismatch_requires_review() -> None:
    class CoreLookup:
        def lookup(
            self,
            request: MemberPolicyLookupRequest,
        ) -> StarrPolicyResponse:
            return StarrPolicyResponse(
                policy_number=request.policy_number,
                plan="Family Floater",
                member_name=None,
                age=None,
                gender=None,
                date_of_birth=None,
                sum_insured=None,
                first_policy_start_date=None,
            )

    result = PolicyContextResolver(
        StarrPolicyMemberLookup(CoreLookup())
    ).resolve(
        "POL-CONFLICT",
        document_product=PolicyProduct.SMART_HEALTH,
    )

    assert result.context is not None
    assert result.context.policy_product is PolicyProduct.FAMILY_FLOATER
    assert result.product_conflict
    assert any("conflicts" in reason for reason in result.review_reasons)


def test_conflicting_document_products_do_not_supply_a_fallback_product() -> None:
    result = PolicyContextResolver(
        FakeMemberPolicyLookup(error=StarrConnectionError())
    ).resolve(
        "POL-AMBIGUOUS",
        document_product_conflict=True,
    )

    assert result.context is None
    assert result.product_conflict
    assert any("conflicts" in reason for reason in result.review_reasons)
