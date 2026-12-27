from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.document_processing.models import OCRTextLine
from app.evidence.models import EvidenceField


@dataclass(frozen=True)
class BillAmountMatch:
    field: EvidenceField
    amount: Decimal
    original_text: str
    supporting_text: str
    candidate_confidence: float


@dataclass(frozen=True)
class BillLineItemMatch:
    description: str
    amount: Decimal
    original_text: str
    candidate_confidence: float


@dataclass(frozen=True)
class BillPageExtraction:
    amounts: tuple[BillAmountMatch, ...]
    line_items: tuple[BillLineItemMatch, ...]
    ambiguous_fields: tuple[EvidenceField, ...]
    has_table_header: bool
    table_numeric_columns: int


@dataclass(frozen=True)
class _MoneyToken:
    amount: Decimal
    raw_start: int
    start: int
    end: int
    currency: bool
    digits: int
    grouped: bool


_MONEY_PATTERN = re.compile(
    r"(?<![\w./-])(?P<currency>₹|Rs\.?|INR)?\s*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{2})*,\d{3}|\d+)"
    r"(?:\.\d{1,2})?)(?![\w./-]|\s*%)",
    re.IGNORECASE,
)
_IDENTIFIER_ROW = re.compile(
    r"(?i)^\s*(?:invoice|bill\s*(?:no\.?|number|#)|claim|policy|"
    r"member|reference|ref(?:erence)?|phone|mobile|contact|"
    r"gstin|registration|patient\s*id|uhid|mrn|ipd|opd|"
    r"pin\s*code|postal\s*code|dob|date\s+of\s+birth|age|"
    r"admission\s+date|discharge\s+date|bill\s+date)\b"
)
_DATE_OR_PHONE = re.compile(
    r"(?i)\b\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\b"
)
_ROW_HEADER = re.compile(
    r"(?i)(?:description|particulars|services?|procedures?|items?|"
    r"details?).*(?:amount|charges?|total|value)|"
    r"(?:amount|charges?|total|value).*(?:description|particulars|"
    r"services?|procedures?|items?|details?)"
)
_IDENTIFIER_FRAGMENT = re.compile(
    r"(?i)^\s*(?:[A-Z]{2,8}[-/]?\d{3,}|"
    r"(?=[A-Z0-9/-]{8,}\s)(?=[A-Z0-9/-]*\d)[A-Z0-9/-]{8,})\s+"
)
_CHARGE_CONTEXT = re.compile(
    r"(?i)\b(?:charge|charges|fee|fees|cost|room|ward|icu|medicine|"
    r"medication|drug|pharmacy|consultation|procedure|investigation|"
    r"laboratory|lab|diagnostic|nursing|doctor|surgeon|surgery|bed|"
    r"oxygen|therapy|treatment|service|consumable|implant|equipment)\b"
)

_LABELS: tuple[tuple[EvidenceField, re.Pattern[str]], ...] = (
    (
        EvidenceField.BILL_SUBTOTAL,
        re.compile(
            r"(?i)\b(?:sub[\s-]*total|total\s+before\s+(?:tax|discount))\b"
        ),
    ),
    (
        EvidenceField.BILL_DISCOUNT,
        re.compile(r"(?i)\b(?:discount|rebate|concession)\b"),
    ),
    (
        EvidenceField.BILL_TAX,
        re.compile(r"(?i)\b(?:gst|cgst|sgst|igst|cess|tax(?:es)?)\b"),
    ),
    (
        EvidenceField.BILL_ADVANCE,
        re.compile(
            r"(?i)\b(?:advance(?:\s+paid)?|deposit(?:\s+paid)?|"
            r"amount\s+paid|prepayment)\b"
        ),
    ),
    (
        EvidenceField.TOTAL_BILLED,
        re.compile(
            r"(?i)\b(?:grand\s+total|total\s+(?:billed|payable|amount|due)|"
            r"net\s+(?:payable|amount)|amount\s+(?:payable|due|billed)|"
            r"balance\s+due|final\s+amount)\b|"
            r"^\s*total(?=\s*(?::|-|\d|₹|Rs\.?|INR))"
        ),
    ),
)


def extract_bill_page(
    text: str,
    layout: list[OCRTextLine] | None = None,
    *,
    table_context: bool = False,
    table_numeric_columns: int = 1,
) -> BillPageExtraction:
    rows = _document_rows(text, layout or [])
    header_columns = _table_header_columns(rows)
    if header_columns:
        table_numeric_columns = header_columns
    has_table_header = table_context or any(
        _ROW_HEADER.search(row) for row in rows
    )
    amounts: list[BillAmountMatch] = []
    line_items: list[BillLineItemMatch] = []
    ambiguous: set[EvidenceField] = set()

    for row in rows:
        normalized_row = _correct_ocr_label(row)
        row_labels = _labels_in_row(normalized_row)
        row_money_corrected = _money_tokens(_correct_ocr_amounts(row))
        if row_labels:
            for label_index, (field, label_match) in enumerate(row_labels):
                next_start = (
                    row_labels[label_index + 1][1].start()
                    if label_index + 1 < len(row_labels)
                    else len(row)
                )
                segment = row[label_match.end() : next_start]
                tokens = _money_tokens(_correct_ocr_amounts(segment))
                if len(tokens) != 1:
                    if tokens or field is EvidenceField.TOTAL_BILLED:
                        ambiguous.add(field)
                    continue
                token = tokens[0]
                original_amount = segment[token.raw_start : token.end].strip()
                amount_confidence = _amount_confidence(
                    field,
                    token,
                    has_table_header,
                )
                amounts.append(
                    BillAmountMatch(
                        field=field,
                        amount=token.amount,
                        original_text=original_amount or segment.strip(),
                        supporting_text=row.strip(),
                        candidate_confidence=amount_confidence,
                    )
                )
            continue

        if _is_identifier_or_date_row(row):
            continue
        if not row_money_corrected:
            continue
        token = row_money_corrected[-1]
        description_end = token.raw_start
        if (
            has_table_header
            and len(row_money_corrected) >= table_numeric_columns
        ):
            description_end = row_money_corrected[
                -table_numeric_columns
            ].raw_start
        description = row[:description_end].strip(" \t:|-")
        if not description or not re.search(r"[A-Za-z]", description):
            continue
        if _IDENTIFIER_FRAGMENT.match(description):
            continue
        if (
            token.digits > 7
            and not token.currency
            and not token.grouped
            and not has_table_header
        ):
            continue
        has_currency = token.currency or _has_currency_suffix(
            row,
            token.end,
        )
        financial_context = bool(_CHARGE_CONTEXT.search(description))
        if not has_table_header and not has_currency and not financial_context:
            continue
        if len(row_money_corrected) > 1 and not has_table_header:
            continue
        confidence = (
            0.87
            if has_table_header
            else 0.82
            if has_currency
            else 0.74
        )
        line_items.append(
            BillLineItemMatch(
                description=description,
                amount=token.amount,
                original_text=row.strip(),
                candidate_confidence=confidence,
            )
        )

    return BillPageExtraction(
        amounts=tuple(amounts),
        line_items=tuple(line_items),
        ambiguous_fields=tuple(sorted(ambiguous, key=lambda field: field.value)),
        has_table_header=has_table_header,
        table_numeric_columns=table_numeric_columns,
    )


def _labels_in_row(
    row: str,
) -> list[tuple[EvidenceField, re.Match[str]]]:
    matches = [
        (field, match)
        for field, pattern in _LABELS
        for match in pattern.finditer(row)
    ]
    matches.sort(key=lambda item: (item[1].start(), item[1].end()))
    selected: list[tuple[EvidenceField, re.Match[str]]] = []
    for field, match in matches:
        if any(
            existing.start() <= match.start() < existing.end()
            for _, existing in selected
        ):
            continue
        selected.append((field, match))
    return selected


def _money_tokens(text: str) -> list[_MoneyToken]:
    tokens: list[_MoneyToken] = []
    for match in _MONEY_PATTERN.finditer(text):
        raw = match.group("amount")
        try:
            amount = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        currency = bool(match.group("currency")) or _has_currency_suffix(
            text,
            match.end(),
        )
        tokens.append(
            _MoneyToken(
                amount=amount,
                raw_start=match.start(),
                start=match.start("amount"),
                end=match.end("amount"),
                currency=currency,
                digits=sum(character.isdigit() for character in raw),
                grouped="," in raw,
            )
        )
    return tokens


def _correct_ocr_amounts(text: str) -> str:
    return re.sub(
        r"(?<=[\d,])[Oo](?=[\d,])",
        "0",
        text,
    )


def _correct_ocr_label(text: str) -> str:
    normalized = text.casefold()
    normalized = re.sub(r"\bt[0o]ta[l1]\b", "total", normalized)
    normalized = re.sub(r"\bsub[\s-]*t[0o]ta[l1]\b", "subtotal", normalized)
    return re.sub(r"\bpayab[l1]e\b", "payable", normalized)


def _has_currency_suffix(text: str, position: int) -> bool:
    return bool(re.match(r"\s*(?:INR|Rs\.?)\b", text[position:], re.IGNORECASE))


def _is_identifier_or_date_row(row: str) -> bool:
    if _IDENTIFIER_ROW.search(row) or _DATE_OR_PHONE.search(row):
        return True
    if re.search(
        r"(?i)\b(?:invoice|claim|policy|member|phone|mobile|reference|"
        r"gstin|uhid|mrn)\b",
        row,
    ):
        return True
    return False


def _amount_confidence(
    field: EvidenceField,
    token: _MoneyToken,
    has_table_header: bool,
) -> float:
    if field is EvidenceField.TOTAL_BILLED:
        score = 0.94
    else:
        score = 0.88
    if token.currency:
        score = min(0.99, score + 0.03)
    if has_table_header:
        score = min(0.99, score + 0.02)
    return score


def _document_rows(
    text: str,
    layout: list[OCRTextLine],
) -> list[str]:
    text_rows = [line.strip() for line in text.splitlines() if line.strip()]
    layout_rows = _group_layout_rows(layout)
    if not layout_rows:
        return text_rows
    text_characters = sum(
        character.isalnum() for row in text_rows for character in row
    )
    layout_characters = sum(
        character.isalnum() for row in layout_rows for character in row
    )
    if not text_characters or layout_characters / text_characters < 0.55:
        return text_rows
    return layout_rows


def _table_header_columns(rows: list[str]) -> int:
    for row in rows:
        if not _ROW_HEADER.search(row):
            continue
        columns = re.findall(
            r"(?i)\b(?:qty|quantity|rate|unit\s+price|amount|charges?|"
            r"total|value)\b",
            row,
        )
        return max(1, len(columns))
    return 0


def _group_layout_rows(layout: list[OCRTextLine]) -> list[str]:
    ordered = sorted(layout, key=lambda line: ((line.y0 + line.y1) / 2, line.x0))
    if not ordered:
        return []
    heights = sorted(
        max(1.0, line.y1 - line.y0)
        for line in ordered
        if line.y1 > line.y0
    )
    typical_height = heights[len(heights) // 2] if heights else 10.0
    groups: list[list[OCRTextLine]] = []
    for line in ordered:
        center = (line.y0 + line.y1) / 2
        if groups:
            previous_centers = [
                (item.y0 + item.y1) / 2 for item in groups[-1]
            ]
            previous_center = sum(previous_centers) / len(previous_centers)
            tolerance = max(
                typical_height * 0.55,
                max(1.0, line.y1 - line.y0) * 0.45,
            )
            if abs(center - previous_center) <= tolerance:
                groups[-1].append(line)
                continue
        groups.append([line])
    return [
        " ".join(
            line.text.strip()
            for line in sorted(group, key=lambda item: item.x0)
        )
        for group in groups
        if any(line.text.strip() for line in group)
    ]
