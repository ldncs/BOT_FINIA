"""Parsers para arquivos OFX (SGML/XML) e CSV com isolamento de linhas inválidas."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from finia.domain.errors import ValidationError
from finia.domain.ledger import normalize_text
from finia.imports.models import ParsedImportRow

_DATE_COLS = {"data", "date", "dt", "data_lancamento", "datalancamento", "occurred_on"}
_DESC_COLS = {"descricao", "description", "historico", "memo", "lancamento", "titulo", "title"}
_AMOUNT_COLS = {"valor", "amount", "quantia", "value"}
_CREDIT_COLS = {"credito", "credit", "entrada"}
_DEBIT_COLS = {"debito", "debit", "saida"}
_TYPE_COLS = {"tipo", "type", "natureza"}
_FITID_COLS = {"fitid", "id_transacao", "identificador"}


def decode_bytes(raw_bytes: bytes) -> str:
    """Decodifica bytes de extrato testando UTF-8 (com BOM) e Latin-1."""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValidationError("Não foi possível decodificar o arquivo como texto UTF-8 ou Latin-1.")


def parse_ofx(raw_bytes: bytes) -> list[ParsedImportRow]:
    """Extrai transações de arquivos OFX SGML 1.x ou XML 2.x."""
    text = decode_bytes(raw_bytes)
    if "<OFX" not in text.upper():
        raise ValidationError("Arquivo OFX inválido: tag <OFX> não encontrada.")

    blocks = _extract_stmttrn_blocks(text)
    if not blocks:
        raise ValidationError("Arquivo OFX não possui transações (<STMTTRN>).")

    rows: list[ParsedImportRow] = []
    for idx, block in enumerate(blocks, start=1):
        fields = _parse_ofx_tags(block)
        raw_json = json.dumps(fields, ensure_ascii=False)
        fitid = (fields.get("FITID") or "").strip() or None
        dt_raw = (fields.get("DTPOSTED") or "").strip()
        amt_raw = (fields.get("TRNAMT") or "").strip()
        desc = (fields.get("MEMO") or fields.get("NAME") or "").strip()
        trntype = (fields.get("TRNTYPE") or "").strip().upper()

        try:
            occurred_on = _parse_ofx_date(dt_raw)
            signed_minor = _parse_money_to_signed_cents(amt_raw)
            if signed_minor == 0:
                raise ValueError("Valor igual a zero.")
            if signed_minor < 0 or (
                trntype in {"DEBIT", "PAYMENT", "POS", "ATM", "FEE"} and signed_minor < 0
            ):
                event_type = "expense"
            else:
                event_type = "income" if signed_minor > 0 else "expense"
            amount_minor = abs(signed_minor)
            if not desc:
                desc = f"Lançamento OFX ({trntype or 'extrato'})"
            rows.append(
                ParsedImportRow(
                    row_index=idx,
                    raw_payload=raw_json,
                    is_valid=True,
                    occurred_on=occurred_on,
                    event_type=event_type,
                    amount_minor=amount_minor,
                    description=desc,
                    external_fitid=fitid,
                )
            )
        except ValueError as exc:
            rows.append(
                ParsedImportRow(
                    row_index=idx,
                    raw_payload=raw_json,
                    is_valid=False,
                    external_fitid=fitid,
                    error_reason=f"Transação {idx} inválida: {exc}",
                )
            )
    return rows


def parse_csv(raw_bytes: bytes) -> list[ParsedImportRow]:
    """Extrai transações de CSV suportando vírgula/ponto-e-vírgula e datas BR/ISO."""
    text = decode_bytes(raw_bytes).strip()
    if not text:
        raise ValidationError("Arquivo CSV está vazio.")

    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValidationError("CSV precisa ter cabeçalho e ao menos uma linha de dados.")

    header_line = lines[0]
    delimiter = ";" if header_line.count(";") >= header_line.count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValidationError("Cabeçalho CSV não reconhecido.")

    col_map = _map_csv_columns(reader.fieldnames)
    if "date" not in col_map or "desc" not in col_map or (
        "amount" not in col_map and not ("credit" in col_map or "debit" in col_map)
    ):
        raise ValidationError(
            "Cabeçalho CSV inválido. Esperadas colunas de data, descrição e valor "
            "(ex.: data,descricao,valor)."
        )

    rows: list[ParsedImportRow] = []
    for idx, raw_row in enumerate(reader, start=2):
        raw_json = json.dumps(raw_row, ensure_ascii=False)
        try:
            date_val = (raw_row.get(col_map["date"]) or "").strip()
            desc_val = (raw_row.get(col_map["desc"]) or "").strip()
            if not desc_val:
                raise ValueError("Descrição vazia.")

            occurred_on = _parse_flexible_date(date_val)
            signed_minor = _extract_csv_signed_cents(raw_row, col_map)
            if signed_minor == 0:
                raise ValueError("Valor igual a zero.")

            type_col = col_map.get("type")
            if type_col and (raw_row.get(type_col) or "").strip():
                t_norm = normalize_text(str(raw_row[type_col]))
                if t_norm in {"d", "debito", "debit", "despesa", "saida", "expense"}:
                    event_type = "expense"
                elif t_norm in {"c", "credito", "credit", "receita", "entrada", "income"}:
                    event_type = "income"
                else:
                    event_type = "expense" if signed_minor < 0 else "income"
            else:
                event_type = "expense" if signed_minor < 0 else "income"

            fitid = None
            if "fitid" in col_map:
                fitid = (raw_row.get(col_map["fitid"]) or "").strip() or None

            rows.append(
                ParsedImportRow(
                    row_index=idx,
                    raw_payload=raw_json,
                    is_valid=True,
                    occurred_on=occurred_on,
                    event_type=event_type,
                    amount_minor=abs(signed_minor),
                    description=desc_val,
                    external_fitid=fitid,
                )
            )
        except ValueError as exc:
            rows.append(
                ParsedImportRow(
                    row_index=idx,
                    raw_payload=raw_json,
                    is_valid=False,
                    error_reason=f"Linha {idx}: {exc}",
                )
            )
    return rows


def _extract_stmttrn_blocks(text: str) -> list[str]:
    closed = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", text, flags=re.IGNORECASE | re.DOTALL)
    if closed:
        return closed
    # Fallback SGML sem tag de fechamento explícita
    parts = re.split(r"<STMTTRN>", text, flags=re.IGNORECASE)
    if len(parts) <= 1:
        return []
    blocks: list[str] = []
    for part in parts[1:]:
        end_match = re.search(r"</BANKTRANLIST>|</STMTRS>|</OFX>", part, flags=re.IGNORECASE)
        blocks.append(part[: end_match.start()] if end_match else part)
    return blocks


def _parse_ofx_tags(block: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for match in re.finditer(r"<([A-Z0-9_]+)>([^<\r\n]*)", block, flags=re.IGNORECASE):
        tag_name = match.group(1).upper()
        value = match.group(2).strip()
        if value:
            tags[tag_name] = value
    return tags


def _parse_ofx_date(raw: str) -> str:
    digits = re.match(r"^(\d{8})", raw)
    if not digits:
        raise ValueError(f"Data OFX inválida: '{raw}'.")
    ymd = digits.group(1)
    return date(int(ymd[0:4]), int(ymd[4:6]), int(ymd[6:8])).isoformat()


def _parse_flexible_date(raw: str) -> str:
    clean = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean):
        return date.fromisoformat(clean).isoformat()
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", clean):
        d, m, y = map(int, clean.split("/"))
        return date(y, m, d).isoformat()
    if re.fullmatch(r"\d{2}-\d{2}-\d{4}", clean):
        d, m, y = map(int, clean.split("-"))
        return date(y, m, d).isoformat()
    raise ValueError(f"Data inválida: '{raw}'.")


def _parse_money_to_signed_cents(raw: str) -> int:
    s = raw.strip()
    if not s:
        raise ValueError("Valor ausente.")
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
    s = re.sub(r"[R$\s]", "", s, flags=re.IGNORECASE)
    if s.startswith("-"):
        negative = True
        s = s[1:]
    elif s.startswith("+"):
        s = s[1:]

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")

    if not re.fullmatch(r"\d+(\.\d{1,4})?", s):
        raise ValueError(f"Valor numérico inválido: '{raw}'.")

    try:
        dec = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Valor numérico inválido: '{raw}'.") from exc

    cents = int((dec * 100).to_integral_value())
    return -cents if negative else cents


def _map_csv_columns(fieldnames: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw_col in fieldnames:
        norm = normalize_text(raw_col).replace(" ", "_")
        if norm in _DATE_COLS and "date" not in mapping:
            mapping["date"] = raw_col
        elif norm in _DESC_COLS and "desc" not in mapping:
            mapping["desc"] = raw_col
        elif norm in _AMOUNT_COLS and "amount" not in mapping:
            mapping["amount"] = raw_col
        elif norm in _CREDIT_COLS and "credit" not in mapping:
            mapping["credit"] = raw_col
        elif norm in _DEBIT_COLS and "debit" not in mapping:
            mapping["debit"] = raw_col
        elif norm in _TYPE_COLS and "type" not in mapping:
            mapping["type"] = raw_col
        elif norm in _FITID_COLS and "fitid" not in mapping:
            mapping["fitid"] = raw_col
    return mapping


def _extract_csv_signed_cents(raw_row: dict[str, str | None], col_map: dict[str, str]) -> int:
    if "amount" in col_map:
        return _parse_money_to_signed_cents(raw_row.get(col_map["amount"]) or "")
    credit_raw = (raw_row.get(col_map["credit"]) or "").strip() if "credit" in col_map else ""
    debit_raw = (raw_row.get(col_map["debit"]) or "").strip() if "debit" in col_map else ""
    if credit_raw and not debit_raw:
        return abs(_parse_money_to_signed_cents(credit_raw))
    if debit_raw and not credit_raw:
        return -abs(_parse_money_to_signed_cents(debit_raw))
    raise ValueError("Linha sem valor válido de crédito ou débito.")
