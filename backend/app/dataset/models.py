from datetime import date
from pathlib import Path, PureWindowsPath
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


Sha256Digest = Annotated[
    str,
    Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ClaimIndexEntry(StrictModel):
    claim_id: Annotated[str, Field(min_length=1)]
    policy_number: Annotated[str, Field(min_length=1)]
    files: list[Annotated[str, Field(min_length=1)]]

    @field_validator("claim_id")
    @classmethod
    def validate_claim_id(cls, value: str) -> str:
        _validate_filename(value, "claim_id")
        return value

    @field_validator("files")
    @classmethod
    def validate_files(cls, value: list[str]) -> list[str]:
        for filename in value:
            _validate_filename(filename, "filename")
        return value


class DocumentManifest(StrictModel):
    filename: Annotated[str, Field(min_length=1)]
    path: Path
    sha256: Sha256Digest


class ClaimManifest(StrictModel):
    claim_id: Annotated[str, Field(min_length=1)]
    policy_number: Annotated[str, Field(min_length=1)] | None = None
    documents: list[DocumentManifest]


class DocumentReference(StrictModel):
    claim_id: Annotated[str, Field(min_length=1)]
    filename: Annotated[str, Field(min_length=1)]


class DatasetManifest(StrictModel):
    claims: list[ClaimManifest]
    duplicate_documents: dict[Sha256Digest, list[DocumentReference]]


class GoldSetRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: Annotated[str, Field(min_length=1)]
    decision: Annotated[str, Field(min_length=1)]
    payable_amount: int
    reason: Annotated[str, Field(min_length=1)]
    policy_clauses: list[Annotated[str, Field(min_length=1)]]
    patient_name: Annotated[str, Field(min_length=1)]
    admission_date: date
    discharge_date: date
    diagnosis: Annotated[str, Field(min_length=1)]
    total_billed: int


def _validate_filename(value: str, field_name: str) -> None:
    if (
        value in {".", ".."}
        or "/" in value
        or "\\" in value
        or ":" in value
        or "\x00" in value
        or any(ord(character) < 32 for character in value)
        or Path(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
        or bool(PureWindowsPath(value).drive)
    ):
        raise ValueError(f"{field_name} must be a single filename")
