"""Deduplicação por FITID/fingerprint contextual e busca de conciliação manual."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import date, timedelta

from finia.domain.ledger import normalize_text
from finia.imports.models import ParsedImportRow


def compute_csv_fingerprint(
    *,
    account_id: str,
    occurred_on: str,
    event_type: str,
    amount_minor: int,
    description: str,
    day_occurrence_idx: int,
) -> str:
    """Calcula fingerprint contextual evitando falso positivo no mesmo dia (RN-15)."""
    norm_desc = " ".join(normalize_text(description).split())
    payload = (
        f"{account_id}|{occurred_on}|{event_type}|{amount_minor}"
        f"|{norm_desc}|{day_occurrence_idx}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_fingerprints_for_rows(
    account_id: str, rows: list[ParsedImportRow]
) -> dict[int, str]:
    """Atribui fingerprints contextuais mantendo índice de ocorrência por dia/descrição."""
    counters: dict[tuple[str, str, int, str], int] = {}
    fingerprints: dict[int, str] = {}
    for row in rows:
        if not row.is_valid:
            continue
        assert row.occurred_on and row.event_type and row.amount_minor and row.description
        norm_desc = " ".join(normalize_text(row.description).split())
        key = (row.occurred_on, row.event_type, row.amount_minor, norm_desc)
        counters[key] = counters.get(key, 0) + 1
        fingerprints[row.row_index] = compute_csv_fingerprint(
            account_id=account_id,
            occurred_on=row.occurred_on,
            event_type=row.event_type,
            amount_minor=row.amount_minor,
            description=row.description,
            day_occurrence_idx=counters[key],
        )
    return fingerprints


def is_key_already_imported(
    conn: sqlite3.Connection,
    *,
    account_id: str,
    key_type: str,
    key_value: str,
) -> bool:
    """Verifica se FITID ou fingerprint já foi confirmado anteriormente nessa conta."""
    row = conn.execute(
        """
        SELECT 1 FROM imported_keys
        WHERE account_id = ? AND key_type = ? AND key_value = ?
        """,
        (account_id, key_type, key_value),
    ).fetchone()
    return row is not None


def find_manual_reconciliation_candidates(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    account_id: str,
    occurred_on: str,
    event_type: str,
    amount_minor: int,
    tolerance_days: int = 2,
) -> list[str]:
    """Busca lançamentos manuais ativos compatíveis (mesmo valor, tipo e janela de ±2 dias)."""
    target_date = date.fromisoformat(occurred_on)
    start_date = (target_date - timedelta(days=tolerance_days)).isoformat()
    end_date = (target_date + timedelta(days=tolerance_days)).isoformat()

    rows = conn.execute(
        """
        SELECT fe.id
        FROM financial_events fe
        WHERE fe.user_id = ?
          AND fe.status = 'active'
          AND fe.source = 'manual'
          AND fe.event_type = ?
          AND fe.amount_minor = ?
          AND fe.occurred_on BETWEEN ? AND ?
          AND (fe.account_id = ? OR fe.account_id IS NULL)
          AND NOT EXISTS (
              SELECT 1 FROM reconciliation_matches rm WHERE rm.financial_event_id = fe.id
          )
        ORDER BY ABS(julianday(fe.occurred_on) - julianday(?)) ASC, fe.created_at ASC
        """,
        (user_id, event_type, amount_minor, start_date, end_date, account_id, occurred_on),
    ).fetchall()
    return [row["id"] for row in rows]
