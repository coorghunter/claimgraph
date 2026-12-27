import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.core.config import Settings
from app.document_processing import (
    OCREmptyResultError,
    OCRImageError,
    OCRInitializationError,
    OCRRuntimeError,
    TesseractOCRAdapter,
    create_ocr_adapter,
)


class FakeTesseractModule:
    class Output:
        DICT = "dict"

    class TesseractNotFoundError(Exception):
        pass

    def __init__(
        self,
        text: str = "First line\nSecond line",
        data: dict[str, Any] | None = None,
    ) -> None:
        self.text = text
        self.data = data or {"conf": ["90", "70"]}
        self.image_modes: list[str] = []
        self.version_checks = 0

    def get_tesseract_version(self) -> str:
        self.version_checks += 1
        return "5.0"

    def image_to_string(self, image: Image.Image, lang: str) -> str:
        self.image_modes.append(image.mode)
        return self.text

    def image_to_data(
        self,
        image: Image.Image,
        lang: str,
        output_type: str,
    ) -> dict[str, Any]:
        assert output_type == self.Output.DICT
        self.image_modes.append(image.mode)
        return self.data


def _image_bytes(tmp_path: Path) -> bytes:
    path = tmp_path / "document.png"
    Image.new("L", (20, 20), "white").save(path)
    return path.read_bytes()


def test_tesseract_preserves_line_breaks_and_converts_rgb(
    tmp_path: Path,
) -> None:
    module = FakeTesseractModule()
    adapter = TesseractOCRAdapter(pytesseract_module=module)

    result = adapter.extract(_image_bytes(tmp_path))

    assert result.text == "First line\nSecond line"
    assert result.confidence == pytest.approx(0.8)
    assert module.image_modes == ["RGB", "RGB"]


def test_tesseract_excludes_invalid_and_negative_confidence(
    tmp_path: Path,
) -> None:
    module = FakeTesseractModule(
        data={"conf": ["-1", "invalid", "nan", "90", "70", "101"]}
    )
    adapter = TesseractOCRAdapter(pytesseract_module=module)

    result = adapter.extract(_image_bytes(tmp_path))

    assert result.confidence == pytest.approx(0.8)


def test_tesseract_returns_none_when_no_valid_confidence(
    tmp_path: Path,
) -> None:
    module = FakeTesseractModule(data={"conf": ["-1", "invalid"]})
    adapter = TesseractOCRAdapter(pytesseract_module=module)

    result = adapter.extract(_image_bytes(tmp_path))

    assert result.confidence is None


def test_tesseract_handles_invalid_image() -> None:
    adapter = TesseractOCRAdapter(
        pytesseract_module=FakeTesseractModule()
    )

    with pytest.raises(OCRImageError):
        adapter.extract(b"not an image")


def test_tesseract_handles_missing_executable(tmp_path: Path) -> None:
    class MissingExecutableModule(FakeTesseractModule):
        def image_to_string(self, image: Image.Image, lang: str) -> str:
            raise self.TesseractNotFoundError()

    adapter = TesseractOCRAdapter(
        pytesseract_module=MissingExecutableModule()
    )

    with pytest.raises(OCRInitializationError):
        adapter.extract(_image_bytes(tmp_path))


def test_tesseract_handles_runtime_error(tmp_path: Path) -> None:
    class RuntimeFailureModule(FakeTesseractModule):
        def image_to_string(self, image: Image.Image, lang: str) -> str:
            raise RuntimeError("failed")

    adapter = TesseractOCRAdapter(
        pytesseract_module=RuntimeFailureModule()
    )

    with pytest.raises(OCRRuntimeError):
        adapter.extract(_image_bytes(tmp_path))


def test_tesseract_handles_empty_result(tmp_path: Path) -> None:
    module = FakeTesseractModule(text="  \n")
    adapter = TesseractOCRAdapter(pytesseract_module=module)

    with pytest.raises(OCREmptyResultError):
        adapter.extract(_image_bytes(tmp_path))


def test_tesseract_is_default_and_selectable_from_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OCR_ENGINE", raising=False)
    module = FakeTesseractModule()
    monkeypatch.setitem(sys.modules, "pytesseract", module)

    settings = Settings(_env_file=None)
    assert settings.ocr_engine == "tesseract"
    adapter = create_ocr_adapter(
        Settings(_env_file=None, tesseract_language="fra")
    )

    assert isinstance(adapter, TesseractOCRAdapter)
    assert adapter._lang == "fra"
    assert module.version_checks == 1


def test_default_tesseract_fails_at_startup_when_executable_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MissingExecutableModule(FakeTesseractModule):
        class TesseractNotFoundError(Exception):
            pass

        def get_tesseract_version(self) -> str:
            raise self.TesseractNotFoundError()

    monkeypatch.delenv("OCR_ENGINE", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "pytesseract",
        MissingExecutableModule(),
    )

    with pytest.raises(
        OCRInitializationError,
        match="Install Tesseract OCR and ensure `tesseract` is on PATH",
    ):
        create_ocr_adapter(Settings(_env_file=None))
