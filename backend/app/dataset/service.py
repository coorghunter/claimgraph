import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from app.dataset.models import (
    ClaimIndexEntry,
    ClaimManifest,
    DatasetManifest,
    DocumentManifest,
    DocumentReference,
    GoldSetRecord,
)


SUPPORTED_FORMATS = {".pdf", ".jpg", ".jpeg"}


class DatasetError(Exception):
    """Base exception for dataset ingestion failures."""


class DatasetManifestError(DatasetError):
    """Raised when dataset metadata is invalid."""


class MissingDocumentError(DatasetError):
    """Raised when a manifest references a missing document."""


class UnsupportedDocumentFormatError(DatasetError):
    """Raised when a document extension is not supported."""


class InvalidDocumentTypeError(DatasetError):
    """Raised when file content does not match its declared document type."""


class DocumentSizeLimitError(DatasetError):
    """Raised when a document exceeds the configured byte limit."""


class InvalidUploadFilenameError(DatasetError):
    """Raised when an uploaded filename is not a safe single filename."""


def validate_document_file(
    path: Path,
    max_document_size_bytes: int,
    allowed_extensions: set[str] | frozenset[str],
) -> Path:
    if max_document_size_bytes <= 0:
        raise ValueError("max_document_size_bytes must be greater than zero")
    if path.suffix.casefold() not in allowed_extensions:
        raise UnsupportedDocumentFormatError("Unsupported document format")
    if path.is_symlink():
        raise DatasetManifestError("Document symlinks are not permitted")
    try:
        resolved_path = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise MissingDocumentError("Document is missing") from exc
    except (OSError, RuntimeError) as exc:
        raise DatasetManifestError("Unable to resolve document path") from exc
    if not resolved_path.is_file():
        raise MissingDocumentError("Document is missing")
    try:
        file_size = resolved_path.stat().st_size
    except OSError as exc:
        raise DatasetManifestError("Unable to inspect a claim document") from exc
    if file_size > max_document_size_bytes:
        raise DocumentSizeLimitError(
            "Document exceeds the configured size limit"
        )
    try:
        with resolved_path.open("rb") as document:
            header = document.read(1024)
    except OSError as exc:
        raise DatasetManifestError("Unable to inspect a claim document") from exc
    suffix = resolved_path.suffix.casefold()
    if suffix == ".pdf" and b"%PDF-" not in header:
        raise InvalidDocumentTypeError(
            "Document content does not match its PDF extension"
        )
    if suffix in {".jpg", ".jpeg"} and not header.startswith(b"\xff\xd8\xff"):
        raise InvalidDocumentTypeError(
            "Document content does not match its JPEG extension"
        )
    return resolved_path


class DatasetService:
    def __init__(
        self,
        dataset_root: Path | str,
        max_document_size_bytes: int = 25 * 1024 * 1024,
        allowed_document_extensions: tuple[str, ...] | list[str] | None = None,
        upload_root: Path | str | None = None,
    ) -> None:
        if max_document_size_bytes <= 0:
            raise ValueError("max_document_size_bytes must be greater than zero")
        self.dataset_root = Path(dataset_root).resolve()
        self.claims_index_path = self.dataset_root / "claims_index.json"
        self.gold_set_path = self.dataset_root / "gold_set_20.json"
        self.claims_root = self.dataset_root / "claims"
        self.upload_root = Path(
            upload_root
            if upload_root is not None
            else self.dataset_root / "uploads"
        ).resolve()
        self.max_document_size_bytes = max_document_size_bytes
        self.supported_formats = frozenset(
            extension.casefold()
            for extension in (
                tuple(SUPPORTED_FORMATS)
                if allowed_document_extensions is None
                else allowed_document_extensions
            )
        )
        if (
            not self.supported_formats
            or not self.supported_formats.issubset(SUPPORTED_FORMATS)
        ):
            raise ValueError("Unsupported configured document extension")

    def store_uploaded_document(
        self,
        claim_id: str,
        filename: str,
        content: bytes,
    ) -> str:
        normalized_filename = self.validate_upload(filename, content)
        claim_directory = self.upload_root / _claim_storage_key(claim_id)
        if claim_directory.is_symlink():
                raise DatasetManifestError(
                    "Upload directory symlinks are not permitted"
                )
        claim_directory.mkdir(parents=True, exist_ok=True)
        resolved_directory = claim_directory.resolve(strict=True)
        if not resolved_directory.is_relative_to(self.upload_root):
            raise DatasetManifestError("Upload directory escapes its storage root")

        upload_id = uuid4().hex
        stored_path = (
            resolved_directory
            / f"{upload_id}{Path(normalized_filename).suffix.casefold()}"
        )
        try:
            with stored_path.open("xb") as document:
                document.write(content)
        except OSError as exc:
            raise DatasetManifestError(
                "Unable to persist uploaded document"
            ) from exc
        return f"upload:{upload_id}:{quote(normalized_filename, safe='')}"

    def validate_upload(self, filename: str, content: bytes) -> str:
        normalized_filename = _validate_upload_filename(
            filename,
            self.supported_formats,
        )
        if not content:
            raise InvalidDocumentTypeError("Uploaded document is empty")
        if len(content) > self.max_document_size_bytes:
            raise DocumentSizeLimitError(
                "Document exceeds the configured size limit"
            )
        return normalized_filename

    def remove_uploaded_document(
        self,
        claim_id: str,
        reference: str,
    ) -> None:
        path, _ = self._uploaded_document_path(claim_id, reference)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise DatasetManifestError("Unable to remove rejected upload") from exc

    def store_patient_name_override(
        self,
        claim_id: str,
        patient_name: str | None,
    ) -> None:
        normalized_name = " ".join((patient_name or "").split())
        metadata_path = self._registration_metadata_path(claim_id, create=True)
        if not normalized_name:
            self.remove_patient_name_override(claim_id)
            return

        temporary_path = metadata_path.with_name(
            f".{metadata_path.name}.{uuid4().hex}.tmp"
        )
        try:
            temporary_path.write_text(
                json.dumps({"patient_name": normalized_name}),
                encoding="utf-8",
            )
            os.replace(temporary_path, metadata_path)
        except OSError as exc:
            raise DatasetManifestError(
                "Unable to persist registered patient metadata"
            ) from exc
        finally:
            temporary_path.unlink(missing_ok=True)

    def load_patient_name_override(self, claim_id: str) -> str | None:
        metadata_path = self._registration_metadata_path(claim_id)
        if not metadata_path.exists():
            return None
        if metadata_path.is_symlink():
            raise DatasetManifestError(
                "Registration metadata symlinks are not permitted"
            )
        metadata = self._load_json(metadata_path)
        if (
            not isinstance(metadata, dict)
            or set(metadata) != {"patient_name"}
            or not isinstance(metadata["patient_name"], str)
            or not metadata["patient_name"].strip()
        ):
            raise DatasetManifestError("Invalid registered patient metadata")
        return " ".join(metadata["patient_name"].split())

    def remove_patient_name_override(self, claim_id: str) -> None:
        metadata_path = self._registration_metadata_path(claim_id)
        if metadata_path.is_symlink():
            raise DatasetManifestError(
                "Registration metadata symlinks are not permitted"
            )
        try:
            metadata_path.unlink(missing_ok=True)
        except OSError as exc:
            raise DatasetManifestError(
                "Unable to remove registered patient metadata"
            ) from exc

    def load_uploaded_claim(
        self,
        claim_id: str,
        references: list[str],
    ) -> ClaimManifest:
        if not references:
            raise DatasetManifestError(
                "Claim request must include at least one uploaded file"
            )
        if len(references) != len(set(references)):
            raise DatasetManifestError(
                "Claim request contains duplicate file references"
            )

        documents: list[DocumentManifest] = []
        for reference in references:
            path, filename = self._uploaded_document_path(claim_id, reference)
            resolved_path = validate_document_file(
                path,
                self.max_document_size_bytes,
                self.supported_formats,
            )
            documents.append(
                DocumentManifest(
                    filename=filename,
                    path=resolved_path,
                    sha256=self._sha256(resolved_path),
                )
            )
        return ClaimManifest(
            claim_id=claim_id,
            policy_number=None,
            documents=documents,
        )

    def _uploaded_document_path(
        self,
        claim_id: str,
        reference: str,
    ) -> tuple[Path, str]:
        parts = reference.split(":", maxsplit=2)
        if (
            len(parts) != 3
            or parts[0] != "upload"
            or re.fullmatch(r"[0-9a-f]{32}", parts[1]) is None
        ):
            raise DatasetManifestError("Invalid uploaded document reference")
        filename = unquote(parts[2])
        normalized_filename = _validate_upload_filename(
            filename,
            self.supported_formats,
        )
        if quote(normalized_filename, safe="") != parts[2]:
            raise DatasetManifestError("Invalid uploaded document reference")

        claim_directory = self.upload_root / _claim_storage_key(claim_id)
        if claim_directory.is_symlink():
            raise DatasetManifestError(
                "Upload directory symlinks are not permitted"
            )
        try:
            resolved_directory = claim_directory.resolve(strict=True)
            path = (
                resolved_directory
                / f"{parts[1]}{Path(normalized_filename).suffix.casefold()}"
            )
            resolved_path = path.resolve(strict=True)
        except FileNotFoundError as exc:
            raise MissingDocumentError("Uploaded document is missing") from exc
        except (OSError, RuntimeError) as exc:
            raise DatasetManifestError(
                "Unable to resolve uploaded document path"
            ) from exc
        if (
            not resolved_directory.is_relative_to(self.upload_root)
            or not resolved_path.is_relative_to(resolved_directory)
            or path.is_symlink()
        ):
            raise DatasetManifestError("Uploaded document path is unsafe")
        return resolved_path, normalized_filename

    def _registration_metadata_path(
        self,
        claim_id: str,
        *,
        create: bool = False,
    ) -> Path:
        claim_directory = self.upload_root / _claim_storage_key(claim_id)
        if claim_directory.is_symlink():
            raise DatasetManifestError(
                "Registration metadata directory symlinks are not permitted"
            )
        if create:
            claim_directory.mkdir(parents=True, exist_ok=True)
        if not claim_directory.exists():
            return claim_directory / ".registration-metadata.json"
        try:
            resolved_root = self.upload_root.resolve(strict=True)
            resolved_directory = claim_directory.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise DatasetManifestError(
                "Unable to resolve registration metadata directory"
            ) from exc
        if not resolved_directory.is_relative_to(resolved_root):
            raise DatasetManifestError(
                "Registration metadata directory escapes its storage root"
            )
        return resolved_directory / ".registration-metadata.json"

    def load_claims(self) -> DatasetManifest:
        entries = self._load_claim_index()
        claims = [self._build_claim_manifest(entry) for entry in entries]
        duplicates = self._find_duplicates(claims)
        return DatasetManifest(
            claims=claims,
            duplicate_documents=duplicates,
        )

    def load_claim(self, claim_id: str) -> ClaimManifest:
        matches = [
            entry
            for entry in self._load_claim_index()
            if entry.claim_id == claim_id
        ]
        if len(matches) != 1:
            raise DatasetManifestError(
                "Expected one dataset entry for the requested claim"
            )
        return self._build_claim_manifest(matches[0])

    def load_gold_set(self) -> list[GoldSetRecord]:
        data = self._load_json(self.gold_set_path)
        try:
            return TypeAdapter(list[GoldSetRecord]).validate_python(data)
        except ValidationError as exc:
            raise DatasetManifestError(
                f"Invalid gold-set manifest: {self.gold_set_path}"
            ) from exc

    def _load_claim_index(self) -> list[ClaimIndexEntry]:
        data = self._load_json(self.claims_index_path)
        try:
            return TypeAdapter(list[ClaimIndexEntry]).validate_python(
                data,
                strict=True,
            )
        except ValidationError as exc:
            raise DatasetManifestError(
                f"Invalid claims manifest: {self.claims_index_path}"
            ) from exc

    def _build_claim_manifest(self, entry: ClaimIndexEntry) -> ClaimManifest:
        try:
            claims_root = self.claims_root.resolve(strict=True)
            claim_directory_candidate = claims_root / entry.claim_id
            if claim_directory_candidate.is_symlink():
                raise DatasetManifestError(
                    "Claim directory symlinks are not permitted"
                )
            claim_directory = claim_directory_candidate.resolve(strict=True)
        except FileNotFoundError:
            raise MissingDocumentError(
                (
                    f"Missing document: {entry.files[0]}"
                    if entry.files
                    else "Claim document directory is missing"
                )
            ) from None
        except (OSError, RuntimeError):
            raise DatasetManifestError(
                "Unable to resolve claim document directory"
            ) from None
        if not claims_root.is_relative_to(self.dataset_root):
            raise DatasetManifestError("Claims directory escapes the dataset root")
        if not claim_directory.is_relative_to(claims_root):
            raise DatasetManifestError("Claim directory escapes the claims root")
        documents: list[DocumentManifest] = []

        for filename in entry.files:
            document_path = claim_directory / filename
            if document_path.is_symlink():
                raise DatasetManifestError(
                    "Document symlinks are not permitted"
                )
            try:
                resolved_candidate = document_path.resolve(strict=True)
            except FileNotFoundError:
                raise MissingDocumentError(
                    f"Missing document: {filename}"
                ) from None
            except (OSError, RuntimeError):
                raise DatasetManifestError(
                    "Unable to resolve document path"
                ) from None
            if not resolved_candidate.is_relative_to(claim_directory):
                raise DatasetManifestError(
                    "Document path escapes its claim directory"
                )
            try:
                resolved_path = validate_document_file(
                    resolved_candidate,
                    self.max_document_size_bytes,
                    self.supported_formats,
                )
            except MissingDocumentError:
                raise MissingDocumentError(
                    f"Missing document: {filename}"
                ) from None
            except UnsupportedDocumentFormatError:
                raise UnsupportedDocumentFormatError(
                    f"Unsupported document format: {filename}"
                ) from None
            documents.append(
                DocumentManifest(
                    filename=filename,
                    path=resolved_path,
                    sha256=self._sha256(resolved_path),
                )
            )

        return ClaimManifest(
            claim_id=entry.claim_id,
            policy_number=entry.policy_number,
            documents=documents,
        )

    def _find_duplicates(
        self,
        claims: list[ClaimManifest],
    ) -> dict[str, list[DocumentReference]]:
        hash_references: dict[str, list[DocumentReference]] = defaultdict(list)
        for claim in claims:
            for document in claim.documents:
                hash_references[document.sha256].append(
                    DocumentReference(
                        claim_id=claim.claim_id,
                        filename=document.filename,
                    )
                )

        return {
            digest: references
            for digest, references in hash_references.items()
            if len({reference.claim_id for reference in references}) > 1
        }

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as document:
            for chunk in iter(lambda: document.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _load_json(path: Path) -> Any:
        try:
            with path.open("r", encoding="utf-8") as manifest:
                return json.load(manifest)
        except FileNotFoundError as exc:
            raise DatasetManifestError(f"Missing manifest: {path}") from exc
        except json.JSONDecodeError as exc:
            raise DatasetManifestError(f"Invalid JSON: {path}") from exc


def _validate_upload_filename(
    filename: str,
    allowed_extensions: frozenset[str],
) -> str:
    if (
        not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or ":" in filename
        or "\x00" in filename
        or any(ord(character) < 32 for character in filename)
        or Path(filename).name != filename
    ):
        raise InvalidUploadFilenameError("Invalid uploaded filename")
    if Path(filename).suffix.casefold() not in allowed_extensions:
        raise UnsupportedDocumentFormatError("Unsupported document format")
    return filename


def _claim_storage_key(claim_id: str) -> str:
    return hashlib.sha256(claim_id.encode("utf-8")).hexdigest()
