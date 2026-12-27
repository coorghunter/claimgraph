import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings
from app.dataset.service import DatasetService
from app.document_processing import DocumentProcessor, create_ocr_adapter
from app.evaluation import evaluate_fixture
from app.evidence import EvidenceExtractor


PROJECT_ROOT = BACKEND_ROOT.parent
DATA_ROOT = PROJECT_ROOT / "data"
REFERENCE_PATH = DATA_ROOT / "evaluation" / "manual_review_baseline.json"
OUTPUT_DIR = PROJECT_ROOT / "reports" / "evaluation"
CLAIM_IDS = ("CLM001", "CLM008", "CLM016", "CLM032", "CLM060")


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _markdown_report(report: dict[str, Any]) -> str:
    summary = report["summary"]["field_results"]
    lines = [
        "# Manual Review Evaluation",
        "",
        f"Reference: `{report['reference_file']}`",
        "",
        report["description"],
        "",
        f"Claims evaluated: {report['summary']['claims_evaluated']}",
        f"Scalar fields evaluated: {report['summary']['scalar_fields_evaluated']}",
        "",
        "## Scalar field results",
        "",
        "| Result | Count |",
        "| --- | ---: |",
    ]
    for status, count in summary.items():
        lines.append(f"| {status} | {count} |")

    lines.extend(
        [
            "",
            "## Bill-line-item diagnostics",
            "",
            "Raw prediction totals retain every extracted item, including "
            "duplicate copies and out-of-scope sources. The raw diagnostic "
            "matches descriptions and amounts against the reference. The "
            "duplicate-aware diagnostic omits only confirmed duplicate "
            "invoice copies; out-of-scope items are listed separately. "
            "Ambiguous references remain distinct from verified references.",
            "",
            "| Claim | Raw prediction count / sum | Reference count / sum | "
            "Raw in-scope count / sum | Duplicate-aware count / sum | "
            "Missing verified / ambiguous | Extra raw / duplicate-aware |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for claim in report["claims"]:
        items = claim["bill_line_items"]
        diagnostics = items["diagnostics"]
        raw = diagnostics["raw"]
        duplicate_aware = diagnostics["duplicate_aware"]
        lines.append(
            f"| {claim['claim_id']} "
            f"| {items['prediction']['count']} / {items['prediction']['sum']} "
            f"| {items['reference']['count']} / {items['reference']['sum']} "
            f"| {raw['prediction_count']} / {raw['prediction_sum']} "
            f"| {duplicate_aware['prediction_count']} / "
            f"{duplicate_aware['prediction_sum']} "
            f"| {len(raw['missing_reference_items']['verified'])} / "
            f"{len(raw['missing_reference_items']['ambiguous'])} "
            f"| {len(raw['extra_predicted_items'])} / "
            f"{len(duplicate_aware['extra_predicted_items'])} |"
        )
        for duplicate in diagnostics["duplicate_invoices"]:
            lines.append(
                f"| Duplicate invoice `{duplicate['invoice_number']}` | "
                f"{', '.join(duplicate['sources'])} "
                f"(canonical: {duplicate['canonical_source']}) | "
                f"{duplicate['matching_line_item_count']} matching items | "
                "duplicate-copy effects are excluded only in the "
                "duplicate-aware view | | | |"
            )
        out_of_scope = diagnostics["out_of_scope_prediction"]["items"]
        for item in out_of_scope:
            lines.append(
                f"| Out-of-scope extraction | {item['description']} "
                f"{item['amount']} from {item['source']} | "
                "not counted as a bill charge in diagnostics | | | | |"
            )
    lines.extend(
        [
            "",
            "Raw line-item candidates, counts, and sums are retained in the "
            "JSON report. Matching diagnostics use description and amount "
            "with one-to-one reference matching; no line items are rewritten "
            "or removed from raw prediction data.",
            "",
            "The reference is OCR-derived and is not visually verified "
            "against source images. `ocr_ambiguous` values are not counted "
            "as verified matches.",
            "",
        ]
    )
    return "\n".join(lines)


def run_evaluation() -> dict[str, Any]:
    with REFERENCE_PATH.open("r", encoding="utf-8") as reference_file:
        fixture = json.load(reference_file, parse_float=Decimal)
    reference_claims = {
        claim["claim_id"]: claim for claim in fixture["claims"]
    }
    missing_references = set(CLAIM_IDS) - reference_claims.keys()
    if missing_references:
        raise ValueError(
            "Missing required fixture claims: "
            + ", ".join(sorted(missing_references))
        )
    selected_references = [
        reference_claims[claim_id] for claim_id in CLAIM_IDS
    ]
    evaluation_fixture = {**fixture, "claims": selected_references}

    dataset_claims = DatasetService(DATA_ROOT).load_claims().claims
    claims_by_id = {claim.claim_id: claim for claim in dataset_claims}
    missing_claims = set(CLAIM_IDS) - claims_by_id.keys()
    if missing_claims:
        raise ValueError(
            "Claims missing from dataset: " + ", ".join(sorted(missing_claims))
        )

    settings = Settings(ocr_engine="tesseract")
    processor = DocumentProcessor(create_ocr_adapter(settings))
    extractor = EvidenceExtractor()
    predictions = {}
    processing_details: dict[str, dict[str, Any]] = {}
    for claim_id in CLAIM_IDS:
        processing = processor.process_claim(claims_by_id[claim_id])
        predictions[claim_id] = extractor.extract(processing)
        processing_details[claim_id] = {
            "documents_processed": len(processing.documents),
            "pages_processed": sum(
                len(document.pages) for document in processing.documents
            ),
            "errors": [
                {
                    "source": document.filename,
                    "error": document.error,
                }
                for document in processing.documents
                if document.error is not None
            ]
            + [
                {
                    "source": document.filename,
                    "page": page.page_number,
                    "error": page.error,
                }
                for document in processing.documents
                for page in document.pages
                if page.error is not None
            ],
        }

    report = evaluate_fixture(
        evaluation_fixture,
        predictions,
        reference_file="data/evaluation/manual_review_baseline.json",
    )
    for claim in report["claims"]:
        claim["processing"] = processing_details[claim["claim_id"]]

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = OUTPUT_DIR / "manual_review_evaluation.json"
    markdown_path = OUTPUT_DIR / "manual_review_evaluation.md"
    with json_path.open("w", encoding="utf-8") as output_file:
        json.dump(
            report,
            output_file,
            ensure_ascii=False,
            indent=2,
            default=_json_default,
        )
        output_file.write("\n")
    markdown_path.write_text(_markdown_report(report), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate existing extraction output against the manually "
            "reviewed OCR baseline."
        )
    )
    parser.parse_args()
    report = run_evaluation()
    print(
        f"claims_evaluated={report['summary']['claims_evaluated']} "
        f"field_results={report['summary']['field_results']}"
    )
    print(f"json_report={OUTPUT_DIR / 'manual_review_evaluation.json'}")
    print(f"markdown_report={OUTPUT_DIR / 'manual_review_evaluation.md'}")


if __name__ == "__main__":
    main()
