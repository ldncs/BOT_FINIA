"""Registro e consulta de trilha de auditoria."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from finia.db.connection import Database, new_uuid, utc_now_iso


def record_audit(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    entity_type: str,
    entity_id: str,
    action: str,
    origin: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> str:
    """Grava registro de auditoria na transação corrente."""
    audit_id = new_uuid()
    conn.execute(
        """
        INSERT INTO audit_logs (
            id, user_id, entity_type, entity_id, action, origin,
            before_json, after_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            audit_id,
            user_id,
            entity_type,
            entity_id,
            action,
            origin,
            json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
            json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
            utc_now_iso(),
        ),
    )
    return audit_id


def list_audit_logs(
    db: Database,
    user_id: str,
    *,
    entity_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Lista logs de auditoria pertencentes exclusivamente ao user_id."""
    with db.read() as conn:
        if entity_id:
            rows = conn.execute(
                """
                SELECT * FROM audit_logs
                WHERE user_id = ? AND entity_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, entity_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM audit_logs
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
    return [dict(row) for row in rows]
