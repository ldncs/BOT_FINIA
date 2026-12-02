"""Orquestração de staging, prévia, conciliação e gravação atômica de extratos."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from finia.db.connection import Database, new_uuid, utc_now_iso
from finia.db.repositories import fetch_account_for_user, fetch_event_for_user
from finia.domain.audit import record_audit
from finia.domain.errors import NotFoundError, ValidationError
from finia.domain.ledger import resolve_category_in_conn
from finia.imports.dedup import (
    build_fingerprints_for_rows,
    find_manual_reconciliation_candidates,
    is_key_already_imported,
)
from finia.imports.models import ImportCommitSummary, ImportPreview, StagedRow
from finia.imports.parsers import parse_csv, parse_ofx


def stage_import(
    db: Database,
    user_id: str,
    account_id: str,
    *,
    file_name: str,
    raw_bytes: bytes,
    max_file_bytes: int = 2 * 1024 * 1024,
) -> ImportPreview:
    """Analisa CSV/OFX e grava prévia em staging sem afetar financial_events (RN-12)."""
    if len(raw_bytes) > max_file_bytes:
        raise ValidationError(
            f"Arquivo excede o limite de {max_file_bytes // (1024 * 1024)} MB."
        )

    ext = Path(file_name).suffix.lower()
    if ext not in {".csv", ".ofx"}:
        raise ValidationError("Formato não suportado. Envie um arquivo .csv ou .ofx.")

    file_format = ext.lstrip(".")
    parsed_rows = parse_ofx(raw_bytes) if file_format == "ofx" else parse_csv(raw_bytes)
    fingerprints = build_fingerprints_for_rows(account_id, parsed_rows)
    file_hash = hashlib.sha256(raw_bytes).hexdigest()

    with db.transaction() as conn:
        account = fetch_account_for_user(conn, user_id, account_id)
        if account is None:
            raise NotFoundError("Conta de destino não encontrada.")

        batch_id = new_uuid()
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO import_batches (
                id, user_id, account_id, file_name, file_format,
                file_hash, status, created_at, confirmed_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL)
            """,
            (batch_id, user_id, account_id, file_name, file_format, file_hash, now),
        )

        seen_fitids_in_batch: set[str] = set()
        for row in parsed_rows:
            row_id = new_uuid()
            fp = fingerprints.get(row.row_index)
            candidate_ids: list[str] = []
            classification: str
            resolution: str

            if not row.is_valid:
                classification = "invalid"
                resolution = "skip"
            else:
                assert row.occurred_on and row.event_type and row.amount_minor
                is_dup = False
                if row.external_fitid:
                    if row.external_fitid in seen_fitids_in_batch:
                        is_dup = True
                    else:
                        seen_fitids_in_batch.add(row.external_fitid)
                        is_dup = is_key_already_imported(
                            conn,
                            account_id=account_id,
                            key_type="fitid",
                            key_value=row.external_fitid,
                        )
                elif fp:
                    is_dup = is_key_already_imported(
                        conn,
                        account_id=account_id,
                        key_type="csv_fingerprint",
                        key_value=fp,
                    )

                if is_dup:
                    classification = "duplicate"
                    resolution = "skip"
                else:
                    candidate_ids = find_manual_reconciliation_candidates(
                        conn,
                        user_id=user_id,
                        account_id=account_id,
                        occurred_on=row.occurred_on,
                        event_type=row.event_type,
                        amount_minor=row.amount_minor,
                    )
                    if candidate_ids:
                        classification = "ambiguous"
                        resolution = "pending"
                    else:
                        classification = "new"
                        resolution = "import_new"

            conn.execute(
                """
                INSERT INTO import_rows (
                    id, batch_id, user_id, row_index, raw_payload,
                    occurred_on, event_type, amount_minor, description,
                    external_fitid, fingerprint, classification, error_reason,
                    candidate_event_ids, resolution, matched_event_id, created_event_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                """,
                (
                    row_id,
                    batch_id,
                    user_id,
                    row.row_index,
                    row.raw_payload,
                    row.occurred_on,
                    row.event_type,
                    row.amount_minor,
                    row.description,
                    row.external_fitid,
                    fp,
                    classification,
                    row.error_reason,
                    json.dumps(candidate_ids) if candidate_ids else None,
                    resolution,
                ),
            )

        return _load_preview_in_conn(conn, user_id, batch_id)


def get_import_preview(db: Database, user_id: str, batch_id: str) -> ImportPreview:
    """Retorna a prévia atual de um lote pertencente ao usuário."""
    with db.read() as conn:
        return _load_preview_in_conn(conn, user_id, batch_id)


def resolve_ambiguous_row(
    db: Database,
    user_id: str,
    batch_id: str,
    row_id: str,
    *,
    resolution: str,
    matched_event_id: str | None = None,
) -> ImportPreview:
    """Registra a escolha do usuário para linha ambígua (conciliar, importar novo ou ignorar)."""
    if resolution not in {"reconcile", "import_new", "skip"}:
        raise ValidationError("Resolução inválida.")

    with db.transaction() as conn:
        batch = _fetch_batch_for_user(conn, user_id, batch_id)
        if batch["status"] != "pending":
            raise ValidationError("Lote não está mais pendente.")

        row = conn.execute(
            "SELECT * FROM import_rows WHERE id = ? AND batch_id = ? AND user_id = ?",
            (row_id, batch_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Linha de importação não encontrada.")
        if row["classification"] != "ambiguous":
            raise ValidationError("Apenas linhas ambíguas exigem resolução manual.")

        if resolution == "reconcile":
            if not matched_event_id:
                raise ValidationError("Informe o lançamento manual para conciliar.")
            event = fetch_event_for_user(conn, user_id, matched_event_id)
            if event is None or event["status"] != "active":
                raise NotFoundError("Lançamento manual para conciliação não encontrado.")
        else:
            matched_event_id = None

        conn.execute(
            """
            UPDATE import_rows
            SET resolution = ?, matched_event_id = ?
            WHERE id = ? AND user_id = ?
            """,
            (resolution, matched_event_id, row_id, user_id),
        )
        return _load_preview_in_conn(conn, user_id, batch_id)


def commit_import(
    db: Database,
    user_id: str,
    batch_id: str,
    *,
    skip_unresolved_ambiguous: bool = False,
) -> ImportCommitSummary:
    """Confirma o lote em transação atômica gravando válidos e conciliações (RN-18)."""
    with db.transaction() as conn:
        batch = _fetch_batch_for_user(conn, user_id, batch_id)
        if batch["status"] == "cancelled":
            raise ValidationError("Este lote já foi cancelado.")
        if batch["status"] == "confirmed":
            rows = conn.execute(
                """
                SELECT resolution, created_event_id, matched_event_id
                FROM import_rows WHERE batch_id = ?
                """,
                (batch_id,),
            ).fetchall()
            return ImportCommitSummary(
                batch_id=batch_id,
                already_confirmed=True,
                imported_count=sum(1 for r in rows if r["created_event_id"] is not None),
                reconciled_count=sum(1 for r in rows if r["matched_event_id"] is not None),
                skipped_count=sum(1 for r in rows if r["resolution"] == "skip"),
            )

        rows = conn.execute(
            """
            SELECT * FROM import_rows
            WHERE batch_id = ? AND user_id = ?
            ORDER BY row_index ASC
            """,
            (batch_id, user_id),
        ).fetchall()

        unresolved = [
            r for r in rows if r["classification"] == "ambiguous" and r["resolution"] == "pending"
        ]
        if unresolved and not skip_unresolved_ambiguous:
            raise ValidationError(
                f"Há {len(unresolved)} linha(s) ambígua(s) aguardando decisão de conciliação."
            )

        imported_count = 0
        reconciled_count = 0
        skipped_count = 0
        now = utc_now_iso()
        account_id = batch["account_id"]

        for row in rows:
            res = row["resolution"]
            if row["classification"] in {"invalid", "duplicate"} or res == "skip":
                skipped_count += 1
                continue
            if row["classification"] == "ambiguous" and res == "pending":
                conn.execute(
                    "UPDATE import_rows SET resolution = 'skip' WHERE id = ?",
                    (row["id"],),
                )
                skipped_count += 1
                continue

            if res == "reconcile":
                matched_id = row["matched_event_id"]
                if not matched_id:
                    raise ValidationError("Linha marcada para conciliação sem evento vinculado.")
                match_id = new_uuid()
                conn.execute(
                    """
                    INSERT INTO reconciliation_matches (
                        id, user_id, import_row_id, financial_event_id, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (match_id, user_id, row["id"], matched_id, now),
                )
                _register_imported_key(
                    conn,
                    account_id=account_id,
                    user_id=user_id,
                    batch_id=batch_id,
                    financial_event_id=matched_id,
                    fitid=row["external_fitid"],
                    fingerprint=row["fingerprint"],
                    now=now,
                )
                record_audit(
                    conn,
                    user_id=user_id,
                    entity_type="reconciliation_match",
                    entity_id=match_id,
                    action="reconcile",
                    origin=f"import:{batch['file_format']}",
                    after={
                        "batch_id": batch_id,
                        "import_row_id": row["id"],
                        "financial_event_id": matched_id,
                    },
                )
                reconciled_count += 1
                continue

            if res == "import_new":
                cat = resolve_category_in_conn(
                    conn,
                    user_id,
                    description=row["description"],
                    fallback_to_others=True,
                )
                event_id = new_uuid()
                conn.execute(
                    """
                    INSERT INTO financial_events (
                        id, user_id, account_id, category_id, event_type,
                        amount_minor, description, occurred_on, source, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'import', 'active', ?, ?)
                    """,
                    (
                        event_id,
                        user_id,
                        account_id,
                        cat["id"],
                        row["event_type"],
                        row["amount_minor"],
                        row["description"],
                        row["occurred_on"],
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE import_rows SET created_event_id = ? WHERE id = ?",
                    (event_id, row["id"]),
                )
                _register_imported_key(
                    conn,
                    account_id=account_id,
                    user_id=user_id,
                    batch_id=batch_id,
                    financial_event_id=event_id,
                    fitid=row["external_fitid"],
                    fingerprint=row["fingerprint"],
                    now=now,
                )
                created_row = fetch_event_for_user(conn, user_id, event_id)
                record_audit(
                    conn,
                    user_id=user_id,
                    entity_type="financial_event",
                    entity_id=event_id,
                    action="import",
                    origin=f"import:{batch['file_format']}",
                    after=dict(created_row) if created_row else None,
                )
                imported_count += 1

        conn.execute(
            """
            UPDATE import_batches
            SET status = 'confirmed', confirmed_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (now, batch_id, user_id),
        )
        return ImportCommitSummary(
            batch_id=batch_id,
            already_confirmed=False,
            imported_count=imported_count,
            reconciled_count=reconciled_count,
            skipped_count=skipped_count,
        )


def cancel_import(db: Database, user_id: str, batch_id: str) -> None:
    """Cancela um lote em staging sem alterar o ledger."""
    with db.transaction() as conn:
        batch = _fetch_batch_for_user(conn, user_id, batch_id)
        if batch["status"] == "confirmed":
            raise ValidationError("Lote já confirmado não pode ser cancelado em lote.")
        conn.execute(
            "UPDATE import_batches SET status = 'cancelled' WHERE id = ? AND user_id = ?",
            (batch_id, user_id),
        )


def _register_imported_key(
    conn: sqlite3.Connection,
    *,
    account_id: str,
    user_id: str,
    batch_id: str,
    financial_event_id: str,
    fitid: str | None,
    fingerprint: str | None,
    now: str,
) -> None:
    if fitid:
        conn.execute(
            """
            INSERT OR IGNORE INTO imported_keys (
                account_id, key_type, key_value, user_id, batch_id, financial_event_id, created_at
            ) VALUES (?, 'fitid', ?, ?, ?, ?, ?)
            """,
            (account_id, fitid, user_id, batch_id, financial_event_id, now),
        )
    elif fingerprint:
        conn.execute(
            """
            INSERT OR IGNORE INTO imported_keys (
                account_id, key_type, key_value, user_id, batch_id, financial_event_id, created_at
            ) VALUES (?, 'csv_fingerprint', ?, ?, ?, ?, ?)
            """,
            (account_id, fingerprint, user_id, batch_id, financial_event_id, now),
        )


def _fetch_batch_for_user(
    conn: sqlite3.Connection, user_id: str, batch_id: str
) -> sqlite3.Row:
    batch = conn.execute(
        """
        SELECT ib.*, a.name AS account_name
        FROM import_batches ib
        JOIN accounts a ON a.id = ib.account_id
        WHERE ib.id = ? AND ib.user_id = ?
        """,
        (batch_id, user_id),
    ).fetchone()
    if batch is None:
        raise NotFoundError("Lote de importação não encontrado.")
    return batch


def _load_preview_in_conn(
    conn: sqlite3.Connection, user_id: str, batch_id: str
) -> ImportPreview:
    batch = _fetch_batch_for_user(conn, user_id, batch_id)
    rows = conn.execute(
        """
        SELECT * FROM import_rows
        WHERE batch_id = ? AND user_id = ?
        ORDER BY row_index ASC
        """,
        (batch_id, user_id),
    ).fetchall()

    grouped: dict[str, list[StagedRow]] = {
        "new": [],
        "duplicate": [],
        "ambiguous": [],
        "invalid": [],
    }
    for r in rows:
        candidates = json.loads(r["candidate_event_ids"]) if r["candidate_event_ids"] else []
        staged = StagedRow(
            id=r["id"],
            row_index=r["row_index"],
            occurred_on=r["occurred_on"],
            event_type=r["event_type"],
            amount_minor=r["amount_minor"],
            description=r["description"],
            external_fitid=r["external_fitid"],
            classification=r["classification"],
            error_reason=r["error_reason"],
            candidate_event_ids=candidates,
            resolution=r["resolution"],
            matched_event_id=r["matched_event_id"],
        )
        grouped[r["classification"]].append(staged)

    return ImportPreview(
        batch_id=batch["id"],
        account_id=batch["account_id"],
        account_name=batch["account_name"],
        file_name=batch["file_name"],
        file_format=batch["file_format"],
        status=batch["status"],
        new_rows=grouped["new"],
        duplicate_rows=grouped["duplicate"],
        ambiguous_rows=grouped["ambiguous"],
        invalid_rows=grouped["invalid"],
    )
