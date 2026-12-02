"""Cliente Groq para extração estruturada validada por Pydantic v2."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from groq import Groq, GroqError
from pydantic import ValidationError as PydanticValidationError

from finia.ai.prompts import build_system_prompt
from finia.ai.schemas import AIResponse
from finia.domain.errors import AIUnavailableError


class AIParser(Protocol):
    """Contrato para extratores de intenção (Groq ou stub de testes)."""

    def parse(
        self,
        message_text: str,
        *,
        local_today: str,
        categories: Sequence[str],
        accounts: Sequence[str],
        pending_context: str | None = None,
    ) -> AIResponse: ...


class GroqParser:
    """Implementação do extrator usando a API da Groq com JSON mode + Pydantic."""

    def __init__(self, api_key: str, model: str = "llama-3.3-70b-versatile") -> None:
        if not api_key:
            raise AIUnavailableError("Chave da API Groq não configurada.")
        self._client = Groq(api_key=api_key, timeout=20.0)
        self._model = model

    def parse(
        self,
        message_text: str,
        *,
        local_today: str,
        categories: Sequence[str],
        accounts: Sequence[str],
        pending_context: str | None = None,
    ) -> AIResponse:
        system_prompt = build_system_prompt(
            local_today=local_today,
            categories=categories,
            accounts=accounts,
            pending_context=pending_context,
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": message_text},
        ]

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                completion = self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,
                    temperature=0.0,
                    response_format={"type": "json_object"},
                )
                raw_content = completion.choices[0].message.content or ""
                return AIResponse.model_validate_json(raw_content)
            except (GroqError, TimeoutError, OSError) as exc:
                raise AIUnavailableError(
                    "Serviço de IA temporariamente indisponível. Nenhum dado foi gravado."
                ) from exc
            except (PydanticValidationError, ValueError, IndexError) as exc:
                last_error = exc
                if attempt == 0:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "O JSON anterior falhou na validação do schema. "
                                f"Erro: {exc}. Corrija e retorne APENAS o JSON válido."
                            ),
                        }
                    )
        raise AIUnavailableError(
            "Não foi possível interpretar a resposta da IA com segurança. Tente reformular."
        ) from last_error
