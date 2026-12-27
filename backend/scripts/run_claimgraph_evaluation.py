import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.document_processing import DocumentProcessor, create_ocr_adapter
from app.evidence.service import EvidenceExtractor
from app.evaluation.runner import run_claimgraph_evaluation


PROJECT_ROOT = BACKEND_ROOT.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "reports" / "evaluation"


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _markdown_report(report: dict[str, Any]) -> str:
    fields = report["field_extraction"]["metrics"]
    financial = report["financial_and_decision"]
    decision = financial["decision_accuracy"]
    amount = financial["payable_amount_error"]
    latency = report["processing_latency"]
    manual = report["manual_review_baseline"]["summary"]
    lines = [
        "# ClaimGraph Evaluation",
        "",
        "Offline evaluation; the evaluation-only gold set is not used by "
        "production processing or adjudication.",
        "",
        "## Extraction metrics",
        "",
        "Gold-set labels have no independent-verification metadata. "
        "Manual baseline values are OCR-derived and not visually verified; "
        "`ocr_ambiguous` values are reported separately.",
        "",
        "| Field | Reference count | Predictions | Precision | Recall | F1 | Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for field_name, metric in fields.items():
        lines.append(
            f"| {field_name} | {metric['reference_count']} "
            f"| {metric['prediction_count']} "
            f"| {_format_metric(metric['precision'])} "
            f"| {_format_metric(metric['recall'])} "
            f"| {_format_metric(metric['f1'])} "
            f"| {metric['status']} |"
        )
    lines.extend(
        [
            "",
            "## Decision, amount, latency, and cost",
            "",
            f"- Decision accuracy: {_format_metric(decision['accuracy'])} "
            f"({decision['correct']}/{decision['evaluated_claims']}); "
            f"{decision['note']}",
            "- Payable amount error: "
            + (
                f"MAE {amount['mean_absolute_error']}; MAPE "
                f"{amount['mean_absolute_percentage_error']}%."
                if amount["status"] == "scored"
                else f"unavailable — {amount['unavailable_reason']}"
            ),
            f"- Processing latency: mean {latency['mean']:.4f}s, "
            f"median {latency['median']:.4f}s, "
            f"{latency['claims_measured']} claims."
            if latency["mean"] is not None
            else "- Processing latency: unavailable.",
            "- Cost per claim: unavailable — "
            + report["cost_per_claim"]["reason"],
            "",
            "## OCR-only manual baseline",
            "",
            f"{manual['claims_evaluated']} claims; "
            f"{manual['scalar_fields_evaluated']} scalar fields. Results: "
            + ", ".join(
                f"{name}={count}"
                for name, count in manual["field_results"].items()
            )
            + ".",
            "",
            "No values have been visually corrected or upgraded to verified "
            "ground truth. See the JSON report for per-claim provenance, "
            "diagnostics, source hashes, and availability reasons.",
            "",
        ]
    )
    return "\n".join(lines)


def _format_metric(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.4f}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the isolated, offline ClaimGraph evaluation."
    )
    parser.add_argument(
        "--ocr-engine",
        choices=("tesseract", "paddleocr", "unavailable"),
        default="tesseract",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
    )
    args = parser.parse_args()

    report = run_claimgraph_evaluation(
        PROJECT_ROOT,
        ocr_engine=args.ocr_engine,
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.output_dir / "claimgraph_evaluation.json"
    markdown_path = args.output_dir / "claimgraph_evaluation.md"
    json_path.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            default=_json_default,
        )
        + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(
        _markdown_report(report),
        encoding="utf-8",
    )
    print(f"claims_evaluated={report['processing_latency']['claims_measured']}")
    print(f"decision_accuracy={report['financial_and_decision']['decision_accuracy']['accuracy']}")
    print(f"json_report={json_path}")
    print(f"markdown_report={markdown_path}")


if __name__ == "__main__":
    main()
