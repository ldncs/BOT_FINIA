"""Repositórios com isolamento obrigatório por user_id."""

from __future__ import annotations

import sqlite3
from typing import Any


def fetch_user_by_id(conn: sqlite3.Connection, user_id: str) -> sqlite3.Row | None:
    """Busca usuário pelo ID interno."""
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def fetch_user_by_telegram_id(
    conn: sqlite3.Connection, telegram_user_id: int
) -> sqlite3.Row | None:
    """Busca usuário interno a partir do telegram_user_id."""
    return conn.execute(
        """
        SELECT u.*
        FROM users u
        JOIN telegram_identities ti ON ti.user_id = u.id
        WHERE ti.telegram_user_id = ?
        """,
        (telegram_user_id,),
    ).fetchone()


def fetch_account_for_user(
    conn: sqlite3.Connection, user_id: str, account_id: str
) -> sqlite3.Row | None:
    """Retorna conta somente se pertencer ao user_id informado."""
    return conn.execute(
        "SELECT * FROM accounts WHERE id = ? AND user_id = ? AND is_active = 1",
        (account_id, user_id),
    ).fetchone()


def fetch_accounts_for_user(conn: sqlite3.Connection, user_id: str) -> list[sqlite3.Row]:
    """Lista contas ativas do usuário."""
    return conn.execute(
        """
        SELECT * FROM accounts
        WHERE user_id = ? AND is_active = 1
        ORDER BY is_default DESC, created_at ASC
        """,
        (user_id,),
    ).fetchall()


def fetch_categories_for_user(conn: sqlite3.Connection, user_id: str) -> list[sqlite3.Row]:
    """Lista categorias do usuário."""
    return conn.execute(
        "SELECT * FROM categories WHERE user_id = ? ORDER BY is_default DESC, name ASC",
        (user_id,),
    ).fetchall()


def fetch_event_for_user(
    conn: sqlite3.Connection, user_id: str, event_id: str
) -> sqlite3.Row | None:
    """Retorna lançamento financeiro somente se pertencer ao user_id."""
    return conn.execute(
        """
        SELECT fe.*, c.name AS category_name, a.name AS account_name
        FROM financial_events fe
        JOIN categories c ON c.id = fe.category_id
        LEFT JOIN accounts a ON a.id = fe.account_id
        WHERE fe.id = ? AND fe.user_id = ?
        """,
        (event_id, user_id),
    ).fetchone()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Converte sqlite3.Row em dict simples."""
    return dict(row) if row is not None else None
