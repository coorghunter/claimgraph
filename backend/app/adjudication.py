from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum

from app.document_processing import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
)
from app.rules import RulesVersion


CENT = Decimal("0.01")
ZERO = Decimal("0")


class PolicyProduct(str, Enum):
    SENIOR_CARE = "senior_care"
    FAMILY_FLOATER = "family_floater"
    SMART_HEALTH = "smart_health"


class Decision(str, Enum):
    PAYABLE = "payable"
    NOT_PAYABLE = "not_payable"
    REVIEW = "review"


@dataclass(frozen=True)
class AdjudicationContext:
    """Explicit claim facts not reliably derivable from extracted bill text."""

    policy_product: PolicyProduct
    hospitalization_hours: Decimal | None = None
    is_day_care: bool | None = None
    is_accident: bool | None = None
    illness_contracted_date: date | None = None
    first_policy_start_date: date | None = None
    room_days: Decimal | None = None
    sum_insured: Decimal | None = None
    remaining_annual_limit: Decimal | None = None
    admission_age: int | None = None
    continuous_coverage_confirmed: bool | None = None
    cataract_eye_count: int | None = None
    cataract_charge_items: tuple[BillLineItemEvidence, ...] = ()
    rules_version: RulesVersion = RulesVersion.M6
    network_hospital: bool | None = None
    evidence_uncertain: bool = False
    fraud_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Deduction:
    amount: Decimal
    reason: str
    clause_reference: str
    source_evidence: tuple[BillLineItemEvidence, ...] = ()


@dataclass(frozen=True)
class AdjudicationResult:
    policy_product: PolicyProduct
    decision: Decision
    payable_amount: Decimal | None
    deductions: tuple[Deduction, ...]
    explanations: tuple[str, ...]
    review_reasons: tuple[str, ...]
    fraud_flags: tuple[str, ...]
    source_evidence: EvidenceExtractionResult


_PRODUCT_NAMES = {
    PolicyProduct.SENIOR_CARE: "Senior Care",
    PolicyProduct.FAMILY_FLOATER: "Family Floater",
    PolicyProduct.SMART_HEALTH: "Smart Health",
}
_ROOM_LIMITS = {
    PolicyProduct.SENIOR_CARE: (Decimal("5000"), Decimal("10000")),
    PolicyProduct.FAMILY_FLOATER: (Decimal("6000"), Decimal("12000")),
}
_CATARACT_LIMITS = {
    PolicyProduct.SENIOR_CARE: Decimal("30000"),
    PolicyProduct.FAMILY_FLOATER: Decimal("35000"),
    PolicyProduct.SMART_HEALTH: Decimal("40000"),
}
_NON_PAYABLE = (
    ("diet charges for attendant", "Attendant diet"),
    ("gloves", "Gloves"),
    ("cosmetic charges", "Cosmetic charges"),
    ("telephone", "Telephone charges"),
    ("documentation", "Documentation charges"),
    ("admission kit", "Admission kit"),
    ("attendant charges", "Attendant charges"),
)
_PROPORTIONATE_TERMS = (
    "nursing",
    "doctor visit",
    "surgeon",
    "anaesthetist",
    "ot charges",
    "operation theatre",
)


def adjudicate_claim(
    evidence: EvidenceExtractionResult,
    context: AdjudicationContext,
) -> AdjudicationResult:
    """Apply the supported policy clauses without changing source evidence."""
    product = _PRODUCT_NAMES[context.policy_product]

    def clause(number: str) -> str:
        return f"{product} clause {number}"

    deductions: list[Deduction] = []
    explanations: list[str] = []
    reviews: list[str] = []
    denials: list[str] = []
    deducted_by_line: dict[int, Decimal] = {}
    items = evidence.bill_line_items or []

    if context.evidence_uncertain:
        reviews.append("Evidence was explicitly marked uncertain.")
    if context.rules_version is RulesVersion.UNRESOLVED:
        reviews.append(
            "An unambiguous admission date is needed to select the applicable "
            "rules version."
        )
    if context.remaining_annual_limit is None:
        reviews.append(
            f"Remaining annual limit is needed to apply {clause('1.3')}."
        )
    elif context.remaining_annual_limit < ZERO:
        reviews.append("Remaining annual limit cannot be negative.")
    if evidence.conflicting_fields:
        reviews.append(
            "Conflicting evidence fields: "
            + ", ".join(sorted(field.value for field in evidence.conflicting_fields))
        )
    if evidence.bill_review_required:
        reviews.extend(
            evidence.bill_review_reasons
            or ("Bill amounts require officer review.",)
        )
    if any(validation.has_discrepancy for validation in evidence.financial_validations):
        reviews.append("Extracted bill lines do not reconcile with the billed total.")
    if context.fraud_flags:
        reviews.append(
            "Fraud/document-integrity flags require investigation; they are "
            "not automatic rejection reasons."
        )
    if (
        context.policy_product == PolicyProduct.SMART_HEALTH
        and context.admission_age is None
    ):
        reviews.append(
            "Admission age is needed to evaluate Smart Health clause 6.1."
        )
    elif context.admission_age is not None and context.admission_age < 0:
        reviews.append("Admission age cannot be negative.")

    m7_day_care = (
        context.rules_version is RulesVersion.M7
        and context.is_day_care is True
    )
    hours = context.hospitalization_hours
    if m7_day_care:
        explanations.append(
            "Eligible day-care treatment bypasses the 24-hour minimum "
            "(Starr Health M7)."
        )
    elif hours is None:
        reviews.append(f"Hospitalization duration is needed for {clause('1.1')}.")
    elif hours < ZERO:
        reviews.append("Hospitalization duration cannot be negative.")
    elif hours < Decimal("24"):
        if context.is_day_care is True:
            reviews.append(
                f"Day-care eligibility needs Annexure II review under "
                f"{clause('1.1')}; Annexure II is unavailable."
            )
        elif context.is_day_care is None:
            reviews.append(
                f"The stay is under 24 hours and day-care status is unknown "
                f"under {clause('1.1')}."
            )
        else:
            denials.append(
                f"Stay is under 24 consecutive hours and is not identified as "
                f"day care under {clause('1.1')}."
            )
    else:
        explanations.append(f"24-hour hospitalization threshold met ({clause('1.1')}).")

    _check_initial_wait(context, clause, explanations, reviews, denials)

    for index, item in enumerate(items):
        if item.amount < ZERO:
            reviews.append(
                f"Negative line-item amount requires review: "
                f"{item.source_filename} page {item.page_number}."
            )
            continue
        nonpayable = _non_payable_reason(item.description)
        if nonpayable is not None:
            reason, display = nonpayable
            amount = _money(item.amount)
            deductions.append(
                Deduction(amount, reason, clause("5.1"), (item,))
            )
            deducted_by_line[index] = amount
            explanations.append(
                f"Deducted {amount} for {display} ({clause('5.1')})."
            )

    if not items:
        reviews.append("Bill-line-item evidence is missing.")
    if m7_day_care:
        explanations.append(
            "Room-rent caps and proportionate room-rent deductions do not "
            "apply to eligible day-care treatment (Starr Health M7)."
        )
    else:
        _apply_room_limit(
            items, context, clause, deductions, explanations, reviews,
            deducted_by_line,
        )

    diagnoses = evidence.diagnoses or []
    if not diagnoses:
        reviews.append(
            "Diagnosis evidence is missing; cataract-specific rules cannot "
            "be evaluated."
        )
    cataract = any(
        "cataract" in candidate.extracted_value.casefold()
        for candidate in diagnoses
    )
    cataract_wait_passed = False
    if cataract:
        cataract_wait_passed = _check_cataract_wait(
            evidence, context, clause, explanations, reviews, denials
        )
        if cataract_wait_passed:
            _apply_cataract_limit(
                evidence, context, clause, deductions, explanations, reviews,
                deducted_by_line,
            )

    total = _billed_total(evidence, reviews)
    payable: Decimal | None = None
    if total is not None:
        deductions_total = sum((deduction.amount for deduction in deductions), ZERO)
        if deductions_total > total:
            reviews.append("Known deductions exceed the extracted billed total.")
        else:
            remaining = _money(total - deductions_total)
            if not denials:
                copayment = _copayment_rate(context, clause, explanations, reviews)
                if copayment is not None:
                    copay_amount = _money(remaining * copayment)
                    if copay_amount:
                        deductions.append(
                            Deduction(copay_amount, "Policy co-payment", clause("6.1"))
                        )
                        explanations.append(
                            f"Applied {copayment * 100}% co-payment "
                            f"({clause('6.1')})."
                        )
                    payable = _money(remaining - copay_amount)

    if payable is not None and context.remaining_annual_limit is not None:
        annual_limit = _money(context.remaining_annual_limit)
        if annual_limit >= ZERO and payable > annual_limit:
            annual_deduction = _money(payable - annual_limit)
            deductions.append(
                Deduction(
                    annual_deduction,
                    "Remaining annual sum-insured limit",
                    clause("1.3"),
                )
            )
            explanations.append(
                f"Capped payable amount at {annual_limit} under {clause('1.3')}."
            )
            payable = annual_limit

    if denials:
        explanations.extend(denials)
    if context.fraud_flags:
        explanations.append(
            "Fraud flags are preserved for investigation and do not alone "
            "determine rejection."
        )

    if reviews:
        decision, payable = Decision.REVIEW, None
    elif denials:
        decision, payable = Decision.NOT_PAYABLE, ZERO
    elif payable == ZERO:
        decision = Decision.NOT_PAYABLE
    else:
        decision = Decision.PAYABLE

    return AdjudicationResult(
        policy_product=context.policy_product,
        decision=decision,
        payable_amount=payable,
        deductions=tuple(deductions),
        explanations=tuple(explanations),
        review_reasons=tuple(dict.fromkeys(reviews)),
        fraud_flags=context.fraud_flags,
        source_evidence=evidence,
    )


def _check_initial_wait(
    context: AdjudicationContext,
    clause: Callable[[str], str],
    explanations: list[str],
    reviews: list[str],
    denials: list[str],
) -> None:
    reference = clause("3.1")
    if context.is_accident is True:
        explanations.append(f"Accident exception applies ({reference}).")
    elif context.is_accident is None:
        reviews.append(f"Accident/illness status is needed for {reference}.")
    elif context.first_policy_start_date is None:
        reviews.append(f"First policy start date is needed for {reference}.")
    elif context.illness_contracted_date is None:
        reviews.append(f"Illness-contracted date is needed for {reference}.")
    else:
        elapsed = (
            context.illness_contracted_date - context.first_policy_start_date
        ).days
        if elapsed < 0:
            reviews.append(
                f"Illness date precedes policy start; {reference} does not "
                "resolve this case."
            )
        elif elapsed < 30:
            denials.append(
                f"Illness was contracted within 30 days of policy start "
                f"({reference})."
            )
        elif elapsed == 30:
            reviews.append(f"The day-30 boundary needs review ({reference}).")
        else:
            explanations.append(f"Initial waiting period elapsed ({reference}).")


def _check_cataract_wait(
    evidence: EvidenceExtractionResult,
    context: AdjudicationContext,
    clause: Callable[[str], str],
    explanations: list[str],
    reviews: list[str],
    denials: list[str],
) -> bool:
    reference = clause("3.2")
    start = context.first_policy_start_date
    admission = _candidate_date(evidence.admission_dates)
    if start is None:
        reviews.append(f"First policy start date is needed for {reference}.")
        return False
    if admission is None:
        reviews.append(f"An unambiguous admission date is needed for {reference}.")
        return False
    if context.continuous_coverage_confirmed is None:
        reviews.append(f"Continuous coverage must be confirmed for {reference}.")
        return False
    if context.continuous_coverage_confirmed is False:
        denials.append(f"Continuous coverage is not established ({reference}).")
        return False
    if admission < start:
        reviews.append(f"Admission precedes policy start ({reference}).")
        return False
    if admission < _add_months(start, 24):
        denials.append(f"Cataract treatment is before 24 months ({reference}).")
        return False
    explanations.append(f"Cataract 24-month waiting period met ({reference}).")
    return True


def _apply_room_limit(
    items: list[BillLineItemEvidence],
    context: AdjudicationContext,
    clause: Callable[[str], str],
    deductions: list[Deduction],
    explanations: list[str],
    reviews: list[str],
    deducted_by_line: dict[int, Decimal],
) -> None:
    room_lines = [
        (index, item, _room_type(item.description))
        for index, item in enumerate(items)
        if _room_type(item.description) is not None
    ]
    if not room_lines:
        return
    if len({kind for _, _, kind in room_lines}) != 1 or len(room_lines) != 1:
        reviews.append(
            "Multiple or mixed room-charge lines need room-day allocation review."
        )
        return
    if context.room_days is None or context.room_days <= ZERO:
        reviews.append(f"Positive room days are needed for {clause('4.1')}.")
        return

    index, item, kind = room_lines[0]
    if context.policy_product == PolicyProduct.SMART_HEALTH:
        if context.sum_insured is None or context.sum_insured <= ZERO:
            reviews.append(
                f"Sum insured is needed for the percentage room limit "
                f"({clause('4.1')}); no amount is guessed."
            )
            return
        daily_limit = context.sum_insured * (
            Decimal("0.01") if kind == "normal" else Decimal("0.02")
        )
    else:
        normal, icu = _ROOM_LIMITS[context.policy_product]
        daily_limit = normal if kind == "normal" else icu

    allowed = daily_limit * context.room_days
    if item.amount <= allowed:
        explanations.append(f"Room rent is within limit ({clause('4.1')}).")
        return

    room_cut = _money(item.amount - allowed)
    deductions.append(
        Deduction(
            room_cut,
            f"{kind} room rent above limit",
            clause("4.1"),
            (item,),
        )
    )
    deducted_by_line[index] = deducted_by_line.get(index, ZERO) + room_cut
    ratio = allowed / item.amount
    for other_index, other in enumerate(items):
        if not any(term in other.description.casefold() for term in _PROPORTIONATE_TERMS):
            continue
        eligible = max(
            ZERO,
            other.amount - deducted_by_line.get(other_index, ZERO),
        )
        cut = _money(eligible * (Decimal("1") - ratio))
        if cut:
            deductions.append(
                Deduction(
                    cut,
                    "Proportionate reduction for room above limit",
                    clause("4.2"),
                    (other,),
                )
            )
            deducted_by_line[other_index] = (
                deducted_by_line.get(other_index, ZERO) + cut
            )
    explanations.append(
        f"Applied {kind} room limit of {daily_limit} per day for "
        f"{context.room_days} days and deducted {room_cut} "
        f"({clause('4.1')}, {clause('4.2')})."
    )


def _apply_cataract_limit(
    evidence: EvidenceExtractionResult,
    context: AdjudicationContext,
    clause: Callable[[str], str],
    deductions: list[Deduction],
    explanations: list[str],
    reviews: list[str],
    deducted_by_line: dict[int, Decimal],
) -> None:
    reference = clause("4.3")
    if context.cataract_eye_count is None or context.cataract_eye_count <= 0:
        reviews.append(f"Cataract eye count is needed for {reference}.")
        return
    if not context.cataract_charge_items:
        reviews.append(
            f"Cataract charge evidence is needed to apply {reference}."
        )
        return
    items = evidence.bill_line_items or []
    indices = _matching_indices(items, context.cataract_charge_items)
    if indices is None:
        reviews.append(
            "Cataract charge items must come from preserved bill-line evidence."
        )
        return

    eligible = sum(
        (
            max(ZERO, items[index].amount - deducted_by_line.get(index, ZERO))
            for index in indices
        ),
        ZERO,
    )
    per_eye = _CATARACT_LIMITS[context.policy_product]
    cut = _money(max(ZERO, eligible - per_eye * context.cataract_eye_count))
    if cut:
        sources = tuple(items[index] for index in indices)
        deductions.append(
            Deduction(cut, "Cataract sub-limit", reference, sources)
        )
        explanations.append(
            f"Applied INR {per_eye} per-eye cataract limit after other "
            f"deductions ({reference})."
        )
    else:
        explanations.append(f"Cataract charges are within limit ({reference}).")


def _copayment_rate(
    context: AdjudicationContext,
    clause: Callable[[str], str],
    explanations: list[str],
    reviews: list[str],
) -> Decimal | None:
    reference = clause("6.1")
    if context.policy_product == PolicyProduct.SENIOR_CARE:
        rate = Decimal("0.20")
    elif context.policy_product == PolicyProduct.FAMILY_FLOATER:
        explanations.append(f"No co-payment applies ({reference}).")
        rate = ZERO
    else:
        if context.admission_age is None:
            reviews.append(f"Admission age is needed for {reference}.")
            return None
        if context.admission_age < 0:
            reviews.append("Admission age cannot be negative.")
            return None
        if context.admission_age >= 61:
            rate = Decimal("0.10")
        else:
            explanations.append(
                f"Admission age below 61; no co-payment ({reference})."
            )
            rate = ZERO

    if context.rules_version is not RulesVersion.M7:
        return rate
    if context.network_hospital is None:
        reviews.append(
            "Network status is needed to calculate the M7 co-payment."
        )
        return None
    if not context.network_hospital:
        rate += Decimal("0.15")
        explanations.append(
            f"Applied the 15% non-network co-payment (Starr Health M7, "
            f"{reference})."
        )
    if rate > Decimal("0.30"):
        explanations.append(
            f"Combined co-payment capped at 30% (Starr Health M7, {reference})."
        )
        return Decimal("0.30")
    return rate


def _billed_total(
    evidence: EvidenceExtractionResult,
    reviews: list[str],
) -> Decimal | None:
    candidates = evidence.total_billed or []
    if not candidates:
        reviews.append("A billed-total candidate is needed to calculate payment.")
        return None
    try:
        amounts = {Decimal(candidate.extracted_value) for candidate in candidates}
    except (InvalidOperation, ValueError):
        reviews.append("A billed-total candidate is not a valid decimal amount.")
        return None
    if len(amounts) != 1:
        reviews.append("Billed-total candidates disagree; no value is selected.")
        return None
    total = _money(next(iter(amounts)))
    if total < ZERO:
        reviews.append("Billed total cannot be negative.")
        return None
    return total


def _non_payable_reason(description: str) -> tuple[str, str] | None:
    normalized = " ".join(description.casefold().split())
    return next(
        (
            (reason, "5.1")
            for phrase, reason in _NON_PAYABLE
            if phrase in normalized
        ),
        None,
    )


def _room_type(description: str) -> str | None:
    normalized = " ".join(description.casefold().split())
    if "icu" in normalized:
        return "icu"
    if "room rent" in normalized or "room charges" in normalized:
        return "normal"
    return None


def _candidate_date(
    candidates: list[EvidenceCandidate] | None,
) -> date | None:
    try:
        values = {
            date.fromisoformat(candidate.extracted_value)
            for candidate in candidates or []
        }
    except ValueError:
        return None
    return next(iter(values)) if len(values) == 1 else None


def _matching_indices(
    all_items: list[BillLineItemEvidence],
    selected: tuple[BillLineItemEvidence, ...],
) -> list[int] | None:
    available = list(range(len(all_items)))
    result: list[int] = []
    for selected_item in selected:
        index = next(
            (
                i for i in available
                if all_items[i] is selected_item or all_items[i] == selected_item
            ),
            None,
        )
        if index is None:
            return None
        available.remove(index)
        result.append(index)
    return result


def _add_months(value: date, months: int) -> date:
    absolute_month = value.year * 12 + value.month - 1 + months
    year, month = divmod(absolute_month, 12)
    month += 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)
