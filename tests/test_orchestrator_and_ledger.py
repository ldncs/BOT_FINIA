"""Testes do orquestrador, registro direto (CT-03), esclarecimento (CT-04) e auditoria (CT-08)."""

from __future__ import annotations

import json

from finia.ai.schemas import AIResponse, ParsedAction
from finia.db.connection import Database
from finia.domain.audit import list_audit_logs
from finia.domain.ledger import find_candidate_events, get_event
from finia.identity.service import UserProfile
from finia.telegram.orchestrator import Orchestrator
from tests.conftest import FakeAIParser


def test_ct03_complete_message_saves_directly_with_edit_undo_buttons(
    db: Database, user_a: UserProfile
) -> None:
    parser = FakeAIParser(
        scripted={
            "Gastei 42 no almoço": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=4200,
                        description="almoço",
                        category_hint="Alimentação",
                        date_reference="today",
                    )
                ]
            )
        }
    )
    orch = Orchestrator(db, parser)
    reply = orch.handle_text(user_a, "Gastei 42 no almoço")

    assert "R$ 42,00" in reply.text
    assert "Alimentação" in reply.text
    labels = [btn.label for row in reply.buttons for btn in row]
    assert "✏️ Editar" in labels
    assert "↩️ Desfazer" in labels

    events = find_candidate_events(db, user_a.id)
    assert len(events) == 1
    assert events[0].amount_minor == 4200
    assert events[0].account_name == "Conta Principal"


def test_ct04_incomplete_message_asks_clarification_before_saving(
    db: Database, user_a: UserProfile
) -> None:
    parser = FakeAIParser(
        scripted={
            "Gastei 40": AIResponse(
                actions=[
                    ParsedAction(
                        intent="clarify",
                        amount_minor=4000,
                        missing_fields=["description"],
                        clarification_question=(
                            "O que você comprou ou onde foi esse gasto de R$ 40,00?"
                        ),
                    )
                ]
            ),
            "no uber": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        description="uber",
                        category_hint="Transporte",
                    )
                ]
            ),
        }
    )
    orch = Orchestrator(db, parser)

    first_reply = orch.handle_text(user_a, "Gastei 40")
    assert "R$ 40,00" in first_reply.text
    assert find_candidate_events(db, user_a.id) == []

    second_reply = orch.handle_text(user_a, "no uber")
    assert "R$ 40,00" in second_reply.text
    assert "Transporte" in second_reply.text
    events = find_candidate_events(db, user_a.id)
    assert len(events) == 1
    assert events[0].amount_minor == 4000
    assert events[0].description == "uber"


def test_multiple_expenses_in_single_message_and_ai_failure_safety(
    db: Database, user_a: UserProfile
) -> None:
    parser = FakeAIParser(
        scripted={
            "Gastei 20 no café e 35 no almoço": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=2000,
                        description="café",
                        category_hint="Alimentação",
                    ),
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=3500,
                        description="almoço",
                        category_hint="Alimentação",
                    ),
                ]
            )
        }
    )
    orch = Orchestrator(db, parser)
    reply = orch.handle_text(user_a, "Gastei 20 no café e 35 no almoço")
    assert "R$ 20,00" in reply.text
    assert "R$ 35,00" in reply.text
    assert len(find_candidate_events(db, user_a.id)) == 2

    failing_orch = Orchestrator(db, FakeAIParser(scripted={}, fail=True))
    err_reply = failing_orch.handle_text(user_a, "Gastei 50 no cinema")
    assert "indisponível" in err_reply.text.lower()
    assert len(find_candidate_events(db, user_a.id)) == 2


def test_ct08_edit_and_undo_preserve_audit_history(
    db: Database, user_a: UserProfile
) -> None:
    parser = FakeAIParser(
        scripted={
            "Gastei 38 no uber": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=3800,
                        description="uber",
                        category_hint="Transporte",
                    )
                ]
            ),
            "O Uber foi 28, não 38": AIResponse(
                actions=[
                    ParsedAction(
                        intent="edit_event",
                        target_hint="uber",
                        new_amount_minor=2800,
                    )
                ]
            ),
        }
    )
    orch = Orchestrator(db, parser)
    orch.handle_text(user_a, "Gastei 38 no uber")
    ev = find_candidate_events(db, user_a.id)[0]

    # Edição via linguagem natural pede confirmação e atualiza com before/after
    confirm_reply = orch.handle_text(user_a, "O Uber foi 28, não 38")
    assert "Confirmar alteração" in confirm_reply.text
    edited_reply = orch.handle_callback(user_a, "confirm_edit")
    assert "R$ 28,00" in edited_reply.text

    updated = get_event(db, user_a.id, ev.id)
    assert updated.amount_minor == 2800

    # Desfazer altera status para cancelled sem deletar registro
    undo_reply = orch.handle_callback(user_a, f"undo:{ev.id}")
    assert "desfeito" in undo_reply.text.lower()
    cancelled = get_event(db, user_a.id, ev.id)
    assert cancelled.status == "cancelled"

    logs = list_audit_logs(db, user_a.id, entity_id=ev.id)
    actions = [log["action"] for log in logs]
    assert set(actions) == {"create", "update", "undo"}

    update_log = next(log for log in logs if log["action"] == "update")
    assert json.loads(update_log["before_json"])["amount_minor"] == 3800
    assert json.loads(update_log["after_json"])["amount_minor"] == 2800


def test_ambiguous_edit_lists_candidates_and_unknown_category_prompts(
    db: Database, user_a: UserProfile
) -> None:
    parser = FakeAIParser(
        scripted={
            "Gastei 15 no uber": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=1500,
                        description="uber trabalho",
                        category_hint="Transporte",
                    )
                ]
            ),
            "Gastei 22 no uber": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=2200,
                        description="uber casa",
                        category_hint="Transporte",
                    )
                ]
            ),
            "Corrija o Uber": AIResponse(
                actions=[ParsedAction(intent="edit_event", target_hint="uber")]
            ),
            "Gastei 80 na ração": AIResponse(
                actions=[
                    ParsedAction(
                        intent="create_expense",
                        amount_minor=8000,
                        description="ração",
                        category_hint="Pets",
                    )
                ]
            ),
        }
    )
    orch = Orchestrator(db, parser)
    orch.handle_text(user_a, "Gastei 15 no uber")
    orch.handle_text(user_a, "Gastei 22 no uber")

    list_reply = orch.handle_text(user_a, "Corrija o Uber")
    assert "Qual deseja editar?" in list_reply.text
    assert len(list_reply.buttons) == 2

    # Usuário escolhe o primeiro candidato pelo número e altera o valor
    pick_reply = orch.handle_text(user_a, "1")
    assert "O que deseja alterar?" in pick_reply.text

    # Categoria desconhecida solicita confirmação antes de criar ou usar Outros
    cat_reply = orch.handle_text(user_a, "Gastei 80 na ração")
    assert "Pets" in cat_reply.text
    saved_pet = orch.handle_callback(user_a, "cat_new:create")
    assert "Pets" in saved_pet.text
    assert "R$ 80,00" in saved_pet.text
