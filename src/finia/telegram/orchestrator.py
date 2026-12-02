"""Orquestrador conversacional desacoplado do transporte Telegram."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from finia.ai.client import AIParser
from finia.ai.schemas import ParsedAction
from finia.db.connection import Database
from finia.db.repositories import fetch_event_for_user
from finia.domain.date_resolver import local_today, resolve_occurred_date, resolve_period
from finia.domain.errors import AIUnavailableError, FiniaError, NotFoundError, ValidationError
from finia.domain.ledger import (
    _CATEGORY_KEYWORDS,
    EventRecord,
    cancel_event,
    create_category,
    create_event,
    edit_event,
    find_candidate_events,
    format_brl,
    get_event,
    list_accounts,
    list_categories,
    normalize_text,
    set_account_balance_meta,
)
from finia.domain.reports import get_account_balances, summarize_period
from finia.identity.service import UserProfile
from finia.imports.models import ImportPreview
from finia.imports.service import (
    cancel_import,
    commit_import,
    resolve_ambiguous_row,
    stage_import,
)
from finia.state.conversation import ConversationState, clear_state, get_state, set_state


@dataclass(frozen=True)
class ActionButton:
    """Botão inline abstrato para resposta no Telegram."""

    label: str
    callback_data: str


@dataclass(frozen=True)
class OrchestratorReply:
    """Resposta estruturada produzida pelo orquestrador."""

    text: str
    buttons: list[list[ActionButton]] = field(default_factory=list)


class Orchestrator:
    """Coordena IA, estado conversacional no SQLite, domínio e importações."""

    def __init__(
        self,
        db: Database,
        ai_parser: AIParser,
        *,
        max_import_file_bytes: int = 2 * 1024 * 1024,
        state_ttl_minutes: int = 15,
    ) -> None:
        self.db = db
        self.ai_parser = ai_parser
        self.max_import_file_bytes = max_import_file_bytes
        self.state_ttl_minutes = state_ttl_minutes

    def handle_text(self, user: UserProfile, text: str) -> OrchestratorReply:
        """Processa mensagem de texto livre aplicando estado pendente ou IA."""
        clean = text.strip()
        if not clean:
            return OrchestratorReply("Envie uma mensagem em texto ou um arquivo CSV/OFX.")

        pending = get_state(self.db, user.id)
        if pending is not None:
            handled = self._handle_pending_state(user, pending, clean)
            if handled is not None:
                return handled

        return self._parse_and_execute(user, clean, pending_context=None)

    def handle_document(
        self,
        user: UserProfile,
        *,
        file_name: str,
        raw_bytes: bytes,
        account_id: str | None = None,
    ) -> OrchestratorReply:
        """Recebe arquivo CSV/OFX, escolhe conta (ou usa pendente) e exibe prévia."""
        target_account_id = account_id
        pending = get_state(self.db, user.id)
        if target_account_id is None and pending and pending.state_type == "await_import_file":
            target_account_id = pending.payload.get("account_id")
            clear_state(self.db, user.id)

        if target_account_id is None:
            accounts = list_accounts(self.db, user.id)
            if not accounts:
                return OrchestratorReply(
                    "Você não tem contas ativas. Use /contas para criar uma antes de importar."
                )
            if len(accounts) == 1:
                target_account_id = accounts[0]["id"]
            else:
                # Armazena decisão solicitando a conta via /importar ou conta padrão
                default_acc = next((a for a in accounts if a["is_default"] == 1), accounts[0])
                target_account_id = default_acc["id"]

        try:
            preview = stage_import(
                self.db,
                user.id,
                target_account_id,
                file_name=file_name,
                raw_bytes=raw_bytes,
                max_file_bytes=self.max_import_file_bytes,
            )
        except FiniaError as exc:
            return OrchestratorReply(f"Não foi possível analisar o arquivo: {exc}")

        return self._format_import_preview_reply(user.id, preview)

    def handle_callback(self, user: UserProfile, data: str) -> OrchestratorReply:
        """Processa cliques em botões inline respeitando isolamento por user_id."""
        try:
            if data.startswith("undo:"):
                event_id = data.split(":", 1)[1]
                ev = cancel_event(
                    self.db, user.id, event_id, is_undo=True, origin="telegram_undo_button"
                )
                return OrchestratorReply(
                    f"↩️ Lançamento desfeito: {ev.description} ({format_brl(ev.amount_minor)})."
                )

            if data.startswith("edit:"):
                event_id = data.split(":", 1)[1]
                ev = get_event(self.db, user.id, event_id)
                if ev.status != "active":
                    return OrchestratorReply("Este lançamento já foi cancelado.")
                return OrchestratorReply(
                    (
                        f"✏️ Editando: *{ev.description}* — {format_brl(ev.amount_minor)} "
                        f"({ev.category_name}, {ev.occurred_on}).\n"
                        "O que deseja alterar?"
                    ),
                    buttons=[
                        [
                            ActionButton("Valor", f"ed_f:amt:{ev.id}"),
                            ActionButton("Descrição", f"ed_f:desc:{ev.id}"),
                        ],
                        [
                            ActionButton("Categoria", f"ed_f:cat:{ev.id}"),
                            ActionButton("Data", f"ed_f:date:{ev.id}"),
                        ],
                        [ActionButton("❌ Cancelar edição", "ed_cancel")],
                    ],
                )

            if data.startswith("ed_f:"):
                _, field_name, event_id = data.split(":", 2)
                ev = get_event(self.db, user.id, event_id)
                set_state(
                    self.db,
                    user.id,
                    "edit_field_value",
                    {"event_id": ev.id, "field": field_name},
                    ttl_minutes=self.state_ttl_minutes,
                )
                prompts = {
                    "amt": f"Informe o novo valor para '{ev.description}' (ex.: 28,50):",
                    "desc": f"Informe a nova descrição para '{ev.description}':",
                    "cat": f"Informe a nova categoria para '{ev.description}':",
                    "date": f"Informe a nova data para '{ev.description}' (DD/MM/AAAA ou ontem):",
                }
                return OrchestratorReply(prompts.get(field_name, "Informe o novo valor:"))

            if data == "ed_cancel":
                clear_state(self.db, user.id)
                return OrchestratorReply("Edição cancelada.")

            if data == "confirm_edit":
                pending = get_state(self.db, user.id)
                if not pending or pending.state_type != "confirm_edit":
                    return OrchestratorReply("Nenhuma edição pendente para confirmar.")
                p = pending.payload
                clear_state(self.db, user.id)
                ev = edit_event(
                    self.db,
                    user.id,
                    p["event_id"],
                    amount_minor=p.get("amount_minor"),
                    description=p.get("description"),
                    category_hint=p.get("category_hint"),
                    occurred_on=p.get("occurred_on"),
                    origin="telegram_edit_confirmed",
                )
                return self._format_event_saved_reply(ev, prefix="✅ Lançamento atualizado:")

            if data.startswith("confirm_cancel:"):
                event_id = data.split(":", 1)[1]
                clear_state(self.db, user.id)
                ev = cancel_event(
                    self.db, user.id, event_id, is_undo=False, origin="telegram_cancel_confirmed"
                )
                return OrchestratorReply(
                    f"🗑️ Lançamento cancelado: {ev.description} ({format_brl(ev.amount_minor)})."
                )

            if data.startswith("pick_e:") or data.startswith("pick_c:"):
                is_edit = data.startswith("pick_e:")
                event_id = data.split(":", 1)[1]
                pending = get_state(self.db, user.id)
                if is_edit:
                    if pending and pending.state_type == "choose_event_edit":
                        patch = pending.payload.get("patch", {})
                        if any(patch.values()):
                            ev = get_event(self.db, user.id, event_id)
                            return self._ask_edit_confirmation(user.id, ev, patch)
                    clear_state(self.db, user.id)
                    return self.handle_callback(user, f"edit:{event_id}")
                ev = cancel_event(self.db, user.id, event_id, origin="telegram_cancel_pick")
                clear_state(self.db, user.id)
                return OrchestratorReply(
                    f"🗑️ Lançamento cancelado: {ev.description} ({format_brl(ev.amount_minor)})."
                )

            if data.startswith("cat_new:"):
                choice = data.split(":", 1)[1]
                pending = get_state(self.db, user.id)
                if not pending or pending.state_type != "confirm_category":
                    return OrchestratorReply("Nenhuma categoria pendente.")
                p = pending.payload
                clear_state(self.db, user.id)
                if choice == "create":
                    kind = "income" if p["event_type"] == "income" else "expense"
                    cat = create_category(self.db, user.id, p["category_hint"], kind=kind)
                    ev = create_event(
                        self.db,
                        user.id,
                        event_type=p["event_type"],
                        amount_minor=p["amount_minor"],
                        description=p["description"],
                        occurred_on=p["occurred_on"],
                        category_id=cat["id"],
                        account_hint=p.get("account_hint"),
                    )
                else:
                    ev = create_event(
                        self.db,
                        user.id,
                        event_type=p["event_type"],
                        amount_minor=p["amount_minor"],
                        description=p["description"],
                        occurred_on=p["occurred_on"],
                        category_hint="Outros",
                        account_hint=p.get("account_hint"),
                    )
                return self._format_event_saved_reply(ev)

            if data.startswith("imp_ac:"):
                account_id = data.split(":", 1)[1]
                accounts = {a["id"]: a["name"] for a in list_accounts(self.db, user.id)}
                if account_id not in accounts:
                    return OrchestratorReply("Conta não encontrada.")
                set_state(
                    self.db,
                    user.id,
                    "await_import_file",
                    {"account_id": account_id},
                    ttl_minutes=self.state_ttl_minutes,
                )
                return OrchestratorReply(
                    f"Conta selecionada: *{accounts[account_id]}*.\n"
                    "Agora envie o arquivo `.csv` ou `.ofx` aqui no chat."
                )

            if data.startswith("ir:"):
                _, row_id, action_code = data.split(":", 2)
                return self._handle_import_row_callback(user.id, row_id, action_code)

            if data.startswith("imp_ok:"):
                batch_id = data.split(":", 1)[1]
                summary = commit_import(self.db, user.id, batch_id)
                if summary.already_confirmed:
                    return OrchestratorReply("Este lote já havia sido confirmado anteriormente.")
                return OrchestratorReply(
                    "✅ Importação confirmada!\n"
                    f"• Novos lançamentos gravados: {summary.imported_count}\n"
                    f"• Conciliados com lançamentos manuais: {summary.reconciled_count}\n"
                    f"• Ignorados (repetidos/inválidos/pulados): {summary.skipped_count}"
                )

            if data.startswith("imp_no:"):
                batch_id = data.split(":", 1)[1]
                cancel_import(self.db, user.id, batch_id)
                return OrchestratorReply(
                    "Lote de importação cancelado. Nenhum lançamento foi gravado."
                )

            if data.startswith("acc_full:"):
                account_id = data.split(":", 1)[1]
                accounts = {a["id"]: a for a in list_accounts(self.db, user.id)}
                if account_id not in accounts:
                    return OrchestratorReply("Conta não encontrada.")
                current = bool(accounts[account_id]["has_full_statement"])
                updated = set_account_balance_meta(
                    self.db, user.id, account_id, has_full_statement=not current
                )
                flag_txt = (
                    "marcada como extrato completo"
                    if updated["has_full_statement"]
                    else "desmarcada (saldo estimado)"
                )
                return OrchestratorReply(f"Conta *{updated['name']}* {flag_txt}.")

            if data.startswith("acc_bal:"):
                account_id = data.split(":", 1)[1]
                accounts = {a["id"]: a for a in list_accounts(self.db, user.id)}
                if account_id not in accounts:
                    return OrchestratorReply("Conta não encontrada.")
                set_state(
                    self.db,
                    user.id,
                    "await_initial_balance",
                    {"account_id": account_id},
                    ttl_minutes=self.state_ttl_minutes,
                )
                return OrchestratorReply(
                    f"Informe o saldo inicial da conta *{accounts[account_id]['name']}* "
                    "(ex.: `1500,00` ou `0`):"
                )

            return OrchestratorReply("Ação não reconhecida ou expirada.")
        except FiniaError as exc:
            return OrchestratorReply(f"⚠️ {exc}")

    def _handle_pending_state(
        self,
        user: UserProfile,
        state: ConversationState,
        text: str,
    ) -> OrchestratorReply | None:
        if state.state_type == "edit_field_value":
            clear_state(self.db, user.id)
            event_id = state.payload["event_id"]
            field_name = state.payload["field"]
            try:
                if field_name == "amt":
                    ev = edit_event(
                        self.db,
                        user.id,
                        event_id,
                        amount_minor=_parse_pt_money_cents(text),
                        origin="telegram_edit_field",
                    )
                elif field_name == "desc":
                    ev = edit_event(
                        self.db, user.id, event_id, description=text, origin="telegram_edit_field"
                    )
                elif field_name == "cat":
                    ev = edit_event(
                        self.db, user.id, event_id, category_hint=text, origin="telegram_edit_field"
                    )
                elif field_name == "date":
                    resolved = resolve_occurred_date(text, user.timezone)
                    ev = edit_event(
                        self.db,
                        user.id,
                        event_id,
                        occurred_on=resolved,
                        origin="telegram_edit_field",
                    )
                else:
                    return OrchestratorReply("Campo inválido para edição.")
                return self._format_event_saved_reply(ev, prefix="✅ Lançamento atualizado:")
            except FiniaError as exc:
                return OrchestratorReply(f"⚠️ {exc}")

        if state.state_type == "await_initial_balance":
            clear_state(self.db, user.id)
            try:
                cents = _parse_pt_money_cents(text, allow_zero=True, allow_negative=True)
                acc = set_account_balance_meta(
                    self.db,
                    user.id,
                    state.payload["account_id"],
                    initial_balance_minor=cents,
                )
                return OrchestratorReply(
                    f"✅ Saldo inicial de *{acc['name']}* definido para {format_brl(cents)}."
                )
            except FiniaError as exc:
                return OrchestratorReply(f"⚠️ {exc}")

        if state.state_type == "clarify_create":
            clear_state(self.db, user.id)
            partial = state.payload
            pending_ctx = (
                f"Dados já informados pelo usuário: {json.dumps(partial, ensure_ascii=False)}. "
                "Complete os dados faltantes usando a nova mensagem."
            )
            return self._parse_and_execute(
                user, text, pending_context=pending_ctx, merge_partial=partial
            )

        if state.state_type in {"choose_event_edit", "choose_event_cancel"}:
            if text.isdigit():
                idx = int(text) - 1
                candidates = state.payload.get("candidate_ids", [])
                if 0 <= idx < len(candidates):
                    prefix = "pick_e" if state.state_type == "choose_event_edit" else "pick_c"
                    return self.handle_callback(user, f"{prefix}:{candidates[idx]}")
            clear_state(self.db, user.id)
            return None

        if state.state_type == "confirm_category":
            norm = normalize_text(text)
            if norm in {"sim", "s", "criar", "pode criar"}:
                return self.handle_callback(user, "cat_new:create")
            if norm in {"nao", "n", "outros"}:
                return self.handle_callback(user, "cat_new:others")
            clear_state(self.db, user.id)
            return None

        return None

    def _parse_and_execute(
        self,
        user: UserProfile,
        text: str,
        *,
        pending_context: str | None,
        merge_partial: dict[str, Any] | None = None,
    ) -> OrchestratorReply:
        categories = [c["name"] for c in list_categories(self.db, user.id)]
        accounts = [a["name"] for a in list_accounts(self.db, user.id)]
        today_str = local_today(user.timezone).isoformat()

        try:
            ai_result = self.ai_parser.parse(
                text,
                local_today=today_str,
                categories=categories,
                accounts=accounts,
                pending_context=pending_context,
            )
        except AIUnavailableError as exc:
            return OrchestratorReply(f"⚠️ {exc}")

        replies: list[str] = []
        buttons: list[list[ActionButton]] = []

        for idx, raw_action in enumerate(ai_result.actions):
            action = (
                _merge_partial_action(raw_action, merge_partial)
                if idx == 0 and merge_partial
                else raw_action
            )
            res = self._execute_single_action(user, action)
            replies.append(res.text)
            buttons.extend(res.buttons)

        return OrchestratorReply(text="\n\n".join(replies), buttons=buttons)

    def _execute_single_action(self, user: UserProfile, action: ParsedAction) -> OrchestratorReply:
        try:
            if action.intent == "help":
                return OrchestratorReply(
                    "Posso registrar gastos e receitas (ex.: \"Gastei 42 no almoço\"), "
                    "responder consultas (\"Quanto gastei no mercado?\", \"Qual meu saldo?\"), "
                    "corrigir lançamentos e importar extratos CSV/OFX."
                )

            if action.intent == "query_balance":
                report = get_account_balances(self.db, user.id, account_hint=action.account_hint)
                if not report.accounts:
                    return OrchestratorReply("Nenhuma conta encontrada.")
                lines = ["💰 *Saldo atual:*"]
                for acc in report.accounts:
                    est = " (estimado)" if acc.is_estimated else ""
                    lines.append(f"• {acc.account_name}: {format_brl(acc.balance_minor)}{est}")
                if len(report.accounts) > 1:
                    est_total = " (estimado)" if report.is_estimated else ""
                    lines.append(f"\n*Total:* {format_brl(report.total_balance_minor)}{est_total}")
                if report.is_estimated:
                    lines.append(
                        "\nℹ️ Saldo exibido como *estimado* porque falta saldo inicial e/ou "
                        "marcação de extrato completo em /contas."
                    )
                return OrchestratorReply("\n".join(lines))

            if action.intent == "query_summary":
                start_d, end_d, label = resolve_period(action.date_reference, user.timezone)
                summary = summarize_period(
                    self.db,
                    user.id,
                    start_date=start_d,
                    end_date=end_d,
                    category_hint=action.category_hint,
                    account_hint=action.account_hint,
                )
                if summary.event_count == 0:
                    return OrchestratorReply(f"Nenhum lançamento encontrado {label}.")
                lines = [
                    f"📊 *Resumo ({label}):*",
                    f"• Despesas: {format_brl(summary.total_expense_minor)}",
                    f"• Receitas: {format_brl(summary.total_income_minor)}",
                    (
                        f"• Resultado: {format_brl(summary.net_minor)} "
                        f"({summary.event_count} lançamento(s))"
                    ),
                ]
                if summary.by_category:
                    lines.append("\n*Por categoria:*")
                    for item in summary.by_category[:10]:
                        tipo = "Despesa" if item.event_type == "expense" else "Receita"
                        lines.append(
                            f"• {item.category_name} ({tipo}): "
                            f"{format_brl(item.total_minor)} ({item.count}x)"
                        )
                return OrchestratorReply("\n".join(lines))

            if action.intent in {"create_expense", "create_income", "clarify"}:
                return self._handle_create_or_clarify(user, action)

            if action.intent == "edit_event":
                return self._handle_edit_intent(user, action)

            if action.intent == "cancel_event":
                return self._handle_cancel_intent(user, action)

            return OrchestratorReply("Não entendi o pedido. Tente reformular.")
        except FiniaError as exc:
            return OrchestratorReply(f"⚠️ {exc}")

    def _handle_create_or_clarify(
        self, user: UserProfile, action: ParsedAction
    ) -> OrchestratorReply:
        missing = list(action.missing_fields)
        if action.amount_minor is None and "amount_minor" not in missing:
            missing.append("amount_minor")
        if not action.description and not action.category_hint and "description" not in missing:
            missing.append("description")

        if action.intent == "clarify" or missing:
            event_type = (
                "income"
                if action.intent == "create_income"
                else "expense"
            )
            set_state(
                self.db,
                user.id,
                "clarify_create",
                {
                    "intent": action.intent,
                    "event_type": event_type,
                    "amount_minor": action.amount_minor,
                    "description": action.description,
                    "category_hint": action.category_hint,
                    "account_hint": action.account_hint,
                    "date_reference": action.date_reference,
                },
                ttl_minutes=self.state_ttl_minutes,
            )
            question = action.clarification_question
            if not question:
                if "amount_minor" in missing and "description" in missing:
                    question = "Qual foi o valor e a descrição do lançamento?"
                elif "amount_minor" in missing:
                    question = "Qual foi o valor?"
                else:
                    question = "O que foi esse lançamento ou em qual categoria/local?"
            return OrchestratorReply(f"❓ {question}")

        event_type = "income" if action.intent == "create_income" else "expense"
        occurred_on = resolve_occurred_date(action.date_reference, user.timezone)
        description = (action.description or action.category_hint or "").strip()

        if action.category_hint and not self._category_exists_or_maps(
            user.id, action.category_hint
        ):
            set_state(
                self.db,
                user.id,
                "confirm_category",
                {
                    "event_type": event_type,
                    "amount_minor": action.amount_minor,
                    "description": description,
                    "occurred_on": occurred_on,
                    "category_hint": action.category_hint,
                    "account_hint": action.account_hint,
                },
                ttl_minutes=self.state_ttl_minutes,
            )
            return OrchestratorReply(
                f"A categoria *{action.category_hint}* não existe ainda. "
                "Deseja criá-la ou registrar em *Outros*?",
                buttons=[
                    [
                        ActionButton(f"Criar '{action.category_hint}'", "cat_new:create"),
                        ActionButton("Usar 'Outros'", "cat_new:others"),
                    ]
                ],
            )

        assert action.amount_minor is not None
        ev = create_event(
            self.db,
            user.id,
            event_type=event_type,
            amount_minor=action.amount_minor,
            description=description,
            occurred_on=occurred_on,
            category_hint=action.category_hint,
            account_hint=action.account_hint,
        )
        return self._format_event_saved_reply(ev)

    def _handle_edit_intent(self, user: UserProfile, action: ParsedAction) -> OrchestratorReply:
        occ_date = (
            resolve_occurred_date(action.date_reference, user.timezone)
            if action.date_reference
            else None
        )
        candidates = find_candidate_events(
            self.db,
            user.id,
            target_hint=action.target_hint or action.description,
            occurred_on=occ_date,
        )
        if not candidates:
            return OrchestratorReply("Não encontrei nenhum lançamento ativo correspondente.")

        patch = {
            "amount_minor": action.new_amount_minor,
            "description": action.new_description,
            "category_hint": action.new_category_hint,
            "occurred_on": (
                resolve_occurred_date(action.new_date_reference, user.timezone)
                if action.new_date_reference
                else None
            ),
        }

        if len(candidates) > 1:
            set_state(
                self.db,
                user.id,
                "choose_event_edit",
                {"candidate_ids": [c.id for c in candidates], "patch": patch},
                ttl_minutes=self.state_ttl_minutes,
            )
            lines = ["Encontrei mais de um lançamento. Qual deseja editar?"]
            btns: list[list[ActionButton]] = []
            for idx, ev in enumerate(candidates[:5], start=1):
                lines.append(
                    f"{idx}. {ev.description} — {format_brl(ev.amount_minor)} ({ev.occurred_on})"
                )
                btns.append(
                    [
                        ActionButton(
                            f"{idx}. {ev.description} ({format_brl(ev.amount_minor)})",
                            f"pick_e:{ev.id}",
                        )
                    ]
                )
            return OrchestratorReply("\n".join(lines), buttons=btns)

        ev = candidates[0]
        if any(patch.values()):
            return self._ask_edit_confirmation(user.id, ev, patch)
        return self.handle_callback(user, f"edit:{ev.id}")

    def _handle_cancel_intent(self, user: UserProfile, action: ParsedAction) -> OrchestratorReply:
        occ_date = (
            resolve_occurred_date(action.date_reference, user.timezone)
            if action.date_reference
            else None
        )
        candidates = find_candidate_events(
            self.db,
            user.id,
            target_hint=action.target_hint or action.description,
            occurred_on=occ_date,
        )
        if not candidates:
            return OrchestratorReply("Não encontrei nenhum lançamento ativo para cancelar.")

        if len(candidates) > 1:
            set_state(
                self.db,
                user.id,
                "choose_event_cancel",
                {"candidate_ids": [c.id for c in candidates]},
                ttl_minutes=self.state_ttl_minutes,
            )
            lines = ["Qual lançamento deseja cancelar?"]
            btns: list[list[ActionButton]] = []
            for idx, ev in enumerate(candidates[:5], start=1):
                lines.append(
                    f"{idx}. {ev.description} — {format_brl(ev.amount_minor)} ({ev.occurred_on})"
                )
                btns.append(
                    [
                        ActionButton(
                            f"Cancelar {idx}. {ev.description}",
                            f"pick_c:{ev.id}",
                        )
                    ]
                )
            return OrchestratorReply("\n".join(lines), buttons=btns)

        ev = candidates[0]
        return OrchestratorReply(
            f"Confirmar cancelamento de *{ev.description}* "
            f"({format_brl(ev.amount_minor)}, {ev.occurred_on})?",
            buttons=[
                [
                    ActionButton("✅ Confirmar cancelamento", f"confirm_cancel:{ev.id}"),
                    ActionButton("❌ Manter", "ed_cancel"),
                ]
            ],
        )

    def _ask_edit_confirmation(
        self, user_id: str, ev: EventRecord, patch: dict[str, Any]
    ) -> OrchestratorReply:
        set_state(
            self.db,
            user_id,
            "confirm_edit",
            {"event_id": ev.id, **patch},
            ttl_minutes=self.state_ttl_minutes,
        )
        changes: list[str] = []
        if patch.get("amount_minor"):
            changes.append(
                f"valor: {format_brl(ev.amount_minor)} → {format_brl(patch['amount_minor'])}"
            )
        if patch.get("description"):
            changes.append(f"descrição: {ev.description} → {patch['description']}")
        if patch.get("category_hint"):
            changes.append(f"categoria: {ev.category_name} → {patch['category_hint']}")
        if patch.get("occurred_on"):
            changes.append(f"data: {ev.occurred_on} → {patch['occurred_on']}")

        return OrchestratorReply(
            f"Confirmar alteração em *{ev.description}* ({ev.occurred_on})?\n• "
            + "\n• ".join(changes),
            buttons=[
                [
                    ActionButton("✅ Confirmar edição", "confirm_edit"),
                    ActionButton("❌ Cancelar", "ed_cancel"),
                ]
            ],
        )

    def _handle_import_row_callback(
        self, user_id: str, row_id: str, action_code: str
    ) -> OrchestratorReply:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM import_rows WHERE id = ? AND user_id = ?",
                (row_id, user_id),
            ).fetchone()
        if row is None:
            raise NotFoundError("Linha de importação não encontrada.")
        batch_id = row["batch_id"]
        candidates = json.loads(row["candidate_event_ids"]) if row["candidate_event_ids"] else []

        if action_code == "n":
            preview = resolve_ambiguous_row(
                self.db, user_id, batch_id, row_id, resolution="import_new"
            )
        elif action_code == "s":
            preview = resolve_ambiguous_row(
                self.db, user_id, batch_id, row_id, resolution="skip"
            )
        elif action_code.startswith("r"):
            idx = int(action_code[1:])
            if idx < 0 or idx >= len(candidates):
                raise ValidationError("Candidato inválido.")
            preview = resolve_ambiguous_row(
                self.db,
                user_id,
                batch_id,
                row_id,
                resolution="reconcile",
                matched_event_id=candidates[idx],
            )
        else:
            raise ValidationError("Ação de conciliação inválida.")

        return self._format_import_preview_reply(user_id, preview)

    def _format_import_preview_reply(
        self, user_id: str, preview: ImportPreview
    ) -> OrchestratorReply:
        lines = [
            f"📄 *Prévia de importação* — `{preview.file_name}` ({preview.account_name})",
            f"• Novos: {len(preview.new_rows)}",
            f"• Repetidos (ignorados): {len(preview.duplicate_rows)}",
            f"• Ambíguos (conciliação): {len(preview.ambiguous_rows)}",
            f"• Inválidos (isolados): {len(preview.invalid_rows)}",
        ]

        if preview.invalid_rows:
            lines.append("\n⚠️ *Linhas inválidas (não serão importadas):*")
            for inv in preview.invalid_rows[:5]:
                lines.append(f"• {inv.error_reason}")

        buttons: list[list[ActionButton]] = []
        pending_ambiguous = [r for r in preview.ambiguous_rows if r.resolution == "pending"]
        if pending_ambiguous:
            row = pending_ambiguous[0]
            lines.append(
                "\n🔎 *Possível conciliação encontrada:*\n"
                f"Extrato (linha {row.row_index}): {row.description} — "
                f"{format_brl(row.amount_minor or 0)} em {row.occurred_on}"
            )
            with self.db.read() as conn:
                for idx, ev_id in enumerate(row.candidate_event_ids[:3]):
                    ev_row = fetch_event_for_user(conn, user_id, ev_id)
                    if ev_row:
                        lines.append(
                            f"  Manual: {ev_row['description']} — "
                            f"{format_brl(ev_row['amount_minor'])} ({ev_row['occurred_on']})"
                        )
                        buttons.append(
                            [
                                ActionButton(
                                    f"🔗 Conciliar c/ {ev_row['description'][:18]}",
                                    f"ir:{row.id}:r{idx}",
                                )
                            ]
                        )
            buttons.append(
                [
                    ActionButton("➕ Importar como novo", f"ir:{row.id}:n"),
                    ActionButton("⏭️ Ignorar linha", f"ir:{row.id}:s"),
                ]
            )
            buttons.append([ActionButton("❌ Cancelar lote", f"imp_no:{preview.batch_id}")])
            return OrchestratorReply("\n".join(lines), buttons=buttons)

        if preview.new_rows or any(
            r.resolution in {"import_new", "reconcile"} for r in preview.ambiguous_rows
        ):
            lines.append("\nDeseja confirmar a gravação dos lançamentos válidos?")
            buttons.append(
                [
                    ActionButton("✅ Confirmar importação", f"imp_ok:{preview.batch_id}"),
                    ActionButton("❌ Cancelar", f"imp_no:{preview.batch_id}"),
                ]
            )
        else:
            lines.append("\nNão há linhas válidas novas ou pendentes para importar.")
            buttons.append([ActionButton("Fechar/Cancelar lote", f"imp_no:{preview.batch_id}")])

        return OrchestratorReply("\n".join(lines), buttons=buttons)

    def _format_event_saved_reply(
        self, ev: EventRecord, *, prefix: str | None = None
    ) -> OrchestratorReply:
        icon = "💸" if ev.event_type == "expense" else "💵"
        title = prefix or f"{icon} Registrado:"
        acc = ev.account_name or "Sem conta"
        text = (
            f"{title}\n"
            f"• {ev.description}: *{format_brl(ev.amount_minor)}*\n"
            f"• Categoria: {ev.category_name} | Conta: {acc}\n"
            f"• Data: {ev.occurred_on}"
        )
        return OrchestratorReply(
            text=text,
            buttons=[
                [
                    ActionButton("✏️ Editar", f"edit:{ev.id}"),
                    ActionButton("↩️ Desfazer", f"undo:{ev.id}"),
                ]
            ],
        )

    def _category_exists_or_maps(self, user_id: str, category_hint: str) -> bool:
        norm = normalize_text(category_hint)
        if norm == "outros":
            return True
        cats = list_categories(self.db, user_id)
        if any(normalize_text(c["name"]) == norm for c in cats):
            return True
        return any(any(kw in norm for kw in kws) for kws in _CATEGORY_KEYWORDS.values())


def _merge_partial_action(
    new_action: ParsedAction, partial: dict[str, Any]
) -> ParsedAction:
    """Combina campos salvos anteriormente com os campos extraídos da resposta do usuário."""
    intent = new_action.intent
    if intent == "clarify":
        intent = partial.get("intent") or "create_expense"
        if intent == "clarify":
            intent = "create_expense"
    return ParsedAction(
        intent=intent,
        amount_minor=new_action.amount_minor or partial.get("amount_minor"),
        currency=new_action.currency,
        description=new_action.description or partial.get("description"),
        category_hint=new_action.category_hint or partial.get("category_hint"),
        account_hint=new_action.account_hint or partial.get("account_hint"),
        date_reference=new_action.date_reference or partial.get("date_reference"),
        missing_fields=[],
        clarification_question=None,
    )


def _parse_pt_money_cents(
    raw: str, *, allow_zero: bool = False, allow_negative: bool = False
) -> int:
    s = re.sub(r"[R$\s]", "", raw.strip(), flags=re.IGNORECASE)
    neg = False
    if s.startswith("-"):
        neg = True
        s = s[1:]
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        dec = Decimal(s)
    except InvalidOperation as exc:
        raise ValidationError("Valor inválido. Exemplo: 42,50") from exc
    cents = int((dec * 100).to_integral_value())
    if neg:
        cents = -cents
    if cents < 0 and not allow_negative:
        raise ValidationError("O valor deve ser positivo.")
    if cents == 0 and not allow_zero:
        raise ValidationError("O valor deve ser maior que zero.")
    return cents
