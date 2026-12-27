from pathlib import Path

import pytest
from PIL import Image

from app.document_processing import (
    OCREmptyResultError,
    OCRImageError,
    OCRInitializationError,
    OCRRuntimeError,
    PaddleOCRAdapter,
    create_ocr_adapter,
)
from app.core.config import Settings


class FakePaddleOCREngine:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls = 0

    def predict(self, image: object) -> object:
        self.calls += 1
        return self.result


def _image_bytes(tmp_path: Path) -> bytes:
    path = tmp_path / "document.png"
    Image.new("RGB", (20, 20), "white").save(path)
    return path.read_bytes()


def test_paddleocr_adapter_preserves_reading_order_and_confidence(
    tmp_path: Path,
) -> None:
    engine = FakePaddleOCREngine(
        [
            {
                "rec_texts": ["First line", "Second line"],
                "rec_scores": [0.9, 0.7],
            }
        ]
    )
    adapter = PaddleOCRAdapter(engine_factory=lambda: engine)

    result = adapter.extract(_image_bytes(tmp_path))

    assert result.text == "First line\nSecond line"
    assert result.confidence == pytest.approx(0.8)
    assert engine.calls == 1


def test_paddleocr_adapter_preserves_recognized_text_boxes(
    tmp_path: Path,
) -> None:
    engine = FakePaddleOCREngine(
        [
            {
                "rec_texts": ["Room charges", "45000"],
                "rec_scores": [0.98, 0.96],
                "rec_polys": [
                    [[10, 20], [90, 20], [90, 30], [10, 30]],
                    [[200, 20], [230, 20], [230, 30], [200, 30]],
                ],
            }
        ]
    )

    result = PaddleOCRAdapter(engine_factory=lambda: engine).extract(
        _image_bytes(tmp_path)
    )

    assert [line.text for line in result.layout] == [
        "Room charges",
        "45000",
    ]
    assert result.layout[0].x0 == 10
    assert result.layout[1].x0 == 200
    assert result.layout[0].confidence == pytest.approx(0.98)


def test_paddleocr_adapter_reuses_lazy_engine(tmp_path: Path) -> None:
    engine = FakePaddleOCREngine(
        [{"rec_texts": ["Text"], "rec_scores": [0.9]}]
    )
    initialized = 0

    def factory() -> FakePaddleOCREngine:
        nonlocal initialized
        initialized += 1
        return engine

    adapter = PaddleOCRAdapter(engine_factory=factory)
    image = _image_bytes(tmp_path)

    adapter.extract(image)
    adapter.extract(image)

    assert initialized == 1
    assert engine.calls == 2


def test_paddleocr_adapter_supports_v2_result_shape(tmp_path: Path) -> None:
    engine = FakePaddleOCREngine(
        [
            [
                [[0, 0], ["First", 0.9]],
                [[0, 10], ["Second", 0.7]],
            ]
        ]
    )
    adapter = PaddleOCRAdapter(engine_factory=lambda: engine)

    result = adapter.extract(_image_bytes(tmp_path))

    assert result.text == "First\nSecond"
    assert result.confidence == pytest.approx(0.8)


def test_paddleocr_adapter_handles_empty_result(tmp_path: Path) -> None:
    engine = FakePaddleOCREngine([])
    adapter = PaddleOCRAdapter(engine_factory=lambda: engine)

    with pytest.raises(OCREmptyResultError):
        adapter.extract(_image_bytes(tmp_path))


def test_paddleocr_adapter_handles_invalid_image() -> None:
    adapter = PaddleOCRAdapter(engine_factory=lambda: object())

    with pytest.raises(OCRImageError):
        adapter.extract(b"not an image")


def test_paddleocr_adapter_handles_initialization_failure(
    tmp_path: Path,
) -> None:
    def fail() -> object:
        raise RuntimeError("failed")

    adapter = PaddleOCRAdapter(engine_factory=fail)

    with pytest.raises(OCRInitializationError):
        adapter.extract(_image_bytes(tmp_path))


def test_paddleocr_adapter_handles_runtime_failure(tmp_path: Path) -> None:
    class FailingEngine:
        def predict(self, image: object) -> object:
            raise RuntimeError("failed")

    adapter = PaddleOCRAdapter(engine_factory=FailingEngine)

    with pytest.raises(OCRRuntimeError):
        adapter.extract(_image_bytes(tmp_path))


def test_ocr_adapter_is_selectable_from_settings() -> None:
    assert isinstance(
        create_ocr_adapter(Settings(ocr_engine="paddleocr")),
        PaddleOCRAdapter,
    )
    assert create_ocr_adapter(Settings(ocr_engine="unavailable")).__class__.__name__ == (
        "UnavailableOCRAdapter"
    )
