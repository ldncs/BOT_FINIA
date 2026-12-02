"""Testes de onboarding, idempotência do Telegram (CT-01) e isolamento (CT-02)."""

from __future__ import annotations

import pytest

from finia.db.connection import Database
from finia.domain.errors import NotFoundError
from finia.domain.ledger import (
    cancel_event,
    create_account,
    create_event,
    edit_event,
    get_event,
    list_accounts,
    list_categories,
)
from finia.identity.service import UserProfile, ensure_user, register_telegram_update
from finia.imports.service import commit_import, stage_import


def test_onboarding_creates_default_account_and_categories(db: Database) -> None:
    profile = ensure_user(db, telegram_user_id=999, display_name="Tester")
    assert profile.created_now is True

    accounts = list_accounts(db, profile.id)
    assert len(accounts) == 1
    assert accounts[0]["name"] == "Conta Principal"
    assert accounts[0]["is_default"] == 1

    categories = {c["name"] for c in list_categories(db, profile.id)}
    assert {"Alimentação", "Mercado", "Transporte", "Salário", "Outros"}.issubset(categories)

    # Chamada repetida reutiliza o mesmo usuário
    again = ensure_user(db, telegram_user_id=999, display_name="Tester")
    assert again.id == profile.id
    assert again.created_now is False


def test_ct01_telegram_update_idempotency(db: Database) -> None:
    assert register_telegram_update(db, update_id=55501, telegram_user_id=1001) is True
    assert register_telegram_update(db, update_id=55501, telegram_user_id=1001) is False


def test_ct02_user_b_cannot_read_edit_cancel_or_import_user_a_data(
    db: Database, user_a: UserProfile, user_b: UserProfile
) -> None:
    acc_a = create_account(db, user_a.id, "Carteira A")
    ev_a = create_event(
        db,
        user_a.id,
        event_type="expense",
        amount_minor=4200,
        description="Almoço",
        occurred_on="2026-12-01",
        account_id=acc_a["id"],
    )

    with pytest.raises(NotFoundError):
        get_event(db, user_b.id, ev_a.id)

    with pytest.raises(NotFoundError):
        edit_event(db, user_b.id, ev_a.id, amount_minor=1000)

    with pytest.raises(NotFoundError):
        cancel_event(db, user_b.id, ev_a.id)

    csv_bytes = b"data,descricao,valor\n01/12/2026,Teste,-10.00\n"
    with pytest.raises(NotFoundError):
        stage_import(db, user_b.id, acc_a["id"], file_name="x.csv", raw_bytes=csv_bytes)

    preview = stage_import(
        db,
        user_a.id,
        acc_a["id"],
        file_name="ok.csv",
        raw_bytes=csv_bytes,
    )
    with pytest.raises(NotFoundError):
        commit_import(db, user_b.id, preview.batch_id)
