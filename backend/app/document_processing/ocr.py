from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from math import isfinite
from typing import Any, Protocol

from PIL import Image, UnidentifiedImageError

from app.document_processing.models import OCRResult, OCRTextLine


class OCRUnavailableError(Exception):
    """Raised when no OCR engine has been configured."""


class OCRImageError(Exception):
    """Raised when OCR input cannot be decoded as an image."""


class OCRInitializationError(Exception):
    """Raised when the OCR engine cannot be initialized."""


class OCRRuntimeError(Exception):
    """Raised when OCR processing fails."""


class OCREmptyResultError(Exception):
    """Raised when OCR returns no recognized text."""


class OCRAdapter(Protocol):
    def extract(self, image: bytes) -> OCRResult: ...


class UnavailableOCRAdapter:
    def extract(self, image: bytes) -> OCRResult:
        raise OCRUnavailableError(
            "No OCR engine is configured; provide an OCRAdapter implementation"
        )


class PaddleOCRAdapter:
    def __init__(
        self,
        *,
        lang: str = "en",
        engine_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._lang = lang
        self._engine_factory = engine_factory or self._create_engine
        self._engine: Any | None = None

    def extract(self, image: bytes) -> OCRResult:
        decoded = self._decode_image(image)
        engine = self._get_engine()
        try:
            engine_input = self._engine_input(decoded)
            if hasattr(engine, "predict"):
                raw_result = engine.predict(engine_input)
            elif hasattr(engine, "ocr"):
                raw_result = engine.ocr(engine_input, cls=True)
            else:
                raise OCRRuntimeError(
                    "PaddleOCR engine does not provide predict() or ocr()"
                )
        except OCRRuntimeError:
            raise
        except Exception as exc:
            raise OCRRuntimeError(
                f"PaddleOCR runtime failure: {type(exc).__name__}"
            ) from exc

        return self._parse_result(raw_result)

    def _get_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        try:
            self._engine = self._engine_factory()
        except Exception as exc:
            raise OCRInitializationError(
                f"PaddleOCR initialization failure: {type(exc).__name__}"
            ) from exc
        if self._engine is None:
            raise OCRInitializationError(
                "PaddleOCR initialization returned no engine"
            )
        return self._engine

    def _create_engine(self) -> Any:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise OCRInitializationError(
                "PaddleOCR is not installed"
            ) from exc
        return PaddleOCR(lang=self._lang)

    @staticmethod
    def _decode_image(image: bytes) -> Image.Image:
        try:
            with Image.open(BytesIO(image)) as decoded:
                decoded.verify()
            with Image.open(BytesIO(image)) as decoded:
                decoded.load()
                return decoded.convert("RGB")
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise OCRImageError(
                f"Invalid image input: {type(exc).__name__}"
            ) from exc

    @staticmethod
    def _engine_input(image: Image.Image) -> Any:
        try:
            import numpy
        except ImportError:
            return image
        return numpy.asarray(image)

    @staticmethod
    def _parse_result(raw_result: Any) -> OCRResult:
        if raw_result is None:
            raise OCREmptyResultError("PaddleOCR returned no result")

        if isinstance(raw_result, Mapping):
            return PaddleOCRAdapter._parse_mapping(raw_result)

        if isinstance(raw_result, Sequence) and not isinstance(
            raw_result,
            (str, bytes),
        ):
            if not raw_result:
                raise OCREmptyResultError("PaddleOCR returned no result")
            if isinstance(raw_result[0], Mapping):
                return PaddleOCRAdapter._parse_mapping(raw_result[0])
            if isinstance(raw_result[0], Sequence):
                return PaddleOCRAdapter._parse_ocr_v2(raw_result)

        raise OCRRuntimeError("Unsupported PaddleOCR result format")

    @staticmethod
    def _parse_mapping(result: Mapping[str, Any]) -> OCRResult:
        texts = result.get("rec_texts")
        scores = result.get("rec_scores")
        if hasattr(texts, "tolist"):
            texts = texts.tolist()
        if hasattr(scores, "tolist"):
            scores = scores.tolist()
        if not isinstance(texts, Sequence) or isinstance(texts, (str, bytes)):
            raise OCREmptyResultError("PaddleOCR returned no recognized text")

        indexed_texts = [
            (index, str(text).strip())
            for index, text in enumerate(texts)
            if str(text).strip()
        ]
        cleaned = [text for _, text in indexed_texts]
        if not cleaned:
            raise OCREmptyResultError("PaddleOCR returned no recognized text")

        confidence = PaddleOCRAdapter._average_confidence(scores)
        boxes = result.get("rec_polys", result.get("dt_polys"))
        if boxes is None:
            boxes = result.get("rec_boxes")
        if hasattr(boxes, "tolist"):
            boxes = boxes.tolist()
        layout = []
        if isinstance(boxes, Sequence) and not isinstance(boxes, (str, bytes)):
            for index, text in indexed_texts:
                if index >= len(boxes):
                    continue
                bounds = _box_bounds(boxes[index])
                if bounds is None:
                    continue
                line_confidence = _score_at(scores, index)
                layout.append(
                    OCRTextLine(
                        text=text,
                        x0=bounds[0],
                        y0=bounds[1],
                        x1=bounds[2],
                        y1=bounds[3],
                        confidence=line_confidence,
                    )
                )
        return OCRResult(
            text="\n".join(cleaned),
            confidence=confidence,
            layout=layout,
        )

    @staticmethod
    def _parse_ocr_v2(result: Sequence[Any]) -> OCRResult:
        lines: list[str] = []
        scores: list[float] = []
        layout: list[OCRTextLine] = []
        for page in result:
            if not isinstance(page, Sequence):
                continue
            for line in page:
                if (
                    isinstance(line, Sequence)
                    and len(line) >= 2
                    and isinstance(line[1], Sequence)
                    and len(line[1]) >= 2
                ):
                    text = str(line[1][0]).strip()
                    if text:
                        lines.append(text)
                        line_confidence = float(line[1][1])
                        scores.append(line_confidence)
                        bounds = _box_bounds(line[0])
                        if bounds is not None:
                            normalized_confidence = (
                                line_confidence
                                if 0 <= line_confidence <= 1
                                else line_confidence / 100
                                if line_confidence <= 100
                                else None
                            )
                            layout.append(
                                OCRTextLine(
                                    text=text,
                                    x0=bounds[0],
                                    y0=bounds[1],
                                    x1=bounds[2],
                                    y1=bounds[3],
                                    confidence=normalized_confidence,
                                )
                            )

        if not lines:
            raise OCREmptyResultError("PaddleOCR returned no recognized text")
        return OCRResult(
            text="\n".join(lines),
            confidence=PaddleOCRAdapter._average_confidence(scores),
            layout=layout,
        )

    @staticmethod
    def _average_confidence(scores: Any) -> float | None:
        if hasattr(scores, "tolist"):
            scores = scores.tolist()
        if not isinstance(scores, Sequence) or isinstance(scores, (str, bytes)):
            return None
        values = [float(score) for score in scores]
        if not values:
            return None
        return sum(values) / len(values)


class TesseractOCRAdapter:
    def __init__(
        self,
        *,
        lang: str = "eng",
        pytesseract_module: Any | None = None,
    ) -> None:
        self._lang = lang
        self._pytesseract = pytesseract_module

    def validate_available(self) -> None:
        pytesseract = self._get_pytesseract()
        try:
            pytesseract.get_tesseract_version()
        except Exception as exc:
            if self._is_tesseract_not_found(pytesseract, exc):
                raise OCRInitializationError(
                    "Tesseract OCR executable was not found at startup. "
                    "Install Tesseract OCR and ensure `tesseract` is on PATH, "
                    "or set pytesseract.pytesseract.tesseract_cmd."
                ) from exc
            raise OCRInitializationError(
                "Tesseract startup check failed. Verify the Tesseract "
                "installation and configured language."
            ) from exc

    def extract(self, image: bytes) -> OCRResult:
        decoded = self._decode_image(image)
        pytesseract = self._get_pytesseract()
        try:
            text = pytesseract.image_to_string(
                decoded,
                lang=self._lang,
            )
            data = pytesseract.image_to_data(
                decoded,
                lang=self._lang,
                output_type=pytesseract.Output.DICT,
            )
        except Exception as exc:
            if self._is_tesseract_not_found(pytesseract, exc):
                raise OCRInitializationError(
                    "Tesseract executable was not found"
                ) from exc
            raise OCRRuntimeError(
                f"Tesseract runtime failure: {type(exc).__name__}"
            ) from exc

        if not isinstance(text, str) or not text.strip():
            raise OCREmptyResultError("Tesseract returned no recognized text")
        if not isinstance(data, Mapping):
            raise OCRRuntimeError("Unsupported Tesseract data output")

        layout = _tesseract_layout(data)
        return OCRResult(
            text=text,
            confidence=self._average_confidence(data.get("conf")),
            layout=layout,
        )

    def _get_pytesseract(self) -> Any:
        if self._pytesseract is not None:
            return self._pytesseract
        try:
            import pytesseract
        except ImportError as exc:
            raise OCRInitializationError(
                "The pytesseract Python package is missing. Install the "
                "backend dependencies and the Tesseract OCR executable."
            ) from exc
        self._pytesseract = pytesseract
        return pytesseract

    @staticmethod
    def _decode_image(image: bytes) -> Image.Image:
        try:
            with Image.open(BytesIO(image)) as decoded:
                decoded.verify()
            with Image.open(BytesIO(image)) as decoded:
                decoded.load()
                return decoded.convert("RGB")
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise OCRImageError(
                f"Invalid image input: {type(exc).__name__}"
            ) from exc

    @staticmethod
    def _is_tesseract_not_found(module: Any, exc: Exception) -> bool:
        not_found = getattr(module, "TesseractNotFoundError", None)
        return isinstance(not_found, type) and isinstance(exc, not_found)

    @staticmethod
    def _average_confidence(scores: Any) -> float | None:
        if not isinstance(scores, Sequence) or isinstance(scores, (str, bytes)):
            return None

        valid_scores: list[float] = []
        for score in scores:
            try:
                value = float(score)
            except (TypeError, ValueError):
                continue
            if isfinite(value) and 0 <= value <= 100:
                valid_scores.append(value)

        if not valid_scores:
            return None
        return (sum(valid_scores) / len(valid_scores)) / 100


def create_ocr_adapter(settings: Any) -> OCRAdapter:
    if settings.ocr_engine == "paddleocr":
        return PaddleOCRAdapter(lang=settings.ocr_language)
    if settings.ocr_engine == "tesseract":
        adapter = TesseractOCRAdapter(lang=settings.tesseract_language)
        adapter.validate_available()
        return adapter
    return UnavailableOCRAdapter()


def _box_bounds(box: Any) -> tuple[float, float, float, float] | None:
    if hasattr(box, "tolist"):
        box = box.tolist()
    if not isinstance(box, Sequence) or isinstance(box, (str, bytes)):
        return None
    try:
        if len(box) == 4 and all(
            isinstance(value, (int, float)) for value in box
        ):
            x0, y0, x1, y1 = (float(value) for value in box)
        else:
            points = [
                (float(point[0]), float(point[1]))
                for point in box
                if isinstance(point, Sequence)
                and len(point) >= 2
            ]
            if not points:
                return None
            x0 = min(point[0] for point in points)
            y0 = min(point[1] for point in points)
            x1 = max(point[0] for point in points)
            y1 = max(point[1] for point in points)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(isfinite(value) for value in (x0, y0, x1, y1)):
        return None
    if x1 < x0 or y1 < y0:
        return None
    return x0, y0, x1, y1


def _score_at(scores: Any, index: int) -> float | None:
    if hasattr(scores, "tolist"):
        scores = scores.tolist()
    if not isinstance(scores, Sequence) or isinstance(scores, (str, bytes)):
        return None
    if index >= len(scores):
        return None
    try:
        value = float(scores[index])
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(value) or value < 0 or value > 100:
        return None
    return value if value <= 1 else value / 100


def _tesseract_layout(data: Mapping[str, Any]) -> list[OCRTextLine]:
    required = (
        "text",
        "left",
        "top",
        "width",
        "height",
        "page_num",
        "block_num",
        "par_num",
        "line_num",
    )
    if any(key not in data for key in required):
        return []
    grouped: dict[tuple[int, int, int, int], list[tuple[str, int, int, int, int, float | None]]] = {}
    length = min(len(data[key]) for key in required)
    confidences = data.get("conf", [])
    for index in range(length):
        text = str(data["text"][index]).strip()
        if not text:
            continue
        try:
            x0 = int(data["left"][index])
            y0 = int(data["top"][index])
            x1 = x0 + int(data["width"][index])
            y1 = y0 + int(data["height"][index])
            key = tuple(
                int(data[column][index])
                for column in ("page_num", "block_num", "par_num", "line_num")
            )
        except (TypeError, ValueError, OverflowError):
            continue
        raw_confidence: float | None = None
        try:
            parsed_confidence = float(confidences[index])
            if isfinite(parsed_confidence) and 0 <= parsed_confidence <= 100:
                raw_confidence = parsed_confidence / 100
        except (IndexError, TypeError, ValueError, OverflowError):
            pass
        grouped.setdefault(key, []).append(
            (text, x0, y0, x1, y1, raw_confidence)
        )
    result: list[OCRTextLine] = []
    for words in grouped.values():
        words.sort(key=lambda word: (word[1], word[2]))
        scores = [word[5] for word in words if word[5] is not None]
        result.append(
            OCRTextLine(
                text=" ".join(word[0] for word in words),
                x0=min(word[1] for word in words),
                y0=min(word[2] for word in words),
                x1=max(word[3] for word in words),
                y1=max(word[4] for word in words),
                confidence=sum(scores) / len(scores) if scores else None,
            )
        )
    result.sort(key=lambda line: (line.y0, line.x0))
    return result
