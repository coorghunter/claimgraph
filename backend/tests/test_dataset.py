import json
from pathlib import Path

import pytest

from app.dataset import (
    ClaimIndexEntry,
    DatasetService,
)
from app.dataset.service import (
    DocumentSizeLimitError,
    DatasetManifestError,
    InvalidDocumentTypeError,
    MissingDocumentError,
    UnsupportedDocumentFormatError,
)


DATA_ROOT = Path(__file__).parents[2] / "data"


def _write_dataset(
    root: Path,
    claims: list[dict[str, object]],
) -> None:
    (root / "claims").mkdir(exist_ok=True)
    (root / "claims_index.json").write_text(
        json.dumps(claims),
        encoding="utf-8",
    )


def test_loads_actual_claim_dataset() -> None:
    manifest = DatasetService(DATA_ROOT).load_claims()

    assert len(manifest.claims) == 60
    assert len(manifest.claims[0].documents) == 5
    assert manifest.claims[0].documents[0].filename == "scan_01.pdf"
    assert manifest.claims[0].documents[0].sha256


def test_load_claim_resolves_only_the_requested_claim(tmp_path: Path) -> None:
    claim_directory = tmp_path / "claims" / "CLM001"
    claim_directory.mkdir(parents=True)
    (claim_directory / "claim.pdf").write_bytes(b"%PDF-1.4\n")
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["claim.pdf"],
            },
            {
                "claim_id": "CLM002",
                "policy_number": "POL-002",
                "files": ["missing.pdf"],
            },
        ],
    )

    claim = DatasetService(tmp_path).load_claim("CLM001")

    assert claim.claim_id == "CLM001"
    assert claim.documents[0].filename == "claim.pdf"


def test_loads_gold_set_separately() -> None:
    gold_set = DatasetService(DATA_ROOT).load_gold_set()

    assert len(gold_set) == 20
    assert gold_set[0].claim_id == "CLM001"


def test_missing_file_is_reported(tmp_path: Path) -> None:
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["missing.pdf"],
            }
        ],
    )

    with pytest.raises(MissingDocumentError, match="missing.pdf"):
        DatasetService(tmp_path).load_claims()


def test_unsupported_format_is_reported(tmp_path: Path) -> None:
    claim_directory = tmp_path / "claims" / "CLM001"
    claim_directory.mkdir(parents=True)
    (claim_directory / "document.txt").write_text("text", encoding="utf-8")
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["document.txt"],
            }
        ],
    )

    with pytest.raises(UnsupportedDocumentFormatError, match="document.txt"):
        DatasetService(tmp_path).load_claims()


def test_duplicate_documents_across_claims_are_detected(tmp_path: Path) -> None:
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["document.pdf"],
            },
            {
                "claim_id": "CLM002",
                "policy_number": "POL-002",
                "files": ["copy.pdf"],
            },
        ],
    )
    first = tmp_path / "claims" / "CLM001"
    second = tmp_path / "claims" / "CLM002"
    first.mkdir()
    second.mkdir()
    (first / "document.pdf").write_bytes(b"%PDF-1.4\nidentical")
    (second / "copy.pdf").write_bytes(b"%PDF-1.4\nidentical")

    manifest = DatasetService(tmp_path).load_claims()

    assert len(manifest.duplicate_documents) == 1
    duplicate = next(iter(manifest.duplicate_documents.values()))
    assert [(item.claim_id, item.filename) for item in duplicate] == [
        ("CLM001", "document.pdf"),
        ("CLM002", "copy.pdf"),
    ]


def test_invalid_claim_manifest_is_rejected(tmp_path: Path) -> None:
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["document.pdf"],
                "unexpected": "value",
            }
        ],
    )

    with pytest.raises(DatasetManifestError, match="Invalid claims manifest"):
        DatasetService(tmp_path).load_claims()


@pytest.mark.parametrize(
    "filename",
    ["../document.pdf", r"..\document.pdf", r"C:\private\document.pdf", "/etc/passwd"],
)
def test_claim_index_model_rejects_path_traversal(filename: str) -> None:
    with pytest.raises(ValueError):
        ClaimIndexEntry(
            claim_id="CLM001",
            policy_number="POL-001",
            files=[filename],
        )


def test_document_symlink_cannot_escape_claim_directory(
    tmp_path: Path,
) -> None:
    claim_directory = tmp_path / "claims" / "CLM001"
    claim_directory.mkdir(parents=True)
    outside_document = tmp_path / "outside.pdf"
    outside_document.write_bytes(b"%PDF-1.4\nprivate")
    (claim_directory / "linked.pdf").symlink_to(outside_document)
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["linked.pdf"],
            }
        ],
    )

    with pytest.raises(DatasetManifestError, match="symlinks|escapes"):
        DatasetService(tmp_path).load_claims()


def test_document_size_limit_is_enforced(tmp_path: Path) -> None:
    claim_directory = tmp_path / "claims" / "CLM001"
    claim_directory.mkdir(parents=True)
    (claim_directory / "bill.pdf").write_bytes(b"%PDF-1.4\nlarge")
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["bill.pdf"],
            }
        ],
    )

    with pytest.raises(DocumentSizeLimitError):
        DatasetService(tmp_path, max_document_size_bytes=8).load_claims()


def test_document_content_must_match_declared_type(tmp_path: Path) -> None:
    claim_directory = tmp_path / "claims" / "CLM001"
    claim_directory.mkdir(parents=True)
    (claim_directory / "bill.pdf").write_bytes(b"not a PDF")
    _write_dataset(
        tmp_path,
        [
            {
                "claim_id": "CLM001",
                "policy_number": "POL-001",
                "files": ["bill.pdf"],
            }
        ],
    )

    with pytest.raises(InvalidDocumentTypeError):
        DatasetService(tmp_path).load_claims()
