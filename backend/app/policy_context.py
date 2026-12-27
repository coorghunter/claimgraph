from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Generic, TypeVar

from app.adjudication import AdjudicationContext, PolicyProduct
from app.policy_products import policy_product_from_name
from app.starr_soap import (
    MemberPolicyLookup,
    MemberPolicyLookupRequest,
    StarrLookupError,
    StarrPolicyNotFoundError,
    StarrPolicyResponse,
)


ValueT = TypeVar("ValueT")
logger = logging.getLogger(__name__)


class PolicyFieldStatus(str, Enum):
    VERIFIED = "verified"
    CONFIRMED_MISSING = "confirmed_missing"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PolicyFieldValue(Generic[ValueT]):
    """Normalized value state; this is not a SOAP response field model."""

    status: PolicyFieldStatus
    value: ValueT | None = None

    def __post_init__(self) -> None:
        if (self.status is PolicyFieldStatus.VERIFIED) != (self.value is not None):
            raise ValueError(
                "Only verified policy fields may contain a value"
            )

    @classmethod
    def verified(cls, value: ValueT) -> PolicyFieldValue[ValueT]:
        return cls(PolicyFieldStatus.VERIFIED, value)

    @classmethod
    def confirmed_missing(cls) -> PolicyFieldValue[ValueT]:
        return cls(PolicyFieldStatus.CONFIRMED_MISSING)

    @classmethod
    def unavailable(cls) -> PolicyFieldValue[ValueT]:
        return cls(PolicyFieldStatus.UNAVAILABLE)


@dataclass(frozen=True)
class PolicyMemberLookupData:
    """Internal projection for mapping verified lookup data to adjudication.

    A contract-specific transport must populate these states only after the
    actual Starr response contract is available. They are not wire fields.
    """

    policy_product: PolicyFieldValue[PolicyProduct] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    admission_age: PolicyFieldValue[int] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    sum_insured: PolicyFieldValue[Decimal] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    first_policy_start_date: PolicyFieldValue[date] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    remaining_annual_limit: PolicyFieldValue[Decimal] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    continuous_coverage_confirmed: PolicyFieldValue[bool] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    member_name: PolicyFieldValue[str] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    gender: PolicyFieldValue[str] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    date_of_birth: PolicyFieldValue[date] = field(
        default_factory=PolicyFieldValue.unavailable
    )


class PolicyContextStatus(str, Enum):
    """Completeness of the policy/member projection, not the whole claim."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PolicyContextResolution:
    status: PolicyContextStatus
    context: AdjudicationContext | None
    confirmed_missing_fields: tuple[str, ...]
    unavailable_fields: tuple[str, ...]
    review_reasons: tuple[str, ...]
    member_name: PolicyFieldValue[str] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    gender: PolicyFieldValue[str] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    date_of_birth: PolicyFieldValue[date] = field(
        default_factory=PolicyFieldValue.unavailable
    )
    product_conflict: bool = False
    lookup_failure_code: str | None = None
    lookup_operation: str | None = None
    lookup_http_status: int | None = None
    lookup_fault_code: str | None = None
    lookup_transport_diagnostic_code: str | None = None

    @property
    def requires_officer_review(self) -> bool:
        return bool(self.review_reasons)


_FIELD_NAMES = (
    "policy_product",
    "admission_age",
    "sum_insured",
    "first_policy_start_date",
    "remaining_annual_limit",
    "continuous_coverage_confirmed",
)


class PolicyContextResolver:
    def __init__(
        self,
        lookup: MemberPolicyLookup[PolicyMemberLookupData],
    ) -> None:
        self._lookup = lookup

    def resolve(
        self,
        policy_number: str | None,
        document_product: PolicyProduct | None = None,
        *,
        document_product_conflict: bool = False,
        policy_number_review_reason: str | None = None,
    ) -> PolicyContextResolution:
        if policy_number_review_reason is not None:
            return self._unavailable_resolution(
                policy_number_review_reason,
                product_conflict=document_product_conflict,
            )
        if policy_number is None or not policy_number.strip():
            return self._unavailable_resolution(
                "A policy number could not be verified from claim documents; "
                "officer review is required.",
                product_conflict=document_product_conflict,
            )

        try:
            data = self._lookup.lookup(
                MemberPolicyLookupRequest(policy_number)
            )
        except StarrLookupError as exc:
            logger.warning(
                "Starr policy lookup failed; failure_code=%s operation=%s "
                "http_status=%s fault_code=%s "
                "transport_diagnostic_code=%s",
                exc.diagnostic_code,
                exc.operation,
                exc.http_status,
                exc.fault_code,
                exc.transport_diagnostic_code,
            )
            reason = (
                "Starr did not find the verified document policy number; "
                "officer review is required."
                if isinstance(exc, StarrPolicyNotFoundError)
                else "Starr member/policy lookup is unavailable; officer "
                "review is required."
            )
            return self._unavailable_resolution(
                reason,
                product_conflict=document_product_conflict,
                lookup_error=exc,
            )

        fields = (
            ("policy_product", data.policy_product),
            ("admission_age", data.admission_age),
            ("sum_insured", data.sum_insured),
            ("first_policy_start_date", data.first_policy_start_date),
            ("remaining_annual_limit", data.remaining_annual_limit),
            (
                "continuous_coverage_confirmed",
                data.continuous_coverage_confirmed,
            ),
        )
        confirmed_missing = tuple(
            name
            for name, value in fields
            if value.status is PolicyFieldStatus.CONFIRMED_MISSING
        )
        unavailable = tuple(
            name
            for name, value in fields
            if value.status is PolicyFieldStatus.UNAVAILABLE
        )
        core_product = _verified_value(data.policy_product)
        product_conflict = document_product_conflict or (
            core_product is not None
            and document_product is not None
            and core_product is not document_product
        )
        if (
            document_product is not None
            and data.policy_product.status is PolicyFieldStatus.CONFIRMED_MISSING
        ):
            product_conflict = True
        policy_product = core_product
        if policy_product is not None:
            confirmed_missing = tuple(
                name for name in confirmed_missing if name != "policy_product"
            )
            unavailable = tuple(
                name for name in unavailable if name != "policy_product"
            )
        context = None
        if policy_product is not None:
            context = AdjudicationContext(
                policy_product=policy_product,
                admission_age=_verified_value(data.admission_age),
                sum_insured=_verified_value(data.sum_insured),
                first_policy_start_date=_verified_value(
                    data.first_policy_start_date
                ),
                remaining_annual_limit=_verified_value(
                    data.remaining_annual_limit
                ),
                continuous_coverage_confirmed=_verified_value(
                    data.continuous_coverage_confirmed
                ),
            )

        status = (
            PolicyContextStatus.COMPLETE
            if not confirmed_missing and not unavailable
            else PolicyContextStatus.PARTIAL
        )
        review_reasons = self._review_reasons(
            context,
            confirmed_missing,
            unavailable,
            product_conflict,
        )
        return PolicyContextResolution(
            status=status,
            context=context,
            confirmed_missing_fields=confirmed_missing,
            unavailable_fields=unavailable,
            review_reasons=review_reasons,
            member_name=data.member_name,
            gender=data.gender,
            date_of_birth=data.date_of_birth,
            product_conflict=product_conflict,
            lookup_failure_code=None,
            lookup_operation=None,
            lookup_http_status=None,
            lookup_fault_code=None,
            lookup_transport_diagnostic_code=None,
        )

    @staticmethod
    def _unavailable_resolution(
        reason: str,
        *,
        product_conflict: bool = False,
        lookup_error: StarrLookupError | None = None,
    ) -> PolicyContextResolution:
        review_reasons = [reason]
        if product_conflict:
            review_reasons.append(
                "Policy product evidence conflicts with the policy lookup or "
                "other documents; officer review is required."
            )
        return PolicyContextResolution(
            status=PolicyContextStatus.UNAVAILABLE,
            context=None,
            confirmed_missing_fields=(),
            unavailable_fields=_FIELD_NAMES,
            review_reasons=tuple(review_reasons),
            product_conflict=product_conflict,
            lookup_failure_code=(
                lookup_error.diagnostic_code
                if lookup_error is not None
                else None
            ),
            lookup_operation=(
                lookup_error.operation if lookup_error is not None else None
            ),
            lookup_http_status=(
                lookup_error.http_status if lookup_error is not None else None
            ),
            lookup_fault_code=(
                lookup_error.fault_code if lookup_error is not None else None
            ),
            lookup_transport_diagnostic_code=(
                lookup_error.transport_diagnostic_code
                if lookup_error is not None
                else None
            ),
        )

    @staticmethod
    def _review_reasons(
        context: AdjudicationContext | None,
        confirmed_missing: tuple[str, ...],
        unavailable: tuple[str, ...],
        product_conflict: bool = False,
    ) -> tuple[str, ...]:
        reasons = [
            f"{name} is confirmed missing from policy/member data."
            for name in confirmed_missing
        ]
        reasons.extend(
            f"{name} is unavailable from policy/member data."
            for name in unavailable
        )
        if context is None:
            reasons.append(
                "Policy product is required to construct adjudication context."
            )
        elif context.remaining_annual_limit is None:
            reasons.append(
                "Remaining annual limit is required by adjudication."
            )

        if (
            context is not None
            and context.policy_product is PolicyProduct.SMART_HEALTH
        ):
            if context.admission_age is None:
                reasons.append(
                    "Admission age is required for Smart Health co-payment."
                )
            if context.sum_insured is None:
                reasons.append(
                    "Sum insured is required if the Smart Health room limit "
                    "applies."
                )

        if product_conflict:
            reasons.append(
                "Policy product evidence conflicts with the policy lookup or "
                "other documents; officer review is required."
            )

        return tuple(dict.fromkeys(reasons))


class UnavailableMemberPolicyLookup:
    """Explicit placeholder until a contract-specific Starr lookup is wired."""

    def lookup(
        self,
        request: MemberPolicyLookupRequest,
    ) -> PolicyMemberLookupData:
        raise StarrLookupError()


class StarrPolicyMemberLookup:
    """Project Core v1 fields into the existing policy-context boundary."""

    def __init__(
        self,
        adapter: MemberPolicyLookup[StarrPolicyResponse],
    ) -> None:
        self._adapter = adapter

    def lookup(
        self,
        request: MemberPolicyLookupRequest,
    ) -> PolicyMemberLookupData:
        response: StarrPolicyResponse = self._adapter.lookup(request)
        if response.policy_number != request.policy_number:
            raise StarrLookupError()
        product = (
            policy_product_from_name(response.plan)
            if response.plan is not None
            else None
        )
        return PolicyMemberLookupData(
            policy_product=(
                PolicyFieldValue.verified(product)
                if product is not None
                else PolicyFieldValue.unavailable()
            ),
            admission_age=_field_value(response.age),
            sum_insured=_field_value(response.sum_insured),
            first_policy_start_date=_field_value(
                response.first_policy_start_date
            ),
            remaining_annual_limit=PolicyFieldValue.unavailable(),
            continuous_coverage_confirmed=PolicyFieldValue.unavailable(),
            member_name=_field_value(response.member_name),
            gender=_field_value(response.gender),
            date_of_birth=_field_value(response.date_of_birth),
        )


def _verified_value(
    field_value: PolicyFieldValue[ValueT],
) -> ValueT | None:
    if field_value.status is PolicyFieldStatus.VERIFIED:
        return field_value.value
    return None


def _field_value(
    value: ValueT | None,
) -> PolicyFieldValue[ValueT]:
    return (
        PolicyFieldValue.verified(value)
        if value is not None
        else PolicyFieldValue.unavailable()
    )
