"""Configurações da aplicação carregadas via variáveis de ambiente."""

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configurações principais do bot e persistência."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    telegram_bot_token: str = Field(
        default="",
        validation_alias=AliasChoices("TELEGRAM_BOT_TOKEN", "BOT_ID"),
    )
    groq_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GROQ_API_KEY", "API_GROq", "API_GROQ"),
    )
    groq_model: str = Field(default="llama-3.3-70b-versatile")
    database_path: Path = Field(default=Path("data/finia.db"))
    default_timezone: str = Field(default="America/Sao_Paulo")
    max_import_file_bytes: int = Field(default=2 * 1024 * 1024)
    conversation_ttl_minutes: int = Field(default=15)


def load_settings() -> Settings:
    """Carrega e retorna as configurações do ambiente."""
    return Settings()
