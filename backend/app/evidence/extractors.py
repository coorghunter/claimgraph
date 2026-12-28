import re
from datetime import datetime
from decimal import Decimal
from typing import Callable

from app.policy_products import (
    extract_policy_product_mentions,
    policy_product_name,
)
from app.evidence.models import EvidenceField

ScalarMatch = tuple[str, str, str]
LineItemMatch = tuple[str, Decimal, str]


def extract_patient_names(text: str) -> list[ScalarMatch]:
    label_pattern = re.compile(
        r"(?i)^\s*(?:patient(?:['’]s)?\s*(?:name)?|"
        r"name\s+of\s+patient)\s*[:\-]\s*"
    )
    next_label = re.compile(r"\s+(?=[A-Za-z][A-Za-z0-9'’.-]*\s*[:\-])")
    matches: list[ScalarMatch] = []
    for line in text.splitlines():
        label = label_pattern.match(line)
        if label is None:
            continue
        value = line[label.end():]
        next_field = next_label.search(value)
        original = (value[:next_field.start()] if next_field else value).strip()
        if not original:
            continue
        normalized = _normalize_patient_name(original)
        if normalized:
            matches.append(
                (normalized, original, line[:label.end()] + original)
            )
    return matches


def extract_patient_ages(text: str) -> list[ScalarMatch]:
    return _extract_labeled(
        text,
        r"(?:patient(?:['’]s)?\s+age|age\s+of\s+patient|age)",
        normalizer=_normalize_age,
    )


def _normalize_patient_name(value: str) -> str:
    cleaned = " ".join(value.split())
    cleaned = "".join(
        character if character.isalnum() else " "
        for character in cleaned
    )
    return " ".join(cleaned.split())


def extract_hospital_names(text: str) -> list[ScalarMatch]:
    matches = _extract_labeled(
        text,
        r"(?:hospital(?:\s+name)?|healthcare\s+(?:facility|provider))",
    )
    if matches:
        return matches
    return _extract_header_facility(text)


def _extract_header_facility(text: str) -> list[ScalarMatch]:
    """Pull a facility name from the header when the page is a medical
    document (discharge summary, bill, or prescription)."""
    context = re.compile(
        r"(?im)^.*(?:discharge\s+summary|final\s+bill|"
        r"medical\s+(?:bill|record)|prescription|invoice).*$"
    )
    lines = text.splitlines()
    context_lines = {index for index, line in enumerate(lines) if context.search(line)}
    if not context_lines:
        return []
    facility = re.compile(
        r"(?i)^([A-Z][A-Za-z0-9&'’.]+(?:\s+(?:Lite|Clinic|Hospital|"
        r"Medical\s+Centre|Healthcare|Diagnostics|Lab)){0,3})$"
    )
    seen: set[str] = set()
    matches: list[ScalarMatch] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or index in context_lines:
            continue
        if any(abs(index - other) <= 3 for other in context_lines):
            match = facility.match(stripped)
            if match:
                normalized = match.group(1)
                if normalized.casefold() not in seen:
                    seen.add(normalized.casefold())
                    matches.append((normalized, stripped, stripped))
    return matches


def extract_admission_dates(text: str) -> list[ScalarMatch]:
    matches = _extract_labeled(
        text,
        r"(?:admission\s+date|date\s+of\s+admission|admitted(?:\s+on)?)",
        normalizer=_normalize_date,
    )
    if matches:
        return matches
    return _extract_unlabeled_admission_dates(text)


def _extract_unlabeled_admission_dates(text: str) -> list[ScalarMatch]:
    """Recognize an admission date only when the page is an admission
    document (discharge summary or hospital bill) and an unlabeled date
    appears in an admission/discharge sequence."""
    lines = text.splitlines()
    context = re.compile(
        r"(?i)\b(?:discharge\s+summary|final\s+bill|bill\s+no|"
        r"admission)\b"
    )
    if not any(context.search(line) for line in lines):
        return []
    date_pattern = re.compile(
        r"^\s*(?P<date>\d{4}-\d{2}-\d{2}|\d{2}[/.-]\d{2}[/.-]\d{4})\s*$"
    )
    other_date_context = re.compile(
        r"(?i)\b(?:bill\s+date|collected|discharged|discharge\s+date|"
        r"prescription|dob|date\s+of\s+birth)\b"
    )
    discharge_pattern = re.compile(
        r"(?i)^\s*(?:discharged|discharge\s+date)\s*[:\-]?\s*"
        r"(?P<date>\d{4}-\d{2}-\d{2}|\d{2}[/.-]\d{2}[/.-]\d{4})\s*$"
    )
    discharge_dates = {
        _normalize_date(discharge_pattern.match(line).group("date"))
        for line in lines
        if discharge_pattern.match(line)
    }
    bare_date_positions = [
        index
        for index, line in enumerate(lines)
        if not other_date_context.search(line)
        and not discharge_pattern.match(line)
        and date_pattern.match(line.strip())
    ]
    matches: list[ScalarMatch] = []
    for index in bare_date_positions:
        stripped = lines[index].strip()
        # In an admission/discharge sequence only the first unlabeled
        # date is the admission date; later ones are discharge dates.
        if index != bare_date_positions[0]:
            continue
        match = date_pattern.match(stripped)
        normalized = _normalize_date(match.group("date"))
        if normalized is None or normalized in discharge_dates:
            continue
        if not any(
            other != index
            and (
                discharge_pattern.match(lines[other].strip())
                or other in bare_date_positions
            )
            for other in range(max(0, index - 4), min(len(lines), index + 5))
        ):
            continue
        matches.append((normalized, match.group("date"), stripped))
    return matches


def extract_discharge_dates(text: str) -> list[ScalarMatch]:
    return _extract_labeled(
        text,
        r"(?:discharge\s+date|date\s+of\s+discharge|discharged(?:\s+on)?)",
        normalizer=_normalize_date,
    )


def extract_diagnoses(text: str) -> list[ScalarMatch]:
    return _extract_labeled(
        text,
        r"(?:provisional\s+diagnosis|diagnosis)",
    )


def extract_doctor_names(text: str) -> list[ScalarMatch]:
    return _extract_labeled(
        text,
        r"(?:treating\s+doctor|doctor(?:\s+name)?|attending\s+"
        r"(?:doctor|physician)|consultant)",
    )


def extract_total_billed(text: str) -> list[ScalarMatch]:
    from app.evidence.bill_extractor import extract_bill_page

    return [
        (
            str(match.amount),
            match.original_text,
            match.supporting_text,
        )
        for match in extract_bill_page(text).amounts
        if match.field is EvidenceField.TOTAL_BILLED
    ]


def extract_invoice_numbers(text: str) -> list[ScalarMatch]:
    matches = _extract_labeled(
        text,
        r"(?:invoice(?:\s*(?:no\.?|number))?|bill(?:\s*(?:no\.?|number))?)",
    )
    cleaned: list[ScalarMatch] = []
    for normalized, original, snippet in matches:
        stripped = original.lstrip("'’`\"“”‘. ")
        if not stripped:
            continue
        cleaned.append((stripped, stripped, snippet))
    return cleaned


def extract_policy_numbers(text: str) -> list[ScalarMatch]:
    lines = text.splitlines()
    matches: list[ScalarMatch] = []
    seen: set[str] = set()
    for line_index, line in enumerate(lines):
        cells = _policy_table_cells(line)
        for cell_index, cell in enumerate(cells):
            label = _POLICY_NUMBER_LABEL.match(cell)
            if label is None:
                if not _POLICY_LABEL_ONLY.match(cell):
                    continue
                split_label = _next_policy_label_value(lines, line_index)
                if split_label is None:
                    continue
                value, supporting_lines = split_label
                normalized = value.casefold()
                if normalized in seen:
                    continue
                seen.add(normalized)
                matches.append(
                    (
                        value,
                        value,
                        " ".join(" ".join(supporting_lines).split()),
                    )
                )
                continue
            value = _policy_number_value(cell[label.end():])
            supporting_lines = [cell.strip()]
            if value is None:
                adjacent_value = _next_policy_value(
                    lines,
                    line_index,
                    cells,
                    cell_index,
                    cell[label.end():],
                )
                if adjacent_value is None:
                    continue
                value, adjacent_line = adjacent_value
                supporting_lines.append(adjacent_line.strip())
            normalized = value.casefold()
            if normalized in seen:
                continue
            seen.add(normalized)
            matches.append(
                (
                    value,
                    value,
                    " ".join(" ".join(supporting_lines).split()),
                )
            )
    return matches


_POLICY_NUMBER_LABEL = re.compile(
    r"(?i)^\s*(?:insurance\s+)?"
    r"p[o0]l[i1l]c[yv]\s*"
    r"(?:n[uü]m[b8](?:e|3)?r?|n[uü]rn[b8]e?r?|"
    r"n[o0]\.?|#|[i1l]d)(?![a-z])\s*"
    r"(?:[:：=#\-]\s*|\s{2,}|\s+)?"
)
_POLICY_LABEL_ONLY = re.compile(
    r"(?i)^\s*(?:insurance\s+)?p[o0]l[i1l]c[yv]\s*$"
)
_POLICY_SPLIT_SUFFIX = re.compile(
    r"(?i)^\s*(?:number|no\.?|num(?:ber)?|#|id)"
    r"(?![a-z])\s*(?:[:：=#\-]\s*)?(.*)$"
)
_POLICY_NUMBER_PART = re.compile(r"[A-Z0-9][A-Z0-9./-]{2,}", re.IGNORECASE)
_NON_POLICY_ID_LABEL = re.compile(
    r"(?i)^\s*(?:plan(?:\s+name)?|product(?:\s+name)?|"
    r"policy\s+type|member\s*(?:id|no\.?|number))\b"
)
def _policy_table_cells(line: str) -> list[str]:
    if "|" in line:
        return line.split("|")
    if "\t" in line:
        return line.split("\t")
    return [line]


def _policy_number_value(value: str) -> str | None:
    stripped = value.strip(" \t:：=#-")
    if not stripped or _NON_POLICY_ID_LABEL.match(stripped):
        return None
    if stripped.endswith(":") or stripped.endswith("|"):
        return None
    match = _POLICY_NUMBER_PART.match(stripped)
    if match is None:
        return None
    candidate = match.group(0).rstrip("./-")
    suffix = stripped[match.end():].strip()
    suffix_match = _POLICY_NUMBER_PART.fullmatch(suffix)
    if (
        not any(character.isdigit() for character in candidate)
        and suffix_match is not None
        and suffix[0].isdigit()
    ):
        candidate += suffix_match.group(0).rstrip("./-")
    if (
        len(candidate) < 3
        or not any(character.isdigit() for character in candidate)
    ):
        return None
    return candidate


def _next_policy_label_value(
    lines: list[str],
    line_index: int,
) -> tuple[str, list[str]] | None:
    suffix_index = line_index + 1
    while suffix_index < len(lines) and not lines[suffix_index].strip():
        suffix_index += 1
    if suffix_index >= len(lines):
        return None

    suffix_line = lines[suffix_index].strip()
    suffix = _POLICY_SPLIT_SUFFIX.match(suffix_line)
    if suffix is None:
        return None
    supporting_lines = [lines[line_index].strip(), suffix_line]
    value_result = _policy_number_from_lines(
        lines,
        suffix_index + 1,
        suffix.group(1),
    )
    if value_result is None:
        return None
    value, value_lines = value_result
    supporting_lines.extend(value_lines)
    return value, supporting_lines


def _next_policy_value(
    lines: list[str],
    line_index: int,
    cells: list[str],
    cell_index: int,
    initial_value: str,
) -> tuple[str, str] | None:
    if len(cells) > 1 and cell_index < len(cells):
        if line_index + 1 < len(lines):
            next_cells = _policy_table_cells(lines[line_index + 1])
            if cell_index < len(next_cells):
                value = _policy_number_value(
                    " ".join(
                        part
                        for part in (
                            initial_value.strip(),
                            next_cells[cell_index].strip(),
                        )
                        if part
                    )
                )
                if value is not None:
                    return value, next_cells[cell_index].strip()

    next_index = line_index + 1
    while next_index < len(lines) and not lines[next_index].strip():
        next_index += 1
    if next_index >= len(lines):
        return None

    next_line = lines[next_index].strip()
    split_label = _POLICY_SPLIT_SUFFIX.match(next_line)
    if _POLICY_LABEL_ONLY.match(lines[line_index]) and split_label is not None:
        initial_value = " ".join(
            part
            for part in (initial_value.strip(), split_label.group(1).strip())
            if part
        )
        next_index += 1
        while next_index < len(lines) and not lines[next_index].strip():
            next_index += 1
        if next_index >= len(lines):
            return None

    value_result = _policy_number_from_lines(
        lines,
        next_index,
        initial_value,
    )
    if value_result is None:
        return None
    value, value_lines = value_result
    return value, " ".join(value_lines) or initial_value.strip()


def _policy_number_from_lines(
    lines: list[str],
    start_index: int,
    initial_value: str = "",
) -> tuple[str, list[str]] | None:
    initial_value = initial_value.strip()
    initial_number = _policy_number_value(initial_value)
    if initial_number is not None:
        return initial_number, []

    first_index = start_index
    while first_index < len(lines) and not lines[first_index].strip():
        first_index += 1
    if first_index >= len(lines):
        return None

    first_line = lines[first_index].strip()
    first_value = _policy_number_value(
        " ".join(part for part in (initial_value, first_line) if part)
    )
    if first_value is not None:
        return first_value, [first_line]

    second_index = first_index + 1
    while second_index < len(lines) and not lines[second_index].strip():
        second_index += 1
    if second_index >= len(lines):
        return None

    second_line = lines[second_index].strip()
    value = _policy_number_value(
        " ".join(
            part
            for part in (initial_value, first_line, second_line)
            if part
        )
    )
    if value is None:
        return None
    return value, [first_line, second_line]


def extract_policy_products(text: str) -> list[ScalarMatch]:
    return [
        (policy_product_name(product), original, supporting_text)
        for product, original, supporting_text
        in extract_policy_product_mentions(text)
    ]


def extract_bill_line_items(text: str) -> list[LineItemMatch]:
    from app.evidence.bill_extractor import extract_bill_page

    return [
        (item.description, item.amount, item.original_text)
        for item in extract_bill_page(text).line_items
    ]


def _extract_labeled(
    text: str,
    label_pattern: str,
    normalizer: Callable[[str], str | None] | None = None,
) -> list[ScalarMatch]:
    pattern = re.compile(
        rf"(?im)^\s*(?:{label_pattern})\s*[:\-]\s*(.+?)\s*$"
    )
    matches: list[ScalarMatch] = []
    for match in pattern.finditer(text):
        original = match.group(1).strip()
        if not original:
            continue
        normalized = normalizer(original) if normalizer else original
        if normalized is None:
            continue
        matches.append(
            (
                normalized,
                original,
                match.group(0).strip(),
            )
        )
    return matches


def _normalize_date(value: str) -> str | None:
    cleaned = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", value, flags=re.I)
    cleaned = cleaned.strip()
    formats = (
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%Y-%m-%d",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d, %Y",
        "%B %d, %Y",
    )
    for date_format in formats:
        try:
            return datetime.strptime(cleaned, date_format).date().isoformat()
        except ValueError:
            continue
    return None


def _normalize_age(value: str) -> str | None:
    match = re.fullmatch(
        r"\s*(\d{1,3})(?:\s*(?:years?|yrs?)(?:\s+old)?)?\s*",
        value,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    return str(int(match.group(1)))
