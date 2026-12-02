"""Serviços de onboarding, fuso horário e idempotência de updates do Telegram."""

from __future__ import annotations

from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from finia.db.connection import Database, new_uuid, utc_now_iso
from finia.db.repositories import fetch_user_by_id, fetch_user_by_telegram_id
from finia.domain.errors import NotFoundError, ValidationError

DEFAULT_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Alimentação", "expense"),
    ("Mercado", "expense"),
    ("Transporte", "expense"),
    ("Moradia", "expense"),
    ("Saúde", "expense"),
    ("Lazer", "expense"),
    ("Salário", "income"),
    ("Outros", "both"),
)


@dataclass(frozen=True)
class UserProfile:
    """Representação enxuta do usuário autenticado."""

    id: str
    telegram_user_id: int
    display_name: str | None
    timezone: str
    created_now: bool = False


def ensure_user(
    db: Database,
    telegram_user_id: int,
    display_name: str | None = None,
    default_timezone: str = "America/Sao_Paulo",
) -> UserProfile:
    """Vincula telegram_user_id a um usuário interno, criando conta e categorias padrão."""
    with db.transaction() as conn:
        existing = fetch_user_by_telegram_id(conn, telegram_user_id)
        if existing is not None:
            return UserProfile(
                id=existing["id"],
                telegram_user_id=telegram_user_id,
                display_name=existing["display_name"],
                timezone=existing["timezone"],
                created_now=False,
            )

        _validate_timezone(default_timezone)
        now = utc_now_iso()
        user_id = new_uuid()
        conn.execute(
            "INSERT INTO users (id, display_name, timezone, created_at) VALUES (?, ?, ?, ?)",
            (user_id, display_name, default_timezone, now),
        )
        conn.execute(
            """
            INSERT INTO telegram_identities (telegram_user_id, user_id, created_at)
            VALUES (?, ?, ?)
            """,
            (telegram_user_id, user_id, now),
        )
        conn.execute(
            """
            INSERT INTO accounts (
                id, user_id, name, initial_balance_minor,
                has_full_statement, is_default, is_active, created_at
            ) VALUES (?, ?, ?, NULL, 0, 1, 1, ?)
            """,
            (new_uuid(), user_id, "Conta Principal", now),
        )
        for cat_name, kind in DEFAULT_CATEGORIES:
            conn.execute(
                """
                INSERT INTO categories (id, user_id, name, kind, is_default, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (new_uuid(), user_id, cat_name, kind, now),
            )
        return UserProfile(
            id=user_id,
            telegram_user_id=telegram_user_id,
            display_name=display_name,
            timezone=default_timezone,
            created_now=True,
        )


def update_timezone(db: Database, user_id: str, tz_name: str) -> str:
    """Valida e atualiza o fuso horário do usuário."""
    _validate_timezone(tz_name)
    with db.transaction() as conn:
        user = fetch_user_by_id(conn, user_id)
        if user is None:
            raise NotFoundError("Usuário não encontrado.")
        conn.execute("UPDATE users SET timezone = ? WHERE id = ?", (tz_name, user_id))
    return tz_name


def register_telegram_update(db: Database, update_id: int, telegram_user_id: int) -> bool:
    """Registra update_id para idempotência; retorna False se já processado."""
    with db.transaction() as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO telegram_updates (update_id, telegram_user_id, processed_at)
            VALUES (?, ?, ?)
            """,
            (update_id, telegram_user_id, utc_now_iso()),
        )
        return cursor.rowcount == 1


def _validate_timezone(tz_name: str) -> None:
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValidationError(
            f"Fuso horário inválido: '{tz_name}'. Use formato IANA, ex.: America/Sao_Paulo."
        ) from exc
