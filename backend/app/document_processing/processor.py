from io import BytesIO
from pathlib import Path
import re

import pymupdf
from PIL import Image, UnidentifiedImageError

from app.dataset.models import ClaimManifest, DocumentManifest
from app.dataset.service import (
    SUPPORTED_FORMATS,
    validate_document_file,
)
from app.document_processing.models import (
    ClaimProcessingResult,
    DocumentProcessingResult,
    ExtractionMethod,
    OCRTextLine,
    PageDocumentType,
    PageProcessingResult,
)
from app.document_processing.ocr import (
    OCRAdapter,
    OCREmptyResultError,
    OCRImageError,
    OCRInitializationError,
    OCRRuntimeError,
    OCRUnavailableError,
    UnavailableOCRAdapter,
)


class DocumentLimitError(Exception):
    """Raised when a document exceeds a configured processing limit."""


class DocumentProcessor:
    _CLASSIFICATION_TERMS = {
        PageDocumentType.BILL: (
            "hospital bill",
            "final bill",
            "invoice",
            "bill number",
            "bill no",
            "total billed",
            "grand total",
            "total payable",
            "total amount",
            "net payable",
            "amount payable",
            "amount due",
            "room charges",
            "room rent",
            "nursing charges",
            "itemized charges",
        ),
        PageDocumentType.DISCHARGE_SUMMARY: (
            "discharge summary",
            "discharge date",
            "discharge advice",
            "final diagnosis",
            "hospital course",
            "patient discharged",
        ),
        PageDocumentType.PRESCRIPTION: (
            "prescription",
            "medication",
            "medicine",
            "dosage",
            "pharmacy",
            "rx",
        ),
        PageDocumentType.ID: (
            "aadhaar",
            "uidai",
            "identity card",
            "government id",
            "passport number",
            "voter id",
        ),
    }

    def __init__(
        self,
        ocr_adapter: OCRAdapter | None = None,
        max_document_size_bytes: int = 25 * 1024 * 1024,
        max_document_pages: int = 500,
        max_image_pixels: int = 40_000_000,
        allowed_document_extensions: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        if max_document_pages <= 0 or max_image_pixels <= 0:
            raise ValueError("Document processing limits must be greater than zero")
        self._max_document_size_bytes = max_document_size_bytes
        self._max_document_pages = max_document_pages
        self._max_image_pixels = max_image_pixels
        self._supported_formats = frozenset(
            extension.casefold()
            for extension in (
                tuple(SUPPORTED_FORMATS)
                if allowed_document_extensions is None
                else allowed_document_extensions
            )
        )
        if (
            max_document_size_bytes <= 0
            or not self._supported_formats
            or not self._supported_formats.issubset(SUPPORTED_FORMATS)
        ):
            raise ValueError("Invalid document processing limits or formats")
        self._ocr = ocr_adapter or UnavailableOCRAdapter()

    def process_claim(self, claim: ClaimManifest) -> ClaimProcessingResult:
        documents = [
            self._process_document(document)
            for document in claim.documents
        ]
        return ClaimProcessingResult(
            claim_id=claim.claim_id,
            documents=documents,
        )

    def _process_document(
        self,
        document: DocumentManifest,
    ) -> DocumentProcessingResult:
        try:
            document_path = validate_document_file(
                document.path,
                self._max_document_size_bytes,
                self._supported_formats,
            )
            suffix = document_path.suffix.casefold()
            if suffix == ".pdf":
                pages = self._process_pdf(document_path)
            elif suffix in {".jpg", ".jpeg"}:
                pages = self._process_image(document_path)
            else:
                return DocumentProcessingResult(
                    filename=document.filename,
                    pages=[],
                    error="UnsupportedDocumentFormatError",
                )
            pages = [
                self._classify_page(page, document.filename)
                for page in pages
            ]
        except Exception as exc:
            return DocumentProcessingResult(
                filename=document.filename,
                pages=[],
                error=type(exc).__name__,
            )

        return DocumentProcessingResult(
            filename=document.filename,
            pages=pages,
        )

    def validate_document_path(self, path: Path) -> None:
        document_path = validate_document_file(
            path,
            self._max_document_size_bytes,
            self._supported_formats,
        )
        suffix = document_path.suffix.casefold()
        if suffix == ".pdf":
            try:
                with pymupdf.open(document_path) as pdf:
                    if pdf.page_count == 0:
                        raise ValueError("PDF contains no pages")
                    if pdf.page_count > self._max_document_pages:
                        raise DocumentLimitError
            except pymupdf.FileDataError as exc:
                raise ValueError("Invalid PDF document") from exc
        elif suffix in {".jpg", ".jpeg"}:
            try:
                with Image.open(document_path) as image:
                    if image.width * image.height > self._max_image_pixels:
                        raise DocumentLimitError
                    image.verify()
            except (UnidentifiedImageError, OSError) as exc:
                raise ValueError("Invalid image document") from exc
        else:
            raise ValueError("Unsupported document format")

    @classmethod
    def _classify_page(
        cls,
        page: PageProcessingResult,
        source_filename: str,
    ) -> PageProcessingResult:
        text = (page.text or "").casefold()
        scores = {
            document_type: sum(
                len(re.findall(rf"(?<!\w){re.escape(term)}(?!\w)", text))
                for term in terms
            )
            for document_type, terms in cls._CLASSIFICATION_TERMS.items()
        }
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        document_type, score = ranked[0]
        second_score = ranked[1][1]
        meaningful_text = len(text.strip()) >= 40
        tied = score > 0 and score == second_score

        if tied:
            classified_type = PageDocumentType.OTHER
            confidence = 0.35
            uncertain = True
            reason = "Page contains conflicting document-type indicators."
        elif score == 0 and meaningful_text:
            classified_type = PageDocumentType.OTHER
            confidence = 0.85
            uncertain = False
            reason = None
        elif score == 0:
            classified_type = PageDocumentType.OTHER
            confidence = 0.2
            uncertain = True
            reason = "Insufficient text to classify this page."
        else:
            classified_type = document_type
            confidence = min(0.99, 0.65 + 0.1 * (score - 1))
            uncertain = score == 1 and len(text.strip()) < 40
            reason = (
                "Limited text supports this document classification."
                if uncertain
                else None
            )

        return page.model_copy(
            update={
                "source_filename": source_filename,
                "document_type": classified_type,
                "classification_confidence": confidence,
                "classification_uncertain": uncertain,
                "classification_review_reason": reason,
            }
        )

    def _process_pdf(self, path: Path) -> list[PageProcessingResult]:
        pages: list[PageProcessingResult] = []
        with pymupdf.open(path) as pdf:
            if pdf.page_count > self._max_document_pages:
                raise DocumentLimitError
            for page_number in range(pdf.page_count):
                try:
                    page = pdf.load_page(page_number)
                    text = page.get_text("text")
                    layout = _pdf_text_layout(page)
                    if text.strip():
                        pages.append(
                            PageProcessingResult(
                                page_number=page_number + 1,
                                text=text,
                                extraction_method=ExtractionMethod.PDF_TEXT,
                                layout=layout,
                            )
                        )
                    else:
                        pages.append(
                            self._ocr_page(
                                page,
                                page_number + 1,
                                fallback_layout=layout,
                            )
                        )
                except Exception as exc:
                    pages.append(
                        PageProcessingResult(
                            page_number=page_number + 1,
                            text=None,
                            extraction_method=ExtractionMethod.OCR,
                            error=type(exc).__name__,
                        )
                    )
        return pages

    def _process_image(self, path: Path) -> list[PageProcessingResult]:
        try:
            with Image.open(path) as image:
                if image.width * image.height > self._max_image_pixels:
                    raise DocumentLimitError
                image.verify()
            with Image.open(path) as image:
                image.load()
                image_bytes = self._image_bytes(image)
            result = self._ocr.extract(image_bytes)
            return [
                PageProcessingResult(
                    page_number=1,
                    text=result.text,
                    extraction_method=ExtractionMethod.OCR,
                    confidence=result.confidence,
                    layout=result.layout,
                )
            ]
        except (
            UnidentifiedImageError,
            OSError,
            OCREmptyResultError,
            OCRImageError,
            OCRInitializationError,
            OCRRuntimeError,
            OCRUnavailableError,
        ) as exc:
            return [
                PageProcessingResult(
                    page_number=1,
                    text=None,
                    extraction_method=ExtractionMethod.OCR,
                    error=type(exc).__name__,
                )
            ]

    def _ocr_page(
        self,
        page: pymupdf.Page,
        page_number: int,
        fallback_layout: list[OCRTextLine] | None = None,
    ) -> PageProcessingResult:
        try:
            if page.rect.width * page.rect.height > self._max_image_pixels:
                raise DocumentLimitError
            image = page.get_pixmap(alpha=False).tobytes("png")
            result = self._ocr.extract(image)
            return PageProcessingResult(
                page_number=page_number,
                text=result.text,
                extraction_method=ExtractionMethod.OCR,
                confidence=result.confidence,
                layout=result.layout or fallback_layout or [],
            )
        except OCRUnavailableError as exc:
            return PageProcessingResult(
                page_number=page_number,
                text=None,
                extraction_method=ExtractionMethod.OCR,
                error=type(exc).__name__,
            )

    @staticmethod
    def _image_bytes(image: Image.Image) -> bytes:
        output = BytesIO()
        image.convert("RGB").save(output, format="PNG")
        return output.getvalue()


def _pdf_text_layout(page: pymupdf.Page) -> list[OCRTextLine]:
    layout: list[OCRTextLine] = []
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [
                span
                for span in line.get("spans", [])
                if str(span.get("text", "")).strip()
            ]
            if not spans:
                continue
            x0 = min(float(span["bbox"][0]) for span in spans)
            y0 = min(float(span["bbox"][1]) for span in spans)
            x1 = max(float(span["bbox"][2]) for span in spans)
            y1 = max(float(span["bbox"][3]) for span in spans)
            layout.append(
                OCRTextLine(
                    text=" ".join(
                        str(span["text"]).strip() for span in spans
                    ),
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                )
            )
    layout.sort(key=lambda line: (line.y0, line.x0))
    return layout
