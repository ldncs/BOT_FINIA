"""Operações de contas, categorias e lançamentos financeiros com auditoria."""

from __future__ import annotations

import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import Any

from finia.db.connection import Database, new_uuid, utc_now_iso
from finia.db.repositories import (
    fetch_account_for_user,
    fetch_accounts_for_user,
    fetch_categories_for_user,
    fetch_event_for_user,
)
from finia.domain.audit import record_audit
from finia.domain.errors import AmbiguityError, NotFoundError, ValidationError

_UNSET = object()

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Alimentação": (
        "almoco",
        "jantar",
        "cafe",
        "lanche",
        "restaurante",
        "ifood",
        "pizza",
        "padaria",
        "comida",
        "refeicao",
    ),
    "Mercado": ("mercado", "supermercado", "hortifruti", "atacadao", "feira", "compras"),
    "Transporte": (
        "uber",
        "99",
        "taxi",
        "onibus",
        "metro",
        "combustivel",
        "gasolina",
        "estacionamento",
        "pedagio",
        "passagem",
    ),
    "Moradia": ("aluguel", "condominio", "luz", "energia", "agua", "internet", "gas", "iptu"),
    "Saúde": ("farmacia", "remedio", "medico", "consulta", "exame", "dentista", "hospital"),
    "Lazer": ("cinema", "netflix", "spotify", "show", "viagem", "jogo", "bar", "lazer"),
    "Salário": ("salario", "pagamento", "prolabore", "freela", "freelance", "recebimento", "bonus"),
}


@dataclass(frozen=True)
class EventRecord:
    """Lançamento financeiro completo com nomes de categoria e conta."""

    id: str
    user_id: str
    account_id: str | None
    account_name: str | None
    category_id: str
    category_name: str
    event_type: str
    amount_minor: int
    description: str
    occurred_on: str
    source: str
    status: str
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> EventRecord:
        return cls(
            id=row["id"],
            user_id=row["user_id"],
            account_id=row["account_id"],
            account_name=row["account_name"],
            category_id=row["category_id"],
            category_name=row["category_name"],
            event_type=row["event_type"],
            amount_minor=row["amount_minor"],
            description=row["description"],
            occurred_on=row["occurred_on"],
            source=row["source"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


def format_brl(amount_minor: int) -> str:
    """Formata centavos inteiros em Real brasileiro (ex.: R$ 1.234,56)."""
    sign = "-" if amount_minor < 0 else ""
    abs_val = abs(amount_minor)
    reais, cents = divmod(abs_val, 100)
    reais_str = f"{reais:,}".replace(",", ".")
    return f"{sign}R$ {reais_str},{cents:02d}"


def normalize_text(text: str) -> str:
    """Remove acentos e normaliza para comparação case-insensitive."""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def list_accounts(db: Database, user_id: str) -> list[dict[str, Any]]:
    """Lista contas ativas do usuário."""
    with db.read() as conn:
        return [dict(row) for row in fetch_accounts_for_user(conn, user_id)]


def create_account(
    db: Database,
    user_id: str,
    name: str,
    *,
    initial_balance_minor: int | None = None,
    has_full_statement: bool = False,
    is_default: bool = False,
) -> dict[str, Any]:
    """Cria uma nova conta financeira para o usuário."""
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("Nome da conta não pode ser vazio.")

    with db.transaction() as conn:
        existing = conn.execute(
            """
            SELECT id FROM accounts
            WHERE user_id = ? AND name = ? COLLATE NOCASE AND is_active = 1
            """,
            (user_id, clean_name),
        ).fetchone()
        if existing is not None:
            raise ValidationError(f"Já existe uma conta chamada '{clean_name}'.")

        if is_default:
            conn.execute("UPDATE accounts SET is_default = 0 WHERE user_id = ?", (user_id,))

        account_id = new_uuid()
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO accounts (
                id, user_id, name, initial_balance_minor,
                has_full_statement, is_default, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                account_id,
                user_id,
                clean_name,
                initial_balance_minor,
                1 if has_full_statement else 0,
                1 if is_default else 0,
                now,
            ),
        )
        row = fetch_account_for_user(conn, user_id, account_id)
        assert row is not None
        record_audit(
            conn,
            user_id=user_id,
            entity_type="account",
            entity_id=account_id,
            action="create",
            origin="account_management",
            after=dict(row),
        )
        return dict(row)


def set_account_balance_meta(
    db: Database,
    user_id: str,
    account_id: str,
    *,
    initial_balance_minor: int | None | object = _UNSET,
    has_full_statement: bool | None = None,
) -> dict[str, Any]:
    """Atualiza saldo inicial e/ou marcação de extrato completo da conta."""
    with db.transaction() as conn:
        before_row = fetch_account_for_user(conn, user_id, account_id)
        if before_row is None:
            raise NotFoundError("Conta não encontrada.")

        new_initial = (
            before_row["initial_balance_minor"]
            if initial_balance_minor is _UNSET
            else initial_balance_minor
        )
        new_full = (
            before_row["has_full_statement"]
            if has_full_statement is None
            else (1 if has_full_statement else 0)
        )
        conn.execute(
            """
            UPDATE accounts
            SET initial_balance_minor = ?, has_full_statement = ?
            WHERE id = ? AND user_id = ?
            """,
            (new_initial, new_full, account_id, user_id),
        )
        after_row = fetch_account_for_user(conn, user_id, account_id)
        assert after_row is not None
        record_audit(
            conn,
            user_id=user_id,
            entity_type="account",
            entity_id=account_id,
            action="update",
            origin="account_management",
            before=dict(before_row),
            after=dict(after_row),
        )
        return dict(after_row)


def deactivate_account(db: Database, user_id: str, account_id: str) -> None:
    """Desativa uma conta do usuário preservando histórico de lançamentos."""
    with db.transaction() as conn:
        before_row = fetch_account_for_user(conn, user_id, account_id)
        if before_row is None:
            raise NotFoundError("Conta não encontrada.")
        conn.execute(
            "UPDATE accounts SET is_active = 0, is_default = 0 WHERE id = ? AND user_id = ?",
            (account_id, user_id),
        )
        after_row = conn.execute(
            "SELECT * FROM accounts WHERE id = ? AND user_id = ?",
            (account_id, user_id),
        ).fetchone()
        record_audit(
            conn,
            user_id=user_id,
            entity_type="account",
            entity_id=account_id,
            action="cancel",
            origin="account_management",
            before=dict(before_row),
            after=dict(after_row) if after_row else None,
        )


def list_categories(db: Database, user_id: str) -> list[dict[str, Any]]:
    """Lista categorias do usuário."""
    with db.read() as conn:
        return [dict(row) for row in fetch_categories_for_user(conn, user_id)]


def create_category(
    db: Database,
    user_id: str,
    name: str,
    *,
    kind: str = "both",
) -> dict[str, Any]:
    """Cadastra nova categoria para o usuário."""
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("Nome da categoria não pode ser vazio.")
    if kind not in {"expense", "income", "both"}:
        raise ValidationError("Tipo de categoria inválido.")

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM categories WHERE user_id = ? AND name = ? COLLATE NOCASE",
            (user_id, clean_name),
        ).fetchone()
        if existing is not None:
            return dict(existing)

        category_id = new_uuid()
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO categories (id, user_id, name, kind, is_default, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (category_id, user_id, clean_name, kind, now),
        )
        row = conn.execute(
            "SELECT * FROM categories WHERE id = ? AND user_id = ?",
            (category_id, user_id),
        ).fetchone()
        assert row is not None
        return dict(row)


def resolve_account_in_conn(
    conn: sqlite3.Connection,
    user_id: str,
    account_hint: str | None = None,
    *,
    account_id: str | None = None,
) -> sqlite3.Row | None:
    """Resolve conta do usuário por ID explícito, dica textual ou conta padrão."""
    if account_id is not None:
        acc = fetch_account_for_user(conn, user_id, account_id)
        if acc is None:
            raise NotFoundError("Conta não encontrada.")
        return acc

    accounts = fetch_accounts_for_user(conn, user_id)
    if account_hint:
        norm_hint = normalize_text(account_hint)
        exact = [acc for acc in accounts if normalize_text(acc["name"]) == norm_hint]
        if len(exact) == 1:
            return exact[0]
        partial = [
            acc
            for acc in accounts
            if norm_hint in normalize_text(acc["name"])
            or normalize_text(acc["name"]) in norm_hint
        ]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            names = ", ".join(acc["name"] for acc in partial)
            raise AmbiguityError(f"Encontrei mais de uma conta parecida: {names}.")
        raise NotFoundError(f"Conta '{account_hint}' não encontrada.")

    for acc in accounts:
        if acc["is_default"] == 1:
            return acc
    return accounts[0] if len(accounts) == 1 else None


def resolve_category_in_conn(
    conn: sqlite3.Connection,
    user_id: str,
    category_hint: str | None = None,
    *,
    category_id: str | None = None,
    description: str | None = None,
    fallback_to_others: bool = True,
) -> sqlite3.Row:
    """Resolve categoria do usuário, com match normalizado e fallback para Outros."""
    if category_id is not None:
        row = conn.execute(
            "SELECT * FROM categories WHERE id = ? AND user_id = ?",
            (category_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Categoria não encontrada.")
        return row

    categories = fetch_categories_for_user(conn, user_id)
    candidates = [hint for hint in (category_hint, description) if hint]

    for candidate in candidates:
        norm = normalize_text(candidate)
        for cat in categories:
            if normalize_text(cat["name"]) == norm:
                return cat
        for target_name, keywords in _CATEGORY_KEYWORDS.items():
            if any(kw in norm for kw in keywords):
                for cat in categories:
                    if normalize_text(cat["name"]) == normalize_text(target_name):
                        return cat

    if not fallback_to_others and category_hint:
        raise NotFoundError(f"Categoria '{category_hint}' não está cadastrada.")

    for cat in categories:
        if normalize_text(cat["name"]) == "outros":
            return cat

    # Garantia defensiva caso o usuário tenha apagado "Outros" no futuro.
    cat_id = new_uuid()
    conn.execute(
        """
        INSERT INTO categories (id, user_id, name, kind, is_default, created_at)
        VALUES (?, ?, 'Outros', 'both', 1, ?)
        """,
        (cat_id, user_id, utc_now_iso()),
    )
    row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
    assert row is not None
    return row


def create_event(
    db: Database,
    user_id: str,
    *,
    event_type: str,
    amount_minor: int,
    description: str,
    occurred_on: str,
    category_hint: str | None = None,
    category_id: str | None = None,
    account_hint: str | None = None,
    account_id: str | None = None,
    source: str = "manual",
    origin: str = "telegram_text",
    fallback_to_others: bool = True,
) -> EventRecord:
    """Cria lançamento financeiro e registra auditoria na mesma transação atômica."""
    if event_type not in {"expense", "income"}:
        raise ValidationError("Tipo de lançamento deve ser 'expense' ou 'income'.")
    if amount_minor <= 0:
        raise ValidationError("Valor do lançamento deve ser maior que zero.")
    clean_desc = description.strip()
    if not clean_desc:
        raise ValidationError("Descrição do lançamento é obrigatória.")

    with db.transaction() as conn:
        account_row = resolve_account_in_conn(
            conn, user_id, account_hint=account_hint, account_id=account_id
        )
        category_row = resolve_category_in_conn(
            conn,
            user_id,
            category_hint=category_hint,
            category_id=category_id,
            description=clean_desc,
            fallback_to_others=fallback_to_others,
        )

        event_id = new_uuid()
        now = utc_now_iso()
        resolved_account_id = account_row["id"] if account_row is not None else None
        conn.execute(
            """
            INSERT INTO financial_events (
                id, user_id, account_id, category_id, event_type,
                amount_minor, description, occurred_on, source, status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                event_id,
                user_id,
                resolved_account_id,
                category_row["id"],
                event_type,
                amount_minor,
                clean_desc,
                occurred_on,
                source,
                now,
                now,
            ),
        )
        row = fetch_event_for_user(conn, user_id, event_id)
        assert row is not None
        record_audit(
            conn,
            user_id=user_id,
            entity_type="financial_event",
            entity_id=event_id,
            action="create",
            origin=origin,
            after=dict(row),
        )
        return EventRecord.from_row(row)


def find_candidate_events(
    db: Database,
    user_id: str,
    *,
    target_hint: str | None = None,
    occurred_on: str | None = None,
    amount_minor: int | None = None,
    limit: int = 10,
) -> list[EventRecord]:
    """Busca lançamentos ativos do usuário para edição ou cancelamento."""
    with db.read() as conn:
        query = """
            SELECT fe.*, c.name AS category_name, a.name AS account_name
            FROM financial_events fe
            JOIN categories c ON c.id = fe.category_id
            LEFT JOIN accounts a ON a.id = fe.account_id
            WHERE fe.user_id = ? AND fe.status = 'active'
        """
        params: list[Any] = [user_id]
        if occurred_on:
            query += " AND fe.occurred_on = ?"
            params.append(occurred_on)
        if amount_minor is not None:
            query += " AND fe.amount_minor = ?"
            params.append(amount_minor)
        query += " ORDER BY fe.occurred_on DESC, fe.created_at DESC LIMIT 50"
        rows = conn.execute(query, params).fetchall()

    events = [EventRecord.from_row(row) for row in rows]
    if target_hint:
        norm_target = normalize_text(target_hint)
        filtered = [
            ev
            for ev in events
            if norm_target in normalize_text(ev.description)
            or norm_target in normalize_text(ev.category_name)
        ]
        return filtered[:limit]
    return events[:limit]


def get_event(db: Database, user_id: str, event_id: str) -> EventRecord:
    """Retorna lançamento do usuário ou levanta NotFoundError."""
    with db.read() as conn:
        row = fetch_event_for_user(conn, user_id, event_id)
        if row is None:
            raise NotFoundError("Lançamento não encontrado.")
        return EventRecord.from_row(row)


def edit_event(
    db: Database,
    user_id: str,
    event_id: str,
    *,
    amount_minor: int | None = None,
    category_id: str | None = None,
    category_hint: str | None = None,
    account_id: str | None | object = _UNSET,
    account_hint: str | None = None,
    description: str | None = None,
    occurred_on: str | None = None,
    origin: str = "telegram_edit",
) -> EventRecord:
    """Atualiza lançamento em financial_events gravando antes/depois em audit_logs."""
    if amount_minor is not None and amount_minor <= 0:
        raise ValidationError("Valor do lançamento deve ser maior que zero.")

    with db.transaction() as conn:
        before_row = fetch_event_for_user(conn, user_id, event_id)
        if before_row is None:
            raise NotFoundError("Lançamento não encontrado.")
        if before_row["status"] != "active":
            raise ValidationError("Não é possível editar um lançamento cancelado.")

        new_amount = amount_minor if amount_minor is not None else before_row["amount_minor"]
        new_desc = description.strip() if description is not None else before_row["description"]
        if not new_desc:
            raise ValidationError("Descrição não pode ficar vazia.")
        new_date = occurred_on if occurred_on is not None else before_row["occurred_on"]

        if category_id is not None or category_hint is not None:
            cat_row = resolve_category_in_conn(
                conn,
                user_id,
                category_hint=category_hint,
                category_id=category_id,
                description=new_desc,
                fallback_to_others=True,
            )
            new_category_id = cat_row["id"]
        else:
            new_category_id = before_row["category_id"]

        if account_id is not _UNSET or account_hint is not None:
            if account_id is None:
                new_account_id = None
            else:
                explicit_acc_id = None if account_id is _UNSET else str(account_id)
                acc_row = resolve_account_in_conn(
                    conn, user_id, account_hint=account_hint, account_id=explicit_acc_id
                )
                new_account_id = acc_row["id"] if acc_row is not None else None
        else:
            new_account_id = before_row["account_id"]

        now = utc_now_iso()
        conn.execute(
            """
            UPDATE financial_events
            SET amount_minor = ?, category_id = ?, account_id = ?,
                description = ?, occurred_on = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                new_amount,
                new_category_id,
                new_account_id,
                new_desc,
                new_date,
                now,
                event_id,
                user_id,
            ),
        )
        after_row = fetch_event_for_user(conn, user_id, event_id)
        assert after_row is not None
        record_audit(
            conn,
            user_id=user_id,
            entity_type="financial_event",
            entity_id=event_id,
            action="update",
            origin=origin,
            before=dict(before_row),
            after=dict(after_row),
        )
        return EventRecord.from_row(after_row)


def cancel_event(
    db: Database,
    user_id: str,
    event_id: str,
    *,
    is_undo: bool = False,
    origin: str = "telegram_cancel",
) -> EventRecord:
    """Cancela lançamento por status preservando histórico e auditoria."""
    with db.transaction() as conn:
        before_row = fetch_event_for_user(conn, user_id, event_id)
        if before_row is None:
            raise NotFoundError("Lançamento não encontrado.")
        if before_row["status"] == "cancelled":
            raise ValidationError("Lançamento já está cancelado.")

        now = utc_now_iso()
        conn.execute(
            """
            UPDATE financial_events
            SET status = 'cancelled', updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (now, event_id, user_id),
        )
        after_row = fetch_event_for_user(conn, user_id, event_id)
        assert after_row is not None
        record_audit(
            conn,
            user_id=user_id,
            entity_type="financial_event",
            entity_id=event_id,
            action="undo" if is_undo else "cancel",
            origin=origin,
            before=dict(before_row),
            after=dict(after_row),
        )
        return EventRecord.from_row(after_row)
