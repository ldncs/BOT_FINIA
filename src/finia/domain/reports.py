"""Consultas de totais, categorias e cálculo de saldo (estimado vs. completo)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from finia.db.connection import Database
from finia.db.repositories import fetch_accounts_for_user
from finia.domain.ledger import normalize_text


@dataclass(frozen=True)
class CategoryTotal:
    category_name: str
    event_type: str
    total_minor: int
    count: int


@dataclass(frozen=True)
class PeriodSummary:
    start_date: str | None
    end_date: str | None
    total_expense_minor: int
    total_income_minor: int
    net_minor: int
    event_count: int
    by_category: list[CategoryTotal]


@dataclass(frozen=True)
class AccountBalance:
    account_id: str | None
    account_name: str
    initial_balance_minor: int | None
    has_full_statement: bool
    income_minor: int
    expense_minor: int
    balance_minor: int
    is_estimated: bool


@dataclass(frozen=True)
class BalanceReport:
    accounts: list[AccountBalance]
    total_balance_minor: int
    is_estimated: bool


def summarize_period(
    db: Database,
    user_id: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    category_hint: str | None = None,
    account_hint: str | None = None,
) -> PeriodSummary:
    """Agrupa despesas e receitas ativas do usuário por período e filtros opcionais."""
    with db.read() as conn:
        query = """
            SELECT fe.event_type, fe.amount_minor, c.name AS category_name, a.name AS account_name
            FROM financial_events fe
            JOIN categories c ON c.id = fe.category_id
            LEFT JOIN accounts a ON a.id = fe.account_id
            WHERE fe.user_id = ? AND fe.status = 'active'
        """
        params: list[Any] = [user_id]
        if start_date:
            query += " AND fe.occurred_on >= ?"
            params.append(start_date)
        if end_date:
            query += " AND fe.occurred_on <= ?"
            params.append(end_date)

        rows = conn.execute(query, params).fetchall()

    norm_cat = normalize_text(category_hint) if category_hint else None
    norm_acc = normalize_text(account_hint) if account_hint else None

    filtered_rows = []
    for row in rows:
        if norm_cat:
            cat_norm = normalize_text(row["category_name"])
            if norm_cat not in cat_norm and cat_norm not in norm_cat:
                continue
        if norm_acc:
            acc_name = row["account_name"] or ""
            acc_norm = normalize_text(acc_name)
            if norm_acc not in acc_norm and acc_norm not in norm_acc:
                continue
        filtered_rows.append(row)

    total_expense = 0
    total_income = 0
    grouped: dict[tuple[str, str], list[int]] = {}
    for row in filtered_rows:
        amt = int(row["amount_minor"])
        etype = row["event_type"]
        if etype == "expense":
            total_expense += amt
        else:
            total_income += amt
        key = (row["category_name"], etype)
        grouped.setdefault(key, []).append(amt)

    by_category = [
        CategoryTotal(
            category_name=cat_name,
            event_type=etype,
            total_minor=sum(amounts),
            count=len(amounts),
        )
        for (cat_name, etype), amounts in sorted(
            grouped.items(), key=lambda item: sum(item[1]), reverse=True
        )
    ]

    return PeriodSummary(
        start_date=start_date,
        end_date=end_date,
        total_expense_minor=total_expense,
        total_income_minor=total_income,
        net_minor=total_income - total_expense,
        event_count=len(filtered_rows),
        by_category=by_category,
    )


def get_account_balances(
    db: Database,
    user_id: str,
    *,
    account_hint: str | None = None,
) -> BalanceReport:
    """Calcula saldo por conta indicando estimado quando faltar saldo inicial/extrato."""
    with db.read() as conn:
        accounts = fetch_accounts_for_user(conn, user_id)
        agg_rows = conn.execute(
            """
            SELECT account_id, event_type, SUM(amount_minor) AS total_minor
            FROM financial_events
            WHERE user_id = ? AND status = 'active'
            GROUP BY account_id, event_type
            """,
            (user_id,),
        ).fetchall()

    totals_by_acc: dict[str | None, dict[str, int]] = {}
    for row in agg_rows:
        acc_id = row["account_id"]
        totals_by_acc.setdefault(acc_id, {"income": 0, "expense": 0})
        totals_by_acc[acc_id][row["event_type"]] = int(row["total_minor"] or 0)

    norm_hint = normalize_text(account_hint) if account_hint else None
    balances: list[AccountBalance] = []

    for acc in accounts:
        if norm_hint and norm_hint not in normalize_text(acc["name"]):
            continue
        acc_id = acc["id"]
        income = totals_by_acc.get(acc_id, {}).get("income", 0)
        expense = totals_by_acc.get(acc_id, {}).get("expense", 0)
        initial = acc["initial_balance_minor"]
        has_full = bool(acc["has_full_statement"])
        is_estimated = not (initial is not None and has_full)
        bal = (int(initial) if initial is not None else 0) + income - expense
        balances.append(
            AccountBalance(
                account_id=acc_id,
                account_name=acc["name"],
                initial_balance_minor=initial,
                has_full_statement=has_full,
                income_minor=income,
                expense_minor=expense,
                balance_minor=bal,
                is_estimated=is_estimated,
            )
        )

    # Inclui lançamentos sem conta vinculada quando consulta for geral.
    if not norm_hint and None in totals_by_acc:
        unassigned = totals_by_acc[None]
        inc = unassigned.get("income", 0)
        exp = unassigned.get("expense", 0)
        if inc or exp:
            balances.append(
                AccountBalance(
                    account_id=None,
                    account_name="Sem conta vinculada",
                    initial_balance_minor=None,
                    has_full_statement=False,
                    income_minor=inc,
                    expense_minor=exp,
                    balance_minor=inc - exp,
                    is_estimated=True,
                )
            )

    total_balance = sum(b.balance_minor for b in balances)
    overall_estimated = True if not balances else any(b.is_estimated for b in balances)
    return BalanceReport(
        accounts=balances,
        total_balance_minor=total_balance,
        is_estimated=overall_estimated,
    )
