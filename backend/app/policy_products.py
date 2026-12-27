from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.adjudication import PolicyProduct


_PRODUCT_LABELS = {
    "senior_care": "Senior Care",
    "family_floater": "Family Floater",
    "smart_health": "Smart Health",
}

_PRODUCT_LOOKUP = {
    normalized: product
    for product, label in _PRODUCT_LABELS.items()
    for normalized in (
        label.casefold(),
        f"starr {label}".casefold(),
    )
}


def policy_product_from_name(value: str) -> PolicyProduct | None:
    normalized = " ".join(value.split()).casefold()
    product_value = _PRODUCT_LOOKUP.get(normalized)
    if product_value is None:
        return None
    from app.adjudication import PolicyProduct

    return PolicyProduct(product_value)


def policy_product_name(product: PolicyProduct) -> str:
    return f"Starr {_PRODUCT_LABELS[product.value]}"


def _product_pattern(label: str) -> re.Pattern[str]:
    phrase = r"\s+".join(re.escape(part) for part in label.split())
    return re.compile(
        rf"(?<![A-Za-z0-9])(?:Starr\s+)?{phrase}(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


_PRODUCT_PATTERNS = {
    product_value: _product_pattern(label)
    for product_value, label in _PRODUCT_LABELS.items()
}

_POLICY_PRODUCT_CONTEXT = re.compile(
    r"\bpolicy\s+(?:wording|product)\b|"
    r"^\s*(?:plan(?:\s+name)?|product(?:\s+name)?)\s*(?::|-|$)",
    re.IGNORECASE | re.MULTILINE,
)


def extract_policy_product_mentions(
    text: str,
) -> list[tuple[PolicyProduct, str, str]]:
    from app.adjudication import PolicyProduct

    mentions = sorted(
        (
            match.start(),
            product_value,
            match,
        )
        for product_value, pattern in _PRODUCT_PATTERNS.items()
        for match in pattern.finditer(text)
    )
    if not _POLICY_PRODUCT_CONTEXT.search(text):
        return []

    seen: set[PolicyProduct] = set()
    extracted: list[tuple[PolicyProduct, str, str]] = []
    for _, product_value, match in mentions:
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        line = text[line_start:line_end]
        product = PolicyProduct(product_value)
        if product in seen:
            continue
        seen.add(product)
        supporting_text = " ".join(line.split())
        extracted.append(
            (
                product,
                match.group(0),
                supporting_text or match.group(0),
            )
        )
    return extracted
