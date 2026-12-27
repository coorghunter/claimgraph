import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings
from app.document_processing import create_ocr_adapter


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a configured local OCR engine against one image."
    )
    parser.add_argument("image", type=Path)
    parser.add_argument(
        "--engine",
        choices=["paddleocr", "tesseract"],
        default="paddleocr",
    )
    args = parser.parse_args()

    settings = Settings(ocr_engine=args.engine)
    adapter = create_ocr_adapter(settings)
    result = adapter.extract(args.image.read_bytes())
    print(
        "OCR completed:",
        f"characters={len(result.text)},",
        f"confidence={result.confidence}",
    )


if __name__ == "__main__":
    main()
