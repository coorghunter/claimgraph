from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from app.document_processing.models import ExtractionMethod


class EvidenceField(str, Enum):
    PATIENT_NAME = "patient_name"
    PATIENT_AGE = "patient_age"
    HOSPITAL_NAME = "hospital_name"
    ADMISSION_DATE = "admission_date"
    DISCHARGE_DATE = "discharge_date"
    DIAGNOSIS = "diagnosis"
    DOCTOR_NAME = "doctor_name"
    BILL_LINE_ITEMS = "bill_line_items"
    TOTAL_BILLED = "total_billed"
    BILL_SUBTOTAL = "bill_subtotal"
    BILL_DISCOUNT = "bill_discount"
    BILL_TAX = "bill_tax"
    BILL_ADVANCE = "bill_advance"
    INVOICE_NUMBER = "invoice_number"
    POLICY_NUMBER = "policy_number"
    POLICY_PRODUCT = "policy_product"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EvidenceCandidate(StrictModel):
    field_name: EvidenceField
    extracted_value: str
    normalized_value: str
    original_text: str
    supporting_text: str
    source_filename: str
    page_number: int = Field(ge=1)
    extraction_method: ExtractionMethod
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    candidate_confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
    )


class BillLineItemEvidence(StrictModel):
    field_name: EvidenceField = EvidenceField.BILL_LINE_ITEMS
    description: str
    amount: Decimal
    original_text: str
    supporting_text: str
    source_filename: str
    page_number: int = Field(ge=1)
    extraction_method: ExtractionMethod
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    candidate_confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
    )


class FinancialValidation(StrictModel):
    line_item_sum: Decimal
    total_billed: Decimal
    difference: Decimal
    has_discrepancy: bool
    total_source_filename: str
    total_page_number: int = Field(ge=1)
    reconciliation_basis: str = "line_items_vs_total"
    calculated_total: Decimal | None = None


class EvidenceExtractionResult(StrictModel):
    claim_id: str
    patient_names: list[EvidenceCandidate] | None
    hospital_names: list[EvidenceCandidate] | None
    admission_dates: list[EvidenceCandidate] | None
    discharge_dates: list[EvidenceCandidate] | None
    diagnoses: list[EvidenceCandidate] | None
    doctor_names: list[EvidenceCandidate] | None
    bill_line_items: list[BillLineItemEvidence] | None
    total_billed: list[EvidenceCandidate] | None
    invoice_numbers: list[EvidenceCandidate] | None
    conflicting_fields: list[EvidenceField]
    financial_validations: list[FinancialValidation]
    policy_products: list[EvidenceCandidate] | None = None
    bill_subtotals: list[EvidenceCandidate] | None = None
    bill_discounts: list[EvidenceCandidate] | None = None
    bill_taxes: list[EvidenceCandidate] | None = None
    bill_advances: list[EvidenceCandidate] | None = None
    bill_review_required: bool = False
    bill_review_reasons: list[str] = Field(default_factory=list)
    bill_amount_confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
    )
    patient_ages: list[EvidenceCandidate] | None = None
    policy_numbers: list[EvidenceCandidate] | None = None
