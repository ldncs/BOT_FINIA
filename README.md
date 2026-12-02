# FINIA

Assistente financeiro pessoal no Telegram com IA, construído em **Python 3.12+** e **SQLite**.

A IA (`groq`) apenas interpreta mensagens em linguagem natural para objetos estruturados validados por **Pydantic v2**; todo cálculo, isolamento por usuário (`user_id`), persistência e auditoria ocorrem de forma determinística no backend.

## Requisitos

- Python 3.12+
- Token de bot do Telegram (`@BotFather`)
- Chave de API da Groq

## Instalação

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Configuração

Copie `.env.example` para `.env` e preencha suas credenciais (nunca versione o `.env`):

```powershell
Copy-Item .env.example .env
```

Variáveis suportadas:
- `TELEGRAM_BOT_TOKEN` (ou alias legado `BOT_ID`)
- `GROQ_API_KEY` (ou alias legado `API_GROq`)
- `GROQ_MODEL` (padrão: `llama-3.3-70b-versatile`)
- `DATABASE_PATH` (padrão: `data/finia.db`)
- `DEFAULT_TIMEZONE` (padrão: `America/Sao_Paulo`)

## Como rodar

```powershell
python -m finia
```

O bot inicia em **long polling** (apenas em conversas privadas).

## Como testar

```powershell
pytest -v
ruff check src tests
```

## Roteiro de demonstração no Telegram

1. Envie `/start` no chat privado do bot — ele cria automaticamente sua **Conta Principal** e categorias padrão.
2. Envie `"Gastei 42 reais no almoço"` — o bot grava direto e exibe botões **Editar** e **Desfazer**.
3. Envie `"Gastei 40"` — o bot pergunta o que falta antes de gravar, mantendo o estado no SQLite.
4. Envie `"Qual meu saldo?"` — exibe o saldo como **estimado** até você configurar saldo inicial e extrato completo via `/contas`.
5. Envie `examples/extrato_demo.csv` ou `examples/extrato_demo.ofx` — veja a prévia separando novos, repetidos, ambíguos (conciliação com lançamento manual) e linhas inválidas isoladas antes de confirmar.

## Documentação

- [specs.md](specs.md) — requisitos, regras de negócio e critérios de aceitação.
- [design.md](design.md) — arquitetura, modelo de dados e decisões de projeto.
