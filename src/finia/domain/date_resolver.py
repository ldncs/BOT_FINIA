"""Resolução de datas e períodos respeitando o fuso horário do usuário."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from finia.domain.errors import ValidationError


def local_today(tz_name: str, now_utc: datetime | None = None) -> date:
    """Retorna a data local atual no fuso horário do usuário."""
    current = now_utc or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(ZoneInfo(tz_name)).date()


def resolve_occurred_date(
    date_reference: str | None,
    tz_name: str,
    now_utc: datetime | None = None,
) -> str:
    """Converte referência textual ou ISO em data local YYYY-MM-DD."""
    today = local_today(tz_name, now_utc)
    if not date_reference:
        return today.isoformat()

    ref = date_reference.strip().lower()
    if ref in {"today", "hoje"}:
        return today.isoformat()
    if ref in {"yesterday", "ontem"}:
        return (today - timedelta(days=1)).isoformat()
    if ref in {"anteontem", "day_before_yesterday"}:
        return (today - timedelta(days=2)).isoformat()

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ref):
        return date.fromisoformat(ref).isoformat()

    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", ref):
        day, month, year = map(int, ref.split("/"))
        return date(year, month, day).isoformat()

    raise ValidationError(f"Data não reconhecida: '{date_reference}'.")


def resolve_period(
    date_reference: str | None,
    tz_name: str,
    now_utc: datetime | None = None,
) -> tuple[str | None, str | None, str]:
    """Resolve período de consulta retornando (start_date, end_date, rótulo)."""
    today = local_today(tz_name, now_utc)
    if not date_reference:
        start = today.replace(day=1)
        return start.isoformat(), today.isoformat(), "neste mês"

    ref = date_reference.strip().lower()
    if ref in {"all", "tudo", "geral"}:
        return None, None, "no total"
    if ref in {"today", "hoje"}:
        iso = today.isoformat()
        return iso, iso, "hoje"
    if ref in {"yesterday", "ontem"}:
        iso = (today - timedelta(days=1)).isoformat()
        return iso, iso, "ontem"
    if ref in {"this_month", "este_mes", "mes_atual"}:
        start = today.replace(day=1)
        return start.isoformat(), today.isoformat(), "neste mês"
    if ref in {"last_month", "mes_passado"}:
        first_this_month = today.replace(day=1)
        last_prev = first_this_month - timedelta(days=1)
        first_prev = last_prev.replace(day=1)
        return first_prev.isoformat(), last_prev.isoformat(), "no mês passado"
    if ref in {"last_7_days", "ultimos_7_dias"}:
        start = today - timedelta(days=6)
        return start.isoformat(), today.isoformat(), "nos últimos 7 dias"
    if ref in {"this_week", "esta_semana"}:
        start = today - timedelta(days=today.weekday())
        return start.isoformat(), today.isoformat(), "nesta semana"

    single = resolve_occurred_date(date_reference, tz_name, now_utc)
    return single, single, f"em {single}"
