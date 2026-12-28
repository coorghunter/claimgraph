from collections import defaultdict
from decimal import Decimal
import re

from app.document_processing.models import (
    ClaimProcessingResult,
    ExtractionMethod,
    OCRTextLine,
    PageDocumentType,
)
from app.document_processing.processor import DocumentProcessor
from app.evidence.bill_extractor import extract_bill_page
from app.evidence.extractors import (
    extract_admission_dates,
    extract_diagnoses,
    extract_discharge_dates,
    extract_doctor_names,
    extract_hospital_names,
    extract_invoice_numbers,
    extract_patient_ages,
    extract_patient_names,
    extract_policy_numbers,
    extract_policy_products,
)
from app.evidence.models import (
    BillLineItemEvidence,
    EvidenceCandidate,
    EvidenceExtractionResult,
    EvidenceField,
    FinancialValidation,
)


class EvidenceExtractor:
    def extract(
        self,
        claim_result: ClaimProcessingResult,
    ) -> EvidenceExtractionResult:
        candidates: dict[EvidenceField, list[EvidenceCandidate]] = defaultdict(
            list
        )
        line_items: list[BillLineItemEvidence] = []
        bill_review_reasons: list[str] = []
        bill_page_found = False
        monetary_context = re.compile(
            r"(?i)(?:₹|INR|Rs\.?|\b(?:total|subtotal|discount|tax|"
            r"advance|deposit|payable|amount\s+due)\b)"
        )

        for document in claim_result.documents:
            table_context = False
            table_numeric_columns = 1
            for page in document.pages:
                if page.text is None:
                    if page.document_type is PageDocumentType.BILL:
                        bill_page_found = True
                        bill_review_reasons.append(
                            f"Bill text could not be extracted from "
                            f"{document.filename} page {page.page_number}."
                        )
                    continue
                classified_page = page
                if page.document_type is PageDocumentType.OTHER:
                    classified_page = DocumentProcessor._classify_page(
                        page,
                        document.filename,
                    )
                is_bill = (
                    classified_page.document_type is PageDocumentType.BILL
                )
                if is_bill:
                    bill_page_found = True
                elif (
                    classified_page.classification_uncertain
                    and monetary_context.search(page.text)
                ):
                    bill_review_reasons.append(
                        f"Monetary text on {document.filename} page "
                        f"{page.page_number} could not be confidently "
                        "classified as a hospital bill."
                    )

                self._extract_scalar_candidates(
                    page.text,
                    document.filename,
                    page.page_number,
                    page.extraction_method,
                    page.confidence,
                    page.layout,
                    candidates,
                )
                if not is_bill:
                    continue
                extracted_bill = extract_bill_page(
                    page.text,
                    page.layout,
                    table_context=table_context,
                    table_numeric_columns=table_numeric_columns,
                )
                table_context = extracted_bill.has_table_header
                table_numeric_columns = (
                    extracted_bill.table_numeric_columns
                )
                for field in extracted_bill.ambiguous_fields:
                    bill_review_reasons.append(
                        f"Monetary evidence for {field.value} is ambiguous "
                        f"on {document.filename} page {page.page_number}."
                    )
                for amount in extracted_bill.amounts:
                    candidate_confidence = _candidate_confidence(
                        amount.candidate_confidence,
                        classified_page.classification_confidence,
                        page.confidence,
                    )
                    candidates[amount.field].append(
                        EvidenceCandidate(
                            field_name=amount.field,
                            extracted_value=str(amount.amount),
                            normalized_value=str(amount.amount),
                            original_text=amount.original_text,
                            supporting_text=amount.supporting_text,
                            source_filename=document.filename,
                            page_number=page.page_number,
                            extraction_method=page.extraction_method,
                            confidence=page.confidence,
                            candidate_confidence=candidate_confidence,
                        )
                    )
                line_items.extend(
                    BillLineItemEvidence(
                        description=item.description,
                        amount=item.amount,
                        original_text=item.original_text,
                        supporting_text=item.original_text,
                        source_filename=document.filename,
                        page_number=page.page_number,
                        extraction_method=page.extraction_method,
                        confidence=page.confidence,
                        candidate_confidence=_candidate_confidence(
                            item.candidate_confidence,
                            classified_page.classification_confidence,
                            page.confidence,
                        ),
                    )
                    for item in extracted_bill.line_items
                )

        fields = {
            EvidenceField.PATIENT_NAME: candidates[EvidenceField.PATIENT_NAME],
            EvidenceField.PATIENT_AGE: candidates[EvidenceField.PATIENT_AGE],
            EvidenceField.HOSPITAL_NAME: candidates[EvidenceField.HOSPITAL_NAME],
            EvidenceField.ADMISSION_DATE: candidates[
                EvidenceField.ADMISSION_DATE
            ],
            EvidenceField.DISCHARGE_DATE: candidates[
                EvidenceField.DISCHARGE_DATE
            ],
            EvidenceField.DIAGNOSIS: candidates[EvidenceField.DIAGNOSIS],
            EvidenceField.DOCTOR_NAME: candidates[EvidenceField.DOCTOR_NAME],
            EvidenceField.TOTAL_BILLED: candidates[EvidenceField.TOTAL_BILLED],
            EvidenceField.BILL_SUBTOTAL: candidates[
                EvidenceField.BILL_SUBTOTAL
            ],
            EvidenceField.BILL_DISCOUNT: candidates[
                EvidenceField.BILL_DISCOUNT
            ],
            EvidenceField.BILL_TAX: candidates[EvidenceField.BILL_TAX],
            EvidenceField.BILL_ADVANCE: candidates[
                EvidenceField.BILL_ADVANCE
            ],
            EvidenceField.INVOICE_NUMBER: candidates[
                EvidenceField.INVOICE_NUMBER
            ],
            EvidenceField.POLICY_NUMBER: candidates[
                EvidenceField.POLICY_NUMBER
            ],
            EvidenceField.POLICY_PRODUCT: candidates[
                EvidenceField.POLICY_PRODUCT
            ],
        }
        conflicts = [
            field
            for field, values in fields.items()
            if field not in {
                EvidenceField.BILL_DISCOUNT,
                EvidenceField.BILL_TAX,
                EvidenceField.BILL_ADVANCE,
            }
            if len({_comparison_value(item) for item in values}) > 1
        ]
        totals = fields[EvidenceField.TOTAL_BILLED]
        unique_totals = {item.extracted_value for item in totals}
        if len(unique_totals) > 1:
            bill_review_reasons.append(
                "Conflicting final billed-total candidates were found; "
                "no amount was selected."
            )
        elif not totals and bill_page_found:
            bill_review_reasons.append(
                "No unambiguous final billed total could be established "
                "from the hospital-bill pages."
            )
        elif not totals:
            bill_review_reasons.append(
                "No confidently classified hospital-bill page or final "
                "billed total was available for verification."
            )
        elif totals and max(
            item.candidate_confidence or 0.0 for item in totals
        ) < 0.72:
            bill_review_reasons.append(
                "Final billed-total evidence confidence is below the "
                "automatic verification threshold."
            )

        validations = self._validate_financials(
            line_items,
            totals,
            fields[EvidenceField.BILL_SUBTOTAL],
            fields[EvidenceField.BILL_DISCOUNT],
            fields[EvidenceField.BILL_TAX],
            fields[EvidenceField.BILL_ADVANCE],
        )
        if any(validation.has_discrepancy for validation in validations):
            bill_review_reasons.append(
                "Hospital-bill line items or adjustments do not reconcile "
                "with the stated totals."
            )
        bill_review_reasons = list(dict.fromkeys(bill_review_reasons))

        return EvidenceExtractionResult(
            claim_id=claim_result.claim_id,
            patient_names=_nullable(fields[EvidenceField.PATIENT_NAME]),
            patient_ages=_nullable(fields[EvidenceField.PATIENT_AGE]),
            hospital_names=_nullable(fields[EvidenceField.HOSPITAL_NAME]),
            admission_dates=_nullable(fields[EvidenceField.ADMISSION_DATE]),
            discharge_dates=_nullable(fields[EvidenceField.DISCHARGE_DATE]),
            diagnoses=_nullable(fields[EvidenceField.DIAGNOSIS]),
            doctor_names=_nullable(fields[EvidenceField.DOCTOR_NAME]),
            bill_line_items=_nullable(line_items),
            total_billed=_nullable(fields[EvidenceField.TOTAL_BILLED]),
            invoice_numbers=_nullable(fields[EvidenceField.INVOICE_NUMBER]),
            conflicting_fields=conflicts,
            financial_validations=validations,
            policy_products=_nullable(fields[EvidenceField.POLICY_PRODUCT]),
            bill_subtotals=_nullable(fields[EvidenceField.BILL_SUBTOTAL]),
            bill_discounts=_nullable(fields[EvidenceField.BILL_DISCOUNT]),
            bill_taxes=_nullable(fields[EvidenceField.BILL_TAX]),
            bill_advances=_nullable(fields[EvidenceField.BILL_ADVANCE]),
            bill_review_required=bool(bill_review_reasons),
            bill_review_reasons=bill_review_reasons,
            bill_amount_confidence=(
                min(
                    item.candidate_confidence or 0.0
                    for item in totals
                )
                if len(unique_totals) == 1
                else None
            ),
            policy_numbers=_nullable(fields[EvidenceField.POLICY_NUMBER]),
        )

    @staticmethod
    def _extract_scalar_candidates(
        text: str,
        filename: str,
        page_number: int,
        method: ExtractionMethod,
        confidence: float | None,
        layout: list[OCRTextLine],
        candidates: dict[EvidenceField, list[EvidenceCandidate]],
    ) -> None:
        extractors = (
            (EvidenceField.PATIENT_NAME, extract_patient_names),
            (EvidenceField.PATIENT_AGE, extract_patient_ages),
            (EvidenceField.HOSPITAL_NAME, extract_hospital_names),
            (EvidenceField.ADMISSION_DATE, extract_admission_dates),
            (EvidenceField.DISCHARGE_DATE, extract_discharge_dates),
            (EvidenceField.DIAGNOSIS, extract_diagnoses),
            (EvidenceField.DOCTOR_NAME, extract_doctor_names),
            (EvidenceField.INVOICE_NUMBER, extract_invoice_numbers),
            (EvidenceField.POLICY_NUMBER, extract_policy_numbers),
            (EvidenceField.POLICY_PRODUCT, extract_policy_products),
        )
        for field, extractor in extractors:
            matches = (
                extract_policy_numbers(text, layout)
                if field is EvidenceField.POLICY_NUMBER
                else extractor(text)
            )
            for normalized, original, snippet in matches:
                candidates[field].append(
                    EvidenceCandidate(
                        field_name=field,
                        extracted_value=normalized,
                        normalized_value=_normalize_text(normalized),
                        original_text=original,
                        supporting_text=snippet,
                        source_filename=filename,
                        page_number=page_number,
                        extraction_method=method,
                        confidence=confidence,
                    )
                )

    @staticmethod
    def _validate_financials(
        line_items: list[BillLineItemEvidence],
        totals: list[EvidenceCandidate],
        subtotals: list[EvidenceCandidate],
        discounts: list[EvidenceCandidate],
        taxes: list[EvidenceCandidate],
        advances: list[EvidenceCandidate],
    ) -> list[FinancialValidation]:
        validations: list[FinancialValidation] = []
        for total in totals:
            source = total.source_filename
            source_items = [
                item for item in line_items if item.source_filename == source
            ]
            line_item_sum = sum(
                (item.amount for item in source_items),
                Decimal("0"),
            )
            source_subtotals = [
                item for item in subtotals if item.source_filename == source
            ]
            source_discounts = [
                item for item in discounts if item.source_filename == source
            ]
            source_taxes = [
                item for item in taxes if item.source_filename == source
            ]
            source_advances = [
                item for item in advances if item.source_filename == source
            ]
            total_amount = Decimal(total.extracted_value)
            if source_subtotals:
                subtotal_amounts = {
                    Decimal(item.extracted_value) for item in source_subtotals
                }
                if len(subtotal_amounts) != 1:
                    continue
                subtotal = next(iter(subtotal_amounts))
                if source_items:
                    validations.append(
                        _financial_validation(
                            line_item_sum,
                            subtotal,
                            source_subtotals[0],
                            "line_items_vs_subtotal",
                            line_item_sum,
                        )
                    )
                calculated_total = (
                    subtotal
                    - sum(
                        (Decimal(item.extracted_value) for item in source_discounts),
                        Decimal("0"),
                    )
                    + sum(
                        (Decimal(item.extracted_value) for item in source_taxes),
                        Decimal("0"),
                    )
                    - sum(
                        (Decimal(item.extracted_value) for item in source_advances),
                        Decimal("0"),
                    )
                )
                if source_discounts or source_taxes or source_advances:
                    validations.append(
                        _financial_validation(
                            line_item_sum,
                            total_amount,
                            total,
                            "components_vs_final_total",
                            calculated_total,
                        )
                    )
            elif source_items or source_discounts or source_taxes or source_advances:
                calculated_total = (
                    line_item_sum
                    - sum(
                        (Decimal(item.extracted_value) for item in source_discounts),
                        Decimal("0"),
                    )
                    + sum(
                        (Decimal(item.extracted_value) for item in source_taxes),
                        Decimal("0"),
                    )
                    - sum(
                        (Decimal(item.extracted_value) for item in source_advances),
                        Decimal("0"),
                    )
                )
                validations.append(
                    _financial_validation(
                        line_item_sum,
                        total_amount,
                        total,
                        "line_items_and_adjustments_vs_final_total",
                        calculated_total,
                    )
                )
        return validations


def _financial_validation(
    line_item_sum: Decimal,
    total_amount: Decimal,
    source: EvidenceCandidate,
    basis: str,
    calculated_total: Decimal,
) -> FinancialValidation:
    difference = calculated_total - total_amount
    return FinancialValidation(
        line_item_sum=line_item_sum,
        total_billed=total_amount,
        difference=difference,
        has_discrepancy=abs(difference) > Decimal("0.01"),
        total_source_filename=source.source_filename,
        total_page_number=source.page_number,
        reconciliation_basis=basis,
        calculated_total=calculated_total,
    )


def _candidate_confidence(
    amount_confidence: float,
    classification_confidence: float,
    extraction_confidence: float | None,
) -> float:
    confidence = min(amount_confidence, max(0.0, classification_confidence))
    if extraction_confidence is not None:
        confidence = min(confidence, extraction_confidence)
    return round(confidence, 3)


def _comparison_value(candidate: EvidenceCandidate) -> str:
    if candidate.field_name in {
        EvidenceField.PATIENT_NAME,
        EvidenceField.HOSPITAL_NAME,
        EvidenceField.DIAGNOSIS,
        EvidenceField.DOCTOR_NAME,
        EvidenceField.INVOICE_NUMBER,
        EvidenceField.POLICY_NUMBER,
    }:
        return candidate.normalized_value
    return candidate.extracted_value


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _nullable(values: list[object]) -> list[object] | None:
    return values or None
