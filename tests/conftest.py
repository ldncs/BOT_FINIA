"""Fixtures compartilhadas para os testes do FINIA."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest

from finia.ai.schemas import AIResponse, ParsedAction
from finia.db.connection import Database
from finia.domain.errors import AIUnavailableError
from finia.identity.service import UserProfile, ensure_user


@dataclass
class FakeAIParser:
    """Stub determinístico para simular respostas estruturadas da Groq."""

    scripted: dict[str, AIResponse]
    fail: bool = False

    def parse(
        self,
        message_text: str,
        *,
        local_today: str,
        categories: Sequence[str],
        accounts: Sequence[str],
        pending_context: str | None = None,
    ) -> AIResponse:
        if self.fail:
            raise AIUnavailableError("API de IA indisponível (simulação).")
        if message_text in self.scripted:
            return self.scripted[message_text]
        return AIResponse(
            actions=[
                ParsedAction(
                    intent="clarify",
                    clarification_question="Não entendi, pode detalhar?",
                )
            ]
        )


@pytest.fixture
def db() -> Iterator[Database]:
    """Banco SQLite em memória migrado para cada teste."""
    database = Database(":memory:")
    database.migrate()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def user_a(db: Database) -> UserProfile:
    return ensure_user(db, telegram_user_id=1001, display_name="Alice")


@pytest.fixture
def user_b(db: Database) -> UserProfile:
    return ensure_user(db, telegram_user_id=2002, display_name="Bob")
