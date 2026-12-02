"""Handlers do python-telegram-bot em conversa privada com long polling."""

from __future__ import annotations

import logging
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from finia.config import Settings
from finia.db.connection import Database
from finia.domain.errors import FiniaError
from finia.domain.ledger import (
    create_account,
    create_category,
    format_brl,
    list_accounts,
    list_categories,
)
from finia.identity.service import (
    UserProfile,
    ensure_user,
    register_telegram_update,
    update_timezone,
)
from finia.state.conversation import clear_state
from finia.telegram.orchestrator import Orchestrator, OrchestratorReply

logger = logging.getLogger(__name__)


def build_application(
    settings: Settings,
    db: Database,
    orchestrator: Orchestrator,
) -> Application:
    """Constrói a aplicação python-telegram-bot com handlers privados."""
    app = Application.builder().token(settings.telegram_bot_token).build()
    app.bot_data["settings"] = settings
    app.bot_data["db"] = db
    app.bot_data["orchestrator"] = orchestrator

    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", cmd_start, filters=private))
    app.add_handler(CommandHandler("ajuda", cmd_help, filters=private))
    app.add_handler(CommandHandler("help", cmd_help, filters=private))
    app.add_handler(CommandHandler("contas", cmd_accounts, filters=private))
    app.add_handler(CommandHandler("categorias", cmd_categories, filters=private))
    app.add_handler(CommandHandler("saldo", cmd_balance, filters=private))
    app.add_handler(CommandHandler("resumo", cmd_summary, filters=private))
    app.add_handler(CommandHandler("fuso", cmd_timezone, filters=private))
    app.add_handler(CommandHandler("importar", cmd_import, filters=private))
    app.add_handler(CommandHandler("cancelar_acao", cmd_cancel_action, filters=private))
    app.add_handler(CallbackQueryHandler(on_callback_query))
    app.add_handler(MessageHandler(private & filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text))
    return app


def _authorize_and_dedup(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> UserProfile | None:
    if update.effective_user is None or update.effective_chat is None:
        return None
    if update.effective_chat.type != "private":
        return None

    db: Database = context.bot_data["db"]
    settings: Settings = context.bot_data["settings"]
    tg_user = update.effective_user

    if not register_telegram_update(db, update.update_id, tg_user.id):
        return None

    return ensure_user(
        db,
        telegram_user_id=tg_user.id,
        display_name=tg_user.full_name,
        default_timezone=settings.default_timezone,
    )


def _to_markup(reply: OrchestratorReply) -> InlineKeyboardMarkup | None:
    if not reply.buttons:
        return None
    keyboard = [
        [InlineKeyboardButton(btn.label, callback_data=btn.callback_data) for btn in row]
        for row in reply.buttons
    ]
    return InlineKeyboardMarkup(keyboard)


async def _send_reply(update: Update, reply: OrchestratorReply) -> None:
    if update.message is not None:
        await update.message.reply_text(
            reply.text,
            parse_mode="Markdown",
            reply_markup=_to_markup(reply),
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    status_line = (
        "Criei sua *Conta Principal* e suas categorias padrão."
        if user.created_now
        else "Sua conta já está ativa."
    )
    await update.message.reply_text(
        f"Olá! Eu sou o *FINIA*, seu assistente financeiro pessoal.\n{status_line}\n\n"
        "Você pode conversar normalmente:\n"
        "• `Gastei 42 reais no almoço`\n"
        "• `Recebi 2000 de salário`\n"
        "• `Quanto gastei no mercado?`\n"
        "• `Qual meu saldo?`\n"
        "• Enviar um arquivo `.csv` ou `.ofx`\n\n"
        "Comandos: /contas, /categorias, /saldo, /resumo, /importar, /fuso, /ajuda",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    await update.message.reply_text(
        "*Comandos disponíveis:*\n"
        "/contas — listar contas e configurar saldo inicial/extrato completo\n"
        "/contas criar <nome> — criar nova conta\n"
        "/categorias — listar categorias\n"
        "/categorias criar <nome> — criar categoria\n"
        "/saldo — consultar saldo atual\n"
        "/resumo — resumo do mês\n"
        "/importar — iniciar importação CSV/OFX\n"
        "/fuso <America/Sao_Paulo> — consultar ou alterar fuso horário\n"
        "/cancelar_acao — limpar conversa pendente",
        parse_mode="Markdown",
    )


async def cmd_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    db: Database = context.bot_data["db"]
    args = context.args or []

    if len(args) >= 2 and args[0].lower() == "criar":
        name = " ".join(args[1:])
        try:
            acc = create_account(db, user.id, name)
            await update.message.reply_text(
                f"✅ Conta *{acc['name']}* criada.", parse_mode="Markdown"
            )
        except FiniaError as exc:
            await update.message.reply_text(f"⚠️ {exc}")
        return

    accounts = list_accounts(db, user.id)
    lines = ["🏦 *Suas contas:*"]
    keyboard: list[list[InlineKeyboardButton]] = []
    for acc in accounts:
        init_txt = (
            format_brl(acc["initial_balance_minor"])
            if acc["initial_balance_minor"] is not None
            else "não informado"
        )
        full_txt = "sim" if acc["has_full_statement"] else "não"
        lines.append(
            f"• *{acc['name']}* — saldo inicial: {init_txt} | extrato completo: {full_txt}"
        )
        keyboard.append(
            [
                InlineKeyboardButton(
                    f"Saldo inicial ({acc['name']})", callback_data=f"acc_bal:{acc['id']}"
                ),
                InlineKeyboardButton(
                    "Alternar extrato completo", callback_data=f"acc_full:{acc['id']}"
                ),
            ]
        )
    lines.append("\nPara criar outra conta: `/contas criar Nubank`")
    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None,
    )


async def cmd_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    db: Database = context.bot_data["db"]
    args = context.args or []

    if len(args) >= 2 and args[0].lower() == "criar":
        name = " ".join(args[1:])
        try:
            cat = create_category(db, user.id, name)
            await update.message.reply_text(
                f"✅ Categoria *{cat['name']}* pronta para uso.", parse_mode="Markdown"
            )
        except FiniaError as exc:
            await update.message.reply_text(f"⚠️ {exc}")
        return

    cats = list_categories(db, user.id)
    lines = ["🏷️ *Suas categorias:*"] + [f"• {c['name']}" for c in cats]
    lines.append("\nPara criar nova: `/categorias criar Pets`")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None:
        return
    orchestrator: Orchestrator = context.bot_data["orchestrator"]
    from finia.ai.schemas import ParsedAction

    reply = orchestrator._execute_single_action(user, ParsedAction(intent="query_balance"))
    await _send_reply(update, reply)


async def cmd_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None:
        return
    orchestrator: Orchestrator = context.bot_data["orchestrator"]
    from finia.ai.schemas import ParsedAction

    reply = orchestrator._execute_single_action(
        user, ParsedAction(intent="query_summary", date_reference="this_month")
    )
    await _send_reply(update, reply)


async def cmd_timezone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    db: Database = context.bot_data["db"]
    args = context.args or []
    if not args:
        await update.message.reply_text(
            f"🕒 Seu fuso horário atual é `{user.timezone}`.\n"
            "Para alterar: `/fuso America/Sao_Paulo`",
            parse_mode="Markdown",
        )
        return
    try:
        tz = update_timezone(db, user.id, args[0])
        await update.message.reply_text(f"✅ Fuso atualizado para `{tz}`.", parse_mode="Markdown")
    except FiniaError as exc:
        await update.message.reply_text(f"⚠️ {exc}")


async def cmd_import(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    db: Database = context.bot_data["db"]
    accounts = list_accounts(db, user.id)
    if not accounts:
        await update.message.reply_text(
            "Crie uma conta antes com `/contas criar Nome`.", parse_mode="Markdown"
        )
        return
    buttons = [
        [InlineKeyboardButton(acc["name"], callback_data=f"imp_ac:{acc['id']}")]
        for acc in accounts
    ]
    await update.message.reply_text(
        "Escolha a conta para receber o extrato CSV ou OFX:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def cmd_cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None:
        return
    db: Database = context.bot_data["db"]
    clear_state(db, user.id)
    await update.message.reply_text("Contexto pendente limpo.")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None or not update.message.text:
        return
    orchestrator: Orchestrator = context.bot_data["orchestrator"]
    reply = orchestrator.handle_text(user, update.message.text)
    await _send_reply(update, reply)


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = _authorize_and_dedup(update, context)
    if user is None or update.message is None or update.message.document is None:
        return

    settings: Settings = context.bot_data["settings"]
    orchestrator: Orchestrator = context.bot_data["orchestrator"]
    doc = update.message.document
    file_name = doc.file_name or "extrato.csv"

    ext = Path(file_name).suffix.lower()
    if ext not in {".csv", ".ofx"}:
        await update.message.reply_text("Formato inválido. Envie um arquivo `.csv` ou `.ofx`.")
        return
    if doc.file_size and doc.file_size > settings.max_import_file_bytes:
        await update.message.reply_text("Arquivo muito grande para importação.")
        return

    tg_file = await doc.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())
    reply = orchestrator.handle_document(user, file_name=file_name, raw_bytes=raw_bytes)
    await _send_reply(update, reply)


async def on_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.data is None:
        return
    user = _authorize_and_dedup(update, context)
    if user is None:
        await query.answer()
        return
    await query.answer()
    orchestrator: Orchestrator = context.bot_data["orchestrator"]
    reply = orchestrator.handle_callback(user, query.data)
    await query.edit_message_text(
        reply.text,
        parse_mode="Markdown",
        reply_markup=_to_markup(reply),
    )
