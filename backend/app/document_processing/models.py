from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExtractionMethod(str, Enum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"


class PageDocumentType(str, Enum):
    BILL = "bill"
    DISCHARGE_SUMMARY = "discharge_summary"
    PRESCRIPTION = "prescription"
    ID = "id"
    OTHER = "other"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PageClassification(StrictModel):
    source_filename: str
    page_number: int = Field(ge=1)
    document_type: PageDocumentType
    classification_confidence: float = Field(ge=0.0, le=1.0)
    extraction_method: ExtractionMethod
    extraction_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    uncertain: bool
    review_reason: str | None = None


class OCRResult(StrictModel):
    text: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    layout: list[OCRTextLine] = Field(default_factory=list)


class OCRTextLine(StrictModel):
    text: str
    x0: float = Field(ge=0.0)
    y0: float = Field(ge=0.0)
    x1: float = Field(ge=0.0)
    y1: float = Field(ge=0.0)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_bounds(self) -> OCRTextLine:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("Text-line bounds must be ordered")
        return self


class PageProcessingResult(StrictModel):
    page_number: int = Field(ge=1)
    text: str | None
    extraction_method: ExtractionMethod
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    error: str | None = None
    source_filename: str | None = None
    document_type: PageDocumentType = PageDocumentType.OTHER
    classification_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    classification_uncertain: bool = False
    classification_review_reason: str | None = None
    layout: list[OCRTextLine] = Field(default_factory=list)

    def classification(self, fallback_filename: str) -> PageClassification:
        return PageClassification(
            source_filename=self.source_filename or fallback_filename,
            page_number=self.page_number,
            document_type=self.document_type,
            classification_confidence=self.classification_confidence,
            extraction_method=self.extraction_method,
            extraction_confidence=self.confidence,
            uncertain=self.classification_uncertain,
            review_reason=self.classification_review_reason,
        )


class DocumentProcessingResult(StrictModel):
    filename: str
    pages: list[PageProcessingResult]
    error: str | None = None


class ClaimProcessingResult(StrictModel):
    claim_id: str
    documents: list[DocumentProcessingResult]
