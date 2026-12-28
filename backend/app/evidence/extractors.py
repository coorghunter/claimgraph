from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from statistics import median
from typing import TYPE_CHECKING, Callable

from app.policy_products import (
    extract_policy_product_mentions,
    policy_product_name,
)
from app.evidence.models import EvidenceField

if TYPE_CHECKING:
    from app.document_processing.models import OCRTextLine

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


def extract_policy_numbers(
    text: str,
    layout: list[OCRTextLine] | None = None,
) -> list[ScalarMatch]:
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
    if layout:
        has_layout_policy_label, layout_matches = (
            _extract_policy_numbers_from_layout(layout)
        )
        if has_layout_policy_label:
            return layout_matches
    return matches


def _extract_policy_numbers_from_layout(
    layout: list[OCRTextLine],
) -> tuple[bool, list[ScalarMatch]]:
    lines = [
        (index, line)
        for index, line in enumerate(layout)
        if line.text.strip()
    ]
    if not lines:
        return False, []
    heights = [
        max(1.0, line.y1 - line.y0)
        for _, line in lines
        if line.y1 > line.y0
    ]
    typical_height = median(heights) if heights else 1.0
    policy_labels: list[
        tuple[str, tuple[float, float, float, float], str]
    ] = []
    other_labels: list[
        tuple[int, tuple[float, float, float, float]]
    ] = []
    label_indices: set[int] = set()
    policy_component_indices: set[int] = set()

    for index, line in lines:
        text_value = line.text.strip()
        label = _POLICY_NUMBER_LABEL.match(text_value)
        if label is not None:
            policy_labels.append(
                (
                    text_value,
                    _line_box(line),
                    text_value[label.end():].strip(),
                )
            )
            label_indices.add(index)
            policy_component_indices.add(index)
            continue
        if not _POLICY_LABEL_ONLY.fullmatch(text_value):
            if _is_non_policy_layout_label(text_value):
                other_labels.append((index, _line_box(line)))
                label_indices.add(index)
            continue

        suffix_options: list[
            tuple[float, int, OCRTextLine, re.Match[str]]
        ] = []
        for suffix_index, suffix_line in lines:
            if suffix_index == index:
                continue
            suffix = _POLICY_SPLIT_SUFFIX.match(suffix_line.text.strip())
            if suffix is None:
                continue
            distance = _layout_distance(
                _line_box(line),
                _line_box(suffix_line),
                typical_height,
            )
            if distance is not None:
                suffix_options.append(
                    (distance, suffix_index, suffix_line, suffix)
                )
        if not suffix_options:
            policy_labels.append(
                (text_value, _line_box(line), "")
            )
            label_indices.add(index)
            policy_component_indices.add(index)
            continue
        _, suffix_index, suffix_line, suffix = min(
            suffix_options,
            key=lambda item: item[0],
        )
        policy_labels.append(
            (
                " ".join((text_value, suffix_line.text.strip())),
                _union_boxes(_line_box(line), _line_box(suffix_line)),
                suffix.group(1).strip(),
            )
        )
        label_indices.update((index, suffix_index))
        policy_component_indices.update((index, suffix_index))

    if not policy_labels:
        return False, []
    policy_labels.sort(key=lambda item: (item[1][1], item[1][0]))

    other_labels = [
        (index, box)
        for index, box in other_labels
        if index not in policy_component_indices
    ]
    field_labels = [
        (box, True, label_index)
        for label_index, (_, box, _) in enumerate(policy_labels)
    ]
    field_labels.extend(
        (box, False, -1) for _, box in other_labels
    )

    direct_matches: dict[int, ScalarMatch] = {}
    unresolved_labels: set[int] = set()
    for label_index, (support, _, inline_value) in enumerate(policy_labels):
        value = _policy_number_value(inline_value)
        if value is None:
            unresolved_labels.add(label_index)
            continue
        direct_matches[label_index] = (value, value, support)

    value_candidates: list[
        tuple[str, str, tuple[float, float, float, float]]
    ] = []
    usable_lines = [
        (index, line)
        for index, line in lines
        if index not in label_indices
        and not _is_non_policy_layout_label(line.text.strip())
    ]
    split_value_indices: set[int] = set()
    for prefix_index, prefix_line in usable_lines:
        prefix = prefix_line.text.strip()
        if re.fullmatch(r"[A-Za-z]{2,}", prefix) is None:
            continue
        for number_index, number_line in usable_lines:
            if number_index == prefix_index:
                continue
            number_text = number_line.text.strip()
            if re.match(r"^\d", number_text) is None:
                continue
            distance = _layout_distance(
                _line_box(prefix_line),
                _line_box(number_line),
                typical_height,
            )
            if distance is None or distance > 4.0:
                continue
            value = _policy_number_value(f"{prefix} {number_text}")
            if value is None:
                continue
            value_candidates.append(
                (
                    value,
                    f"{prefix} {number_text}",
                    _union_boxes(
                        _line_box(prefix_line),
                        _line_box(number_line),
                    ),
                )
            )
            split_value_indices.update((prefix_index, number_index))

    for index, line in usable_lines:
        if index in split_value_indices:
            continue
        value = _policy_number_value(line.text.strip())
        if value is not None:
            value_candidates.append(
                (value, line.text.strip(), _line_box(line))
            )

    associated: dict[int, list[tuple[str, str]]] = {
        label_index: [] for label_index in unresolved_labels
    }
    for value, original, box in value_candidates:
        label_index = _nearest_layout_field_label(
            box,
            field_labels,
            typical_height,
        )
        if label_index is None or label_index not in unresolved_labels:
            continue
        associated[label_index].append((value, original))

    matches: list[ScalarMatch] = []
    for label_index, (support, _, inline_value) in enumerate(policy_labels):
        if label_index in direct_matches:
            matches.append(direct_matches[label_index])
            continue
        for candidate_value, original in associated[label_index]:
            if inline_value and candidate_value.casefold().startswith(
                inline_value.casefold()
            ):
                value = candidate_value
            else:
                value = _policy_number_value(
                    " ".join(
                        part
                        for part in (inline_value, candidate_value)
                        if part
                    )
                )
            if value is not None:
                matches.append(
                    (value, value, f"{support} {original}".strip())
                )

    deduplicated: list[ScalarMatch] = []
    seen: set[str] = set()
    for match in matches:
        key = match[0].casefold()
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(match)
    return True, deduplicated


def _is_non_policy_layout_label(text: str) -> bool:
    stripped = text.strip()
    if (
        _POLICY_NUMBER_LABEL.match(stripped)
        or _POLICY_LABEL_ONLY.fullmatch(stripped)
    ):
        return False
    if re.match(r"^\s*[A-Za-z][A-Za-z0-9 /._-]{0,40}\s*[:：]", stripped):
        return True
    return bool(
        _NON_POLICY_ID_LABEL.match(stripped)
        or re.match(
            r"(?i)^\s*(?:dob|date(?:\s+of\s+\w+)*|"
            r"(?:admission|discharge)\s+date)\b",
            stripped,
        )
        or re.fullmatch(
            r"(?i)\s*[A-Za-z][A-Za-z /.-]{0,40}\s*"
            r"(?:id|no\.?|number|date)\s*",
            stripped,
        )
    )


def _nearest_layout_field_label(
    value_box: tuple[float, float, float, float],
    labels: list[
        tuple[tuple[float, float, float, float], bool, int]
    ],
    typical_height: float,
) -> int | None:
    same_row = [
        (box, is_policy, index)
        for box, is_policy, index in labels
        if _same_layout_row(value_box, box, typical_height)
    ]
    if same_row:
        value_center = (value_box[0] + value_box[2]) / 2
        preceding = [
            item
            for item in same_row
            if (item[0][0] + item[0][2]) / 2 <= value_center
        ]
        choices = preceding or same_row
        nearest = min(
            choices,
            key=lambda item: abs(
                value_center - (item[0][0] + item[0][2]) / 2
            ),
        )
        return nearest[2] if nearest[1] else None

    related = [
        (distance, is_policy, index, box)
        for box, is_policy, index in labels
        if (distance := _layout_distance(
            box,
            value_box,
            typical_height,
        )) is not None
    ]
    if not related:
        return None
    value_center_y = (value_box[1] + value_box[3]) / 2
    above = [
        item
        for item in related
        if (item[3][1] + item[3][3]) / 2 <= value_center_y
    ]
    choices = above or related
    distance, is_policy, index, _ = min(
        choices,
        key=lambda item: item[0],
    )
    tied = [
        item
        for item in choices
        if abs(item[0] - distance) < 0.25
    ]
    if len(tied) > 1 or not is_policy:
        return None
    return index


def _same_layout_row(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    typical_height: float,
) -> bool:
    first_center = (first[1] + first[3]) / 2
    second_center = (second[1] + second[3]) / 2
    return abs(first_center - second_center) <= typical_height * 0.65


def _layout_distance(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    typical_height: float,
) -> float | None:
    scale = max(1.0, typical_height)
    first_center_y = (first[1] + first[3]) / 2
    second_center_y = (second[1] + second[3]) / 2
    vertical_delta = abs(first_center_y - second_center_y)
    horizontal_gap = max(
        0.0,
        first[0] - second[2],
        second[0] - first[2],
    )
    if vertical_delta <= scale * 0.65:
        return horizontal_gap / scale + vertical_delta / (scale * 4)

    vertical_gap = max(
        0.0,
        first[1] - second[3],
        second[1] - first[3],
    )
    horizontal_overlap = max(
        0.0,
        min(first[2], second[2]) - max(first[0], second[0]),
    )
    center_delta_x = abs(
        (first[0] + first[2]) / 2 - (second[0] + second[2]) / 2
    )
    if (
        vertical_gap <= scale * 2.5
        and (horizontal_overlap > 0 or center_delta_x <= scale * 0.75)
    ):
        return 2.0 + vertical_gap / scale + center_delta_x / scale
    return None


def _line_box(
    line: OCRTextLine,
) -> tuple[float, float, float, float]:
    return line.x0, line.y0, line.x1, line.y1


def _union_boxes(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    return (
        min(first[0], second[0]),
        min(first[1], second[1]),
        max(first[2], second[2]),
        max(first[3], second[3]),
    )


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
