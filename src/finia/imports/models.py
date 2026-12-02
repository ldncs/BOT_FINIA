"""Modelos de dados para staging e prévia de importação."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ParsedImportRow:
    """Linha extraída de CSV ou OFX antes da classificação."""

    row_index: int
    raw_payload: str
    is_valid: bool
    occurred_on: str | None = None
    event_type: str | None = None
    amount_minor: int | None = None
    description: str | None = None
    external_fitid: str | None = None
    error_reason: str | None = None


@dataclass(frozen=True)
class StagedRow:
    """Linha persistida em import_rows com classificação e candidatos."""

    id: str
    row_index: int
    occurred_on: str | None
    event_type: str | None
    amount_minor: int | None
    description: str | None
    external_fitid: str | None
    classification: str
    error_reason: str | None
    candidate_event_ids: list[str]
    resolution: str
    matched_event_id: str | None


@dataclass(frozen=True)
class ImportPreview:
    """Resumo de prévia do lote em staging."""

    batch_id: str
    account_id: str
    account_name: str
    file_name: str
    file_format: str
    status: str
    new_rows: list[StagedRow]
    duplicate_rows: list[StagedRow]
    ambiguous_rows: list[StagedRow]
    invalid_rows: list[StagedRow]


@dataclass(frozen=True)
class ImportCommitSummary:
    """Resultado da gravação atômica de um lote confirmado."""

    batch_id: str
    already_confirmed: bool
    imported_count: int
    reconciled_count: int
    skipped_count: int
