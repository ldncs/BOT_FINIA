"""Ponto de entrada do bot FINIA em long polling."""

from __future__ import annotations

import logging

from finia.ai.client import GroqParser
from finia.config import load_settings
from finia.db.connection import Database
from finia.telegram.handlers import build_application
from finia.telegram.orchestrator import Orchestrator


def main() -> None:
    """Inicializa migrações, dependências e inicia o bot no Telegram."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = load_settings()
    if not settings.telegram_bot_token:
        raise RuntimeError(
            "Token do Telegram não configurado (TELEGRAM_BOT_TOKEN ou BOT_ID no .env)."
        )
    if not settings.groq_api_key:
        raise RuntimeError(
            "Chave da Groq não configurada (GROQ_API_KEY ou API_GROq no .env)."
        )

    db = Database(settings.database_path)
    db.migrate()

    ai_parser = GroqParser(api_key=settings.groq_api_key, model=settings.groq_model)
    orchestrator = Orchestrator(
        db=db,
        ai_parser=ai_parser,
        max_import_file_bytes=settings.max_import_file_bytes,
        state_ttl_minutes=settings.conversation_ttl_minutes,
    )
    app = build_application(settings, db, orchestrator)
    logging.getLogger(__name__).info("FINIA iniciado em long polling.")
    try:
        app.run_polling(drop_pending_updates=False)
    finally:
        db.close()


if __name__ == "__main__":
    main()
