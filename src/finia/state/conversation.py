"""Persistência de estado conversacional multi-turno por user_id no SQLite."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from finia.db.connection import Database, utc_now_iso


@dataclass(frozen=True)
class ConversationState:
    """Estado pendente de conversa com expiração."""

    user_id: str
    state_type: str
    payload: dict[str, Any]
    expires_at: str


def get_state(db: Database, user_id: str) -> ConversationState | None:
    """Retorna estado ativo do usuário ou limpa e retorna None se expirado."""
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM conversation_states WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return None

        now_dt = datetime.now(UTC)
        exp_dt = datetime.fromisoformat(row["expires_at"])
        if exp_dt <= now_dt:
            conn.execute("DELETE FROM conversation_states WHERE user_id = ?", (user_id,))
            return None

        return ConversationState(
            user_id=row["user_id"],
            state_type=row["state_type"],
            payload=json.loads(row["payload_json"]),
            expires_at=row["expires_at"],
        )


def set_state(
    db: Database,
    user_id: str,
    state_type: str,
    payload: dict[str, Any],
    *,
    ttl_minutes: int = 15,
) -> ConversationState:
    """Salva ou substitui o estado conversacional pendente do usuário."""
    now_dt = datetime.now(UTC)
    expires_at = (now_dt + timedelta(minutes=ttl_minutes)).isoformat()
    now_iso = utc_now_iso()
    payload_json = json.dumps(payload, ensure_ascii=False)

    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO conversation_states (
                user_id, state_type, payload_json, expires_at, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                state_type = excluded.state_type,
                payload_json = excluded.payload_json,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (user_id, state_type, payload_json, expires_at, now_iso),
        )
    return ConversationState(
        user_id=user_id,
        state_type=state_type,
        payload=payload,
        expires_at=expires_at,
    )


def clear_state(db: Database, user_id: str) -> None:
    """Remove o estado pendente do usuário."""
    with db.transaction() as conn:
        conn.execute("DELETE FROM conversation_states WHERE user_id = ?", (user_id,))
