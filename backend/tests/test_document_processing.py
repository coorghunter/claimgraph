from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from app.dataset.models import (
    ClaimManifest,
    DocumentManifest,
)
from app.document_processing import (
    DocumentLimitError,
    DocumentProcessor,
    ExtractionMethod,
    OCRResult,
    OCRUnavailableError,
    PageDocumentType,
    UnavailableOCRAdapter,
)


class FakeOCRAdapter:
    def __init__(self, text: str = "OCR text", confidence: float = 0.95):
        self.text = text
        self.confidence = confidence
        self.images: list[bytes] = []

    def extract(self, image: bytes) -> OCRResult:
        self.images.append(image)
        return OCRResult(text=self.text, confidence=self.confidence)


def _manifest(documents: list[DocumentManifest]) -> ClaimManifest:
    return ClaimManifest(
        claim_id="CLM001",
        policy_number="POL-001",
        documents=documents,
    )


def _document(path: Path) -> DocumentManifest:
    return DocumentManifest(
        filename=path.name,
        path=path,
        sha256="0" * 64,
    )


def test_processes_pdf_text_and_scanned_pages_in_order(tmp_path: Path) -> None:
    pdf_path = tmp_path / "claim.pdf"
    pdf = pymupdf.open()
    text_page = pdf.new_page(width=200, height=200)
    text_page.insert_text((20, 20), "Embedded text")
    pdf.new_page(width=200, height=200)
    pdf.save(pdf_path)
    pdf.close()
    ocr = FakeOCRAdapter()

    result = DocumentProcessor(ocr).process_claim(
        _manifest([_document(pdf_path)])
    )

    pages = result.documents[0].pages
    assert [page.page_number for page in pages] == [1, 2]
    assert pages[0].extraction_method is ExtractionMethod.PDF_TEXT
    assert "Embedded text" in pages[0].text
    assert pages[0].layout
    assert pages[0].layout[0].text == "Embedded text"
    assert pages[1].extraction_method is ExtractionMethod.OCR
    assert pages[1].text == "OCR text"
    assert pages[1].confidence == 0.95
    assert len(ocr.images) == 1


def test_processes_jpg_with_pillow_and_ocr(tmp_path: Path) -> None:
    image_path = tmp_path / "claim.jpg"
    Image.new("RGB", (20, 20), "white").save(image_path)
    ocr = FakeOCRAdapter()

    result = DocumentProcessor(ocr).process_claim(
        _manifest([_document(image_path)])
    )

    page = result.documents[0].pages[0]
    assert page.page_number == 1
    assert page.extraction_method is ExtractionMethod.OCR
    assert page.text == "OCR text"
    assert len(ocr.images) == 1


def test_corrupt_document_returns_error_without_discarding_claim(
    tmp_path: Path,
) -> None:
    corrupt_path = tmp_path / "corrupt.pdf"
    corrupt_path.write_bytes(b"not a PDF")
    valid_path = tmp_path / "valid.jpg"
    Image.new("RGB", (20, 20), "white").save(valid_path)

    result = DocumentProcessor(FakeOCRAdapter()).process_claim(
        _manifest([_document(corrupt_path), _document(valid_path)])
    )

    assert result.documents[0].filename == "corrupt.pdf"
    assert result.documents[0].pages == []
    assert result.documents[0].error
    assert result.documents[1].pages[0].text == "OCR text"


def test_document_size_and_page_limits_are_enforced(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "multi-page.pdf"
    pdf = pymupdf.open()
    pdf.new_page(width=200, height=200)
    pdf.new_page(width=200, height=200)
    pdf.save(pdf_path)
    pdf.close()

    too_large = DocumentProcessor(
        FakeOCRAdapter(),
        max_document_size_bytes=1,
    ).process_claim(_manifest([_document(pdf_path)]))
    too_many_pages = DocumentProcessor(
        FakeOCRAdapter(),
        max_document_pages=1,
    ).process_claim(_manifest([_document(pdf_path)]))

    assert too_large.documents[0].error == "DocumentSizeLimitError"
    assert too_many_pages.documents[0].error == "DocumentLimitError"


def test_image_pixel_limit_is_enforced(tmp_path: Path) -> None:
    image_path = tmp_path / "large.jpg"
    Image.new("RGB", (20, 20), "white").save(image_path)
    processor = DocumentProcessor(
        FakeOCRAdapter(),
        max_image_pixels=100,
    )

    result = processor.process_claim(_manifest([_document(image_path)]))

    assert result.documents[0].error == "DocumentLimitError"
    with pytest.raises(DocumentLimitError):
        processor.validate_document_path(image_path)


def test_page_failure_does_not_discard_other_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "claim.pdf"
    pdf = pymupdf.open()
    text_page = pdf.new_page(width=200, height=200)
    text_page.insert_text((20, 20), "Embedded text")
    pdf.new_page(width=200, height=200)
    pdf.save(pdf_path)
    pdf.close()

    result = DocumentProcessor(UnavailableOCRAdapter()).process_claim(
        _manifest([_document(pdf_path)])
    )

    pages = result.documents[0].pages
    assert "Embedded text" in pages[0].text
    assert pages[1].text is None
    assert pages[1].error
    assert "OCRUnavailableError" in pages[1].error


@pytest.mark.parametrize(
    ("text", "expected_type"),
    [
        ("Hospital Bill Invoice Number: INV-1 Total Billed", PageDocumentType.BILL),
        ("Discharge Summary Discharge Date Final Diagnosis", PageDocumentType.DISCHARGE_SUMMARY),
        ("Prescription Medicine Dosage Pharmacy", PageDocumentType.PRESCRIPTION),
        ("Aadhaar Identity Card UIDAI", PageDocumentType.ID),
        ("Correspondence about the claim and supporting information.", PageDocumentType.OTHER),
    ],
)
def test_classifies_pages_and_preserves_extraction_provenance(
    tmp_path: Path,
    text: str,
    expected_type: PageDocumentType,
) -> None:
    pdf_path = tmp_path / "source.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page(width=400, height=400)
    page.insert_text((20, 20), text)
    pdf.save(pdf_path)
    pdf.close()

    result = DocumentProcessor().process_claim(
        _manifest([_document(pdf_path)])
    )

    classified = result.documents[0].pages[0]
    assert classified.document_type is expected_type
    assert classified.source_filename == "source.pdf"
    assert classified.page_number == 1
    assert classified.extraction_method is ExtractionMethod.PDF_TEXT
    assert 0.0 <= classified.classification_confidence <= 1.0
    assert not classified.classification_uncertain


def test_uncertain_page_is_retained_and_marked_for_review(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "uncertain.jpg"
    Image.new("RGB", (20, 20), "white").save(image_path)

    result = DocumentProcessor(FakeOCRAdapter(text="short")).process_claim(
        _manifest([_document(image_path)])
    )

    page = result.documents[0].pages[0]
    assert page.text == "short"
    assert page.document_type is PageDocumentType.OTHER
    assert page.classification_uncertain
    assert page.classification_review_reason
    assert page.source_filename == "uncertain.jpg"


def test_upload_validation_checks_page_count_before_processing(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "multi-page.pdf"
    pdf = pymupdf.open()
    pdf.new_page(width=200, height=200)
    pdf.new_page(width=200, height=200)
    pdf.save(pdf_path)
    pdf.close()
    processor = DocumentProcessor(max_document_pages=1)

    with pytest.raises(DocumentLimitError):
        processor.validate_document_path(pdf_path)


def test_unavailable_ocr_adapter_does_not_fabricate_text() -> None:
    with pytest.raises(OCRUnavailableError):
        UnavailableOCRAdapter().extract(b"image")
