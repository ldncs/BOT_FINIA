"""Testes de relatórios e critério de saldo estimado vs. completo (CT-09)."""

from __future__ import annotations

from finia.ai.schemas import AIResponse, ParsedAction
from finia.db.connection import Database
from finia.domain.ledger import (
    cancel_event,
    create_event,
    list_accounts,
    set_account_balance_meta,
)
from finia.domain.reports import get_account_balances, summarize_period
from finia.identity.service import UserProfile
from finia.imports.service import stage_import
from finia.telegram.orchestrator import Orchestrator
from tests.conftest import FakeAIParser


def test_ct09_estimated_balance_until_initial_and_full_statement_are_set(
    db: Database, user_a: UserProfile
) -> None:
    acc = list_accounts(db, user_a.id)[0]
    create_event(
        db,
        user_a.id,
        event_type="income",
        amount_minor=100_000,
        description="Salário",
        occurred_on="2026-12-01",
        account_id=acc["id"],
    )
    create_event(
        db,
        user_a.id,
        event_type="expense",
        amount_minor=25_000,
        description="Mercado",
        occurred_on="2026-12-01",
        account_id=acc["id"],
    )

    parser = FakeAIParser(
        scripted={"Qual meu saldo?": AIResponse(actions=[ParsedAction(intent="query_balance")])}
    )
    orch = Orchestrator(db, parser)
    reply_est = orch.handle_text(user_a, "Qual meu saldo?")
    assert "R$ 750,00" in reply_est.text
    assert "estimado" in reply_est.text.lower()

    # Informa saldo inicial, mas ainda sem extrato completo -> continua estimado
    set_account_balance_meta(db, user_a.id, acc["id"], initial_balance_minor=50_000)
    bal_partial = get_account_balances(db, user_a.id)
    assert bal_partial.total_balance_minor == 125_000
    assert bal_partial.is_estimated is True

    # Marca extrato completo -> deixa de ser estimado
    set_account_balance_meta(db, user_a.id, acc["id"], has_full_statement=True)
    bal_full = get_account_balances(db, user_a.id)
    assert bal_full.total_balance_minor == 125_000
    assert bal_full.is_estimated is False
    reply_full = orch.handle_text(user_a, "Qual meu saldo?")
    assert "estimado" not in reply_full.text.lower()


def test_staging_and_cancelled_events_do_not_enter_totals(
    db: Database, user_a: UserProfile
) -> None:
    acc = list_accounts(db, user_a.id)[0]
    ev1 = create_event(
        db,
        user_a.id,
        event_type="expense",
        amount_minor=4200,
        description="Almoço",
        occurred_on="2026-12-01",
        account_id=acc["id"],
    )
    ev2 = create_event(
        db,
        user_a.id,
        event_type="expense",
        amount_minor=1800,
        description="Café",
        occurred_on="2026-12-01",
        account_id=acc["id"],
    )
    cancel_event(db, user_a.id, ev2.id)

    # Staging não confirmado não entra nos totais (RN-12)
    stage_import(
        db,
        user_a.id,
        acc["id"],
        file_name="staging.csv",
        raw_bytes=b"data,descricao,valor\n01/12/2026,Compra Staging,-99.00\n",
    )

    summary = summarize_period(db, user_a.id, start_date="2026-12-01", end_date="2026-12-31")
    assert summary.total_expense_minor == 4200
    assert summary.event_count == 1
    assert ev1.amount_minor == 4200
