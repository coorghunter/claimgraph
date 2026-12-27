from __future__ import annotations

import hashlib
import json
from pathlib import Path
from time import perf_counter
from typing import Any

from app.adjudication import Decision
from app.claim_adjudication import ClaimAdjudicationService
from app.core.config import Settings
from app.dataset.service import DatasetService
from app.document_processing import DocumentProcessor, create_ocr_adapter
from app.evaluation.metrics import (
    cost_summary,
    field_extraction_metrics,
    financial_and_decision_metrics,
    latency_summary,
)
from app.evidence.models import EvidenceExtractionResult
from app.evidence.service import EvidenceExtractor
from app.fraud_signals import FraudSignalService
from app.jobs import ClaimJobResult
from app.policy_context import (
    PolicyContextResolver,
    UnavailableMemberPolicyLookup,
)
from app.rules import classify_claim_type_details
from app.test_hook import _test_hook_result


MANUAL_BASELINE_RELATIVE_PATH = (
    "data/evaluation/manual_review_baseline.json"
)
GOLD_SET_RELATIVE_PATH = "data/gold_set_20.json"


def run_claimgraph_evaluation(
    project_root: Path,
    *,
    ocr_engine: str = "tesseract",
) -> dict[str, Any]:
    project_root = project_root.resolve()
    data_root = project_root / "data"
    manual_baseline_path = project_root / MANUAL_BASELINE_RELATIVE_PATH
    gold_set_path = project_root / GOLD_SET_RELATIVE_PATH

    gold_set_records = DatasetService(data_root).load_gold_set()
    with manual_baseline_path.open("r", encoding="utf-8") as source:
        manual_fixture = json.load(source, parse_float=float)
    manual_claim_ids = [
        claim["claim_id"] for claim in manual_fixture["claims"]
    ]
    gold_set = [
        record
        for record in gold_set_records
        if record.claim_id in manual_claim_ids
    ]
    gold_set_claim_ids = {record.claim_id for record in gold_set}

    dataset = DatasetService(data_root).load_claims()
    claims_by_id = {claim.claim_id: claim for claim in dataset.claims}
    missing_claims = set(manual_claim_ids) - claims_by_id.keys()
    if missing_claims:
        raise ValueError(
            "Evaluation references claims missing from the dataset: "
            + ", ".join(sorted(missing_claims))
        )

    settings = Settings(_env_file=None, ocr_engine=ocr_engine)
    processor = DocumentProcessor(create_ocr_adapter(settings))
    extractor = EvidenceExtractor()
    adjudication_service = ClaimAdjudicationService()
    policy_context_resolver = PolicyContextResolver(
        UnavailableMemberPolicyLookup()
    )
    fraud_service = FraudSignalService()

    extraction_predictions: dict[str, EvidenceExtractionResult] = {}
    decision_predictions: dict[str, dict[str, Any]] = {}
    latencies: dict[str, float] = {}
    processing_details: dict[str, dict[str, Any]] = {}

    for claim_id in manual_claim_ids:
        claim = claims_by_id[claim_id]
        started = perf_counter()
        processed = processor.process_claim(claim)
        evidence = extractor.extract(processed)
        claim_type = classify_claim_type_details(
            processed,
            evidence,
        ).claim_type
        policy_context = policy_context_resolver.resolve(claim.policy_number)
        adjudication = adjudication_service.adjudicate(
            evidence,
            policy_context,
        )
        fraud_signals = fraud_service.analyze(evidence, dataset)
        hook_result = _test_hook_result(
            ClaimJobResult(
                evidence=evidence,
                fraud_signals=fraud_signals,
                adjudication=adjudication,
                claim_type=claim_type,
            )
        )
        latencies[claim_id] = perf_counter() - started
        extraction_predictions[claim_id] = evidence
        if claim_id in gold_set_claim_ids:
            decision_predictions[claim_id] = {
                "decision": hook_result.decision,
                "payable_amount": hook_result.payable_amount,
                "internal_decision": adjudication.decision.value,
                "payable_amount_available": (
                    adjudication.payable_amount is not None
                ),
                "policy_context_status": policy_context.status.value,
            }
        processing_details[claim_id] = {
            "documents_processed": len(processed.documents),
            "pages_processed": sum(
                len(document.pages) for document in processed.documents
            ),
            "errors": [
                {
                    "source": document.filename,
                    "error": document.error,
                }
                for document in processed.documents
                if document.error is not None
            ]
            + [
                {
                    "source": document.filename,
                    "page": page.page_number,
                    "error": page.error,
                }
                for document in processed.documents
                for page in document.pages
                if page.error is not None
            ],
        }

    manual_evaluation = _evaluate_manual_baseline(
        manual_fixture,
        extraction_predictions,
        processing_details,
    )
    return {
        "evaluation_type": "claimgraph_offline_evaluation",
        "evaluation_scope": (
            "Evaluation-only. The gold set is read only by this runner and "
            "is not used by production processing or adjudication."
        ),
        "inputs": {
            "gold_set": {
                "path": GOLD_SET_RELATIVE_PATH,
                "sha256": _sha256(gold_set_path),
                "claims_in_fixture": len(gold_set_records),
                "claims_evaluated": len(gold_set),
                "manual_baseline_claims_without_gold_labels": sorted(
                    set(manual_claim_ids) - gold_set_claim_ids
                ),
                "selection": (
                    "Intersection of gold-set claims and manual-review "
                    "baseline claims."
                ),
                "verification_status": (
                    "The fixture does not state independent verification "
                    "or source provenance for its labels."
                ),
            },
            "manual_baseline": {
                "path": MANUAL_BASELINE_RELATIVE_PATH,
                "sha256": _sha256(manual_baseline_path),
                "claims": len(manual_fixture["claims"]),
                "verification_status": (
                    "OCR-derived text; not visually verified against "
                    "source images. ocr_ambiguous values are not scored as "
                    "verified matches."
                ),
            },
            "dataset_index": "data/claims_index.json",
        },
        "execution": {
            "ocr_engine": ocr_engine,
            "policy_lookup": "unavailable_offline",
            "policy_reasoning_provider": "disabled",
            "adjudication_authority": (
                "Existing deterministic ClaimAdjudicationService."
            ),
        },
        "field_extraction": field_extraction_metrics(
            gold_set,
            extraction_predictions,
        ),
        "financial_and_decision": financial_and_decision_metrics(
            gold_set,
            decision_predictions,
        ),
        "processing_latency": latency_summary(latencies),
        "cost_per_claim": cost_summary(None),
        "manual_review_baseline": manual_evaluation,
    }


def _evaluate_manual_baseline(
    fixture: dict[str, Any],
    predictions: dict[str, EvidenceExtractionResult],
    processing_details: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    from app.evaluation.service import evaluate_fixture

    missing_predictions = {
        claim["claim_id"] for claim in fixture["claims"]
    } - predictions.keys()
    if missing_predictions:
        raise ValueError(
            "Manual baseline claims are missing from the evaluation set: "
            + ", ".join(sorted(missing_predictions))
        )
    report = evaluate_fixture(
        fixture,
        predictions,
        reference_file=MANUAL_BASELINE_RELATIVE_PATH,
    )
    for claim in report["claims"]:
        claim["processing"] = processing_details[claim["claim_id"]]
    return report


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
