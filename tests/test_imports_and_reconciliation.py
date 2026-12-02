"""Testes de importação OFX/CSV, deduplicação (CT-05), conciliação (CT-06) e erro (CT-07)."""

from __future__ import annotations

from pathlib import Path

import pytest

from finia.ai.schemas import AIResponse, ParsedAction
from finia.db.connection import Database
from finia.domain.errors import ValidationError
from finia.domain.ledger import create_event, find_candidate_events, list_accounts
from finia.domain.reports import summarize_period
from finia.identity.service import UserProfile
from finia.imports.service import (
    commit_import,
    resolve_ambiguous_row,
    stage_import,
)
from finia.telegram.orchestrator import Orchestrator
from tests.conftest import FakeAIParser

SAMPLE_OFX = b"""OFXHEADER:100
<OFX>
  <BANKMSGSRSV1>
    <STMTTRNRS>
      <STMTRS>
        <BANKTRANLIST>
          <STMTTRN>
            <TRNTYPE>DEBIT
            <DTPOSTED>20261201120000
            <TRNAMT>-45.50
            <FITID>FIT-100
            <MEMO>PADARIA BOM DIA
          </STMTTRN>
          <STMTTRN>
            <TRNTYPE>CREDIT
            <DTPOSTED>20261201140000
            <TRNAMT>150.00
            <FITID>FIT-101
            <MEMO>REEMBOLSO
          </STMTTRN>
        </BANKTRANLIST>
      </STMTRS>
    </STMTTRNRS>
  </BANKMSGSRSV1>
</OFX>
"""


def test_ct05_reimport_same_ofx_produces_zero_duplicates(
    db: Database, user_a: UserProfile
) -> None:
    acc = list_accounts(db, user_a.id)[0]
    preview1 = stage_import(
        db, user_a.id, acc["id"], file_name="extrato.ofx", raw_bytes=SAMPLE_OFX
    )
    assert len(preview1.new_rows) == 2
    assert len(preview1.duplicate_rows) == 0

    summary1 = commit_import(db, user_a.id, preview1.batch_id)
    assert summary1.imported_count == 2

    # Re-confirmar o mesmo lote é idempotente (RN-16)
    summary1_again = commit_import(db, user_a.id, preview1.batch_id)
    assert summary1_again.already_confirmed is True

    # Reimportar o mesmo OFX classifica tudo como duplicate
    preview2 = stage_import(
        db, user_a.id, acc["id"], file_name="extrato2.ofx", raw_bytes=SAMPLE_OFX
    )
    assert len(preview2.new_rows) == 0
    assert len(preview2.duplicate_rows) == 2
    summary2 = commit_import(db, user_a.id, preview2.batch_id)
    assert summary2.imported_count == 0
    assert len(find_candidate_events(db, user_a.id)) == 2


def test_ct06_manual_event_suggests_reconciliation_without_duplicating_total(
    db: Database, user_a: UserProfile
) -> None:
    acc = list_accounts(db, user_a.id)[0]
    manual_ev = create_event(
        db,
        user_a.id,
        event_type="expense",
        amount_minor=4550,
        description="Padaria manual",
        occurred_on="2026-12-01",
        account_id=acc["id"],
    )

    preview = stage_import(
        db, user_a.id, acc["id"], file_name="extrato.ofx", raw_bytes=SAMPLE_OFX
    )
    assert len(preview.ambiguous_rows) == 1
    assert len(preview.new_rows) == 1
    amb = preview.ambiguous_rows[0]
    assert manual_ev.id in amb.candidate_event_ids

    # Sem decidir linha ambígua, commit exige escolha (RN-17)
    with pytest.raises(ValidationError):
        commit_import(db, user_a.id, preview.batch_id)

    resolve_ambiguous_row(
        db,
        user_a.id,
        preview.batch_id,
        amb.id,
        resolution="reconcile",
        matched_event_id=manual_ev.id,
    )
    summary = commit_import(db, user_a.id, preview.batch_id)
    assert summary.reconciled_count == 1
    assert summary.imported_count == 1

    # Total de despesas deve contar R$ 45,50 uma única vez
    period = summarize_period(db, user_a.id, start_date="2026-12-01", end_date="2026-12-31")
    assert period.total_expense_minor == 4550
    assert period.total_income_minor == 15000


def test_ct07_csv_with_invalid_row_isolates_error_and_imports_valid_rows(
    db: Database, user_a: UserProfile
) -> None:
    acc = list_accounts(db, user_a.id)[0]
    csv_data = (
        "data;descricao;valor\n"
        "01/12/2026;Cafe;-12,00\n"
        "01/12/2026;Cafe;-12,00\n"
        "data-invalida;Linha Quebrada;-50,00\n"
        "02/12/2026;Mercado;-80,00\n"
    ).encode("latin-1")

    preview = stage_import(
        db, user_a.id, acc["id"], file_name="banco.csv", raw_bytes=csv_data
    )
    # Duas compras iguais no mesmo dia não são deduplicadas entre si (RN-15)
    assert len(preview.new_rows) == 3
    assert len(preview.invalid_rows) == 1
    assert "Linha 4" in (preview.invalid_rows[0].error_reason or "")

    # Antes de confirmar, nada foi gravado
    assert len(find_candidate_events(db, user_a.id)) == 0

    summary = commit_import(db, user_a.id, preview.batch_id)
    assert summary.imported_count == 3
    assert summary.skipped_count == 1

    period = summarize_period(db, user_a.id, start_date="2026-12-01", end_date="2026-12-31")
    assert period.total_expense_minor == 10400  # 12 + 12 + 80

    # Reimportar o mesmo CSV reconhece as 3 linhas válidas como repetidas
    preview_again = stage_import(
        db, user_a.id, acc["id"], file_name="banco.csv", raw_bytes=csv_data
    )
    assert len(preview_again.new_rows) == 0
    assert len(preview_again.duplicate_rows) == 3
    assert len(preview_again.invalid_rows) == 1


def test_demo_files_and_orchestrator_document_callbacks(
    db: Database, user_a: UserProfile
) -> None:
    orch = Orchestrator(db, FakeAIParser(scripted={}))
    root = Path(__file__).resolve().parent.parent

    csv_bytes = (root / "examples" / "extrato_demo.csv").read_bytes()
    csv_reply = orch.handle_document(user_a, file_name="extrato_demo.csv", raw_bytes=csv_bytes)
    assert "Novos: 5" in csv_reply.text
    assert "Inválidos (isolados): 1" in csv_reply.text

    confirm_cb = csv_reply.buttons[0][0].callback_data
    assert confirm_cb.startswith("imp_ok:")
    done_reply = orch.handle_callback(user_a, confirm_cb)
    assert "Novos lançamentos gravados: 5" in done_reply.text

    ofx_bytes = (root / "examples" / "extrato_demo.ofx").read_bytes()
    ofx_reply = orch.handle_document(user_a, file_name="extrato_demo.ofx", raw_bytes=ofx_bytes)
    assert "Novos: 3" in ofx_reply.text

    # Re-confirmar via callback é seguro
    done_ofx = orch.handle_callback(user_a, ofx_reply.buttons[0][0].callback_data)
    assert "Novos lançamentos gravados: 3" in done_ofx.text
    assert len(AIResponse(actions=[ParsedAction(intent="help")]).actions) == 1
