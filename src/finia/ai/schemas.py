"""Schemas Pydantic v2 para saída estruturada da IA."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

IntentType = Literal[
    "create_expense",
    "create_income",
    "query_summary",
    "query_balance",
    "edit_event",
    "cancel_event",
    "clarify",
    "help",
]


class ParsedAction(BaseModel):
    """Ação financeira extraída pela IA a partir da mensagem do usuário."""

    intent: IntentType
    amount_minor: int | None = Field(
        default=None,
        description="Valor em centavos (inteiro positivo). Ex.: R$ 42,50 -> 4250.",
    )
    currency: str = Field(default="BRL")
    description: str | None = Field(
        default=None,
        description="Descrição curta do gasto ou receita, ex.: 'almoço', 'salário', 'uber'.",
    )
    category_hint: str | None = Field(
        default=None,
        description="Nome aproximado da categoria sugerida, ex.: 'Alimentação', 'Mercado'.",
    )
    account_hint: str | None = Field(
        default=None,
        description="Nome da conta somente se o usuário citou explicitamente; caso contrário null.",
    )
    date_reference: str | None = Field(
        default=None,
        description=(
            "Data ou período: 'today', 'yesterday', 'YYYY-MM-DD', "
            "'this_month', 'last_month', 'last_7_days', 'this_week', 'all'."
        ),
    )
    target_hint: str | None = Field(
        default=None,
        description="Trecho para localizar lançamento existente em edição/cancelamento.",
    )
    new_amount_minor: int | None = Field(
        default=None,
        description="Novo valor em centavos ao editar um lançamento.",
    )
    new_category_hint: str | None = Field(
        default=None,
        description="Nova categoria sugerida ao editar um lançamento.",
    )
    new_description: str | None = Field(
        default=None,
        description="Nova descrição ao editar um lançamento.",
    )
    new_date_reference: str | None = Field(
        default=None,
        description="Nova data ao editar um lançamento.",
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Campos obrigatórios ausentes, ex.: ['description'] ou ['amount_minor'].",
    )
    clarification_question: str | None = Field(
        default=None,
        description="Pergunta objetiva ao usuário quando faltar informação ou houver ambiguidade.",
    )

    @field_validator("amount_minor", "new_amount_minor")
    @classmethod
    def _validate_positive_minor(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("Valores monetários em centavos devem ser positivos.")
        return value

    @field_validator("currency")
    @classmethod
    def _validate_currency(cls, value: str) -> str:
        return (value or "BRL").upper()


class AIResponse(BaseModel):
    """Envelope de saída da IA suportando uma ou múltiplas intenções por mensagem."""

    actions: list[ParsedAction] = Field(min_length=1)
