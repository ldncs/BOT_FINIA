# FINIA — Design

Assistente financeiro pessoal no Telegram com IA. Projeto acadêmico (Introdução à Computação). Versão enxuta atualizada com as decisões de implementação.

## 1. Visão

Cada usuário registra suas despesas e receitas por mensagem natural no Telegram, consulta totais/saldos e importa extratos CSV/OFX. A IA só **interpreta** a mensagem; o backend **valida, isola por usuário e grava**.

**Princípio central:** a IA nunca grava, calcula saldo ou executa SQL. Ela devolve um objeto estruturado validado por Pydantic e o backend decide.

## 2. Escopo do MVP

**Dentro**
- Telegram por texto, em conversa privada (dados individuais por usuário)
- Onboarding automático com conta padrão e categorias padrão
- Registro de despesa/receita por IA, gravando direto quando completo (com botões Editar/Desfazer)
- Contas (com saldo inicial opcional e marcação de extrato completo) e categorias por usuário
- Consultas por categoria, conta e período
- Editar (registrando antes/depois em auditoria), desfazer e cancelar lançamentos
- Importação CSV/OFX com prévia (isolando linhas inválidas), deduplicação e conciliação sem duplicar valor

**Fora (futuro)**
- Espaços compartilhados, convites e múltiplos usuários no mesmo livro-razão
- Áudio, OCR, comprovantes, parcelamento, faturas
- Orçamentos e alertas, exportação, transferências entre contas
- App web, Open Finance, projeções
- Pix, pagamentos ou qualquer movimentação bancária real
- Deploy em VM/Coolify (opcional, só após tudo funcionar local)

## 3. Arquitetura

Monólito modular em Python, rodando localmente com SQLite e long polling do Telegram (sem domínio público; Docker Compose opcional).

```mermaid
flowchart TD
    U[Usuário no Telegram] --> B[Bot python-telegram-bot]
    B --> O[Orquestrador: intenções e estado no SQLite]
    O --> AI[IA: Groq SDK + Pydantic v2]
    O --> IMP[Importador CSV/OFX]
    O --> D[Domínio: regras e isolamento por user_id]
    IMP --> D
    D --> DB[(SQLite)]
```

### Stack

| Camada | Tecnologia |
|---|---|
| Backend | Python 3.12+ |
| Telegram | `python-telegram-bot` (long polling) |
| IA | `groq` SDK com saída estruturada |
| Banco | SQLite (`sqlite3` ou `SQLAlchemy` + migrações SQL) |
| Validação | `Pydantic v2` |
| Testes | `pytest` |
| Ambiente | `venv`/`uv` (e Docker Compose opcional) |

### Módulos

| Módulo | Função |
|---|---|
| `telegram` | Receber mensagens/arquivos; responder com texto e botões (`Editar`, `Desfazer`, prévia) |
| `identity` | Usuário, fuso horário e vínculo com `telegram_user_id` |
| `ai` | Extrair intenção e campos da mensagem via Groq + Pydantic (sem SQL) |
| `ledger` | Lançamentos, contas, categorias, edição e cancelamento |
| `imports` | Parsers CSV/OFX, staging, deduplicação, conciliação |
| `reports` | Consultas, totais e saldo (estimado vs. completo) com filtros |
| `audit` | Autor, origem e histórico de criação, edição (antes/depois) e cancelamento |
| `state` | Estado conversacional multi-turno persistido no SQLite |

### Estrutura de pastas

```text
src/finia/
  telegram/         # handlers, comandos, callbacks e long polling
  identity/         # onboarding e vínculo telegram_user_id
  ai/               # cliente Groq, prompts e schemas Pydantic v2
  domain/           # regras de negócio, ledger, reports e auditoria
  imports/          # parsers CSV/OFX, staging e conciliação
  db/               # conexão SQLite, schema/migrações e repositórios
tests/              # testes automatizados (pytest)
specs.md            # requisitos, regras de negócio e critérios de aceitação
design.md           # arquitetura e decisões de projeto
pyproject.toml      # dependências e configuração do projeto
.env.example        # exemplo de variáveis de ambiente (sem segredos)
```

## 4. Modelo de dados (enxuto)

| Tabela | Finalidade |
|---|---|
| `users` | Usuário interno, fuso horário (padrão `America/Sao_Paulo`) |
| `telegram_identities` | `telegram_user_id` único → `user_id` |
| `accounts` | Contas financeiras do usuário (`initial_balance_minor`, `has_full_statement`) |
| `categories` | Categorias do usuário (`user_id`, nome, tipo) |
| `financial_events` | Despesa ou receita (`user_id`, `account_id` opcional, `category_id`, valor em centavos, data de ocorrência, `status`) |
| `import_batches` / `import_rows` | Lote e linhas em staging, com classificação e motivo de erro |
| `reconciliation_matches` | Vínculo entre `import_row` e `financial_event` manual existente |
| `conversation_states` | Estado pendente multi-turno por usuário (desambiguação/perguntas) |
| `telegram_updates` | `update_id` já processados (idempotência) |
| `audit_logs` | Histórico de criação, edição (`before_json`/`after_json`) e cancelamento |

**Restrições:** UUIDs internos; timestamps em UTC; valores em centavos (inteiro); chaves estrangeiras e índices únicos (`telegram_user_id`, `update_id`, `FITID` por conta); todas as queries filtram por `user_id`; transações atômicas para evento + auditoria; cancelamento por `status`, nunca por exclusão; edição atualiza `financial_events` gravando antes/depois em `audit_logs`.

## 5. Fluxo: registro por mensagem

```mermaid
flowchart TD
    A[Mensagem recebida] --> B{update_id já processado?}
    B -- Sim --> X[Ignorar]
    B -- Não --> C[IA extrai intenção, valor, data, categoria, conta]
    C --> D[Backend valida Pydantic, resolve conta/categoria e isola por user_id]
    D --> E{Ambíguo ou incompleto?}
    E -- Sim --> F[Salvar estado no SQLite, perguntar e aguardar]
    F --> D
    E -- Não --> G[Gravar evento + auditoria em transação SQLite]
    G --> H[Confirmar e oferecer botões Editar / Desfazer]
```

**Exemplo de saída da IA** para `"Ontem gastei 65 reais no mercado"`:

```json
{
  "intent": "create_expense",
  "amount_minor": 6500,
  "currency": "BRL",
  "category_hint": "mercado",
  "date_reference": "yesterday",
  "account_hint": null
}
```

O backend converte `"yesterday"` usando o fuso do usuário, resolve a categoria do usuário (ou usa `"Outros"` / confirma criação) e aplica a conta padrão caso `account_hint` seja `null`.

## 6. Fluxo: importação de extrato

```mermaid
flowchart TD
    A[Escolher conta e enviar CSV/OFX] --> B{Arquivo válido e do usuário?}
    B -- Não --> X[Explicar erro]
    B -- Sim --> C[Normalizar linhas em staging]
    C --> D[Comparar FITID/fingerprint e lançamentos manuais]
    D --> E[Prévia: novos, repetidos, ambíguos, inválidos com motivo]
    E --> F{Usuário confirma válidos?}
    F -- Não --> Y[Lote cancelado ou pendente]
    F -- Sim --> G[Gravar novos válidos + conciliações + auditoria em transação]
    G --> H[Resumo no Telegram]
```

Enquanto não confirmado, o lote **não entra nos totais**. Linhas inválidas ficam isoladas na prévia; conciliar uma linha com um lançamento manual cria o vínculo em `reconciliation_matches` sem duplicar o valor.

## 7. Segurança (essencial)

- Token e chaves só em variáveis de ambiente; `.env` fora do Git; `.env.example` sem segredos.
- Usuário identificado por `telegram_user_id`, nunca por username.
- Isolamento por `user_id` checado no backend em toda leitura e escrita, independentemente do que a IA retornar.
- A IA não recebe o extrato inteiro, só o mínimo necessário; descrições bancárias são tratadas como dado, nunca como instrução.
- Arquivos: limite de tamanho, validação de tipo e conteúdo.
- Demonstração apenas com dados fictícios.

## 8. Decisões de design

| Decisão | Motivo |
|---|---|
| Python + SQLite + Pydantic v2 | Stack enxuta, produtiva e fácil de rodar e testar localmente |
| Monólito modular | Simples de manter e entregar no contexto acadêmico |
| Sem espaços compartilhados | Escopo individual por usuário elimina complexidade de papéis/convites |
| Conta e categorias padrão no onboarding | Evita atrito no primeiro gasto mantendo `account_id` flexível |
| Gravação direta + Editar/Desfazer | Fluxo conversacional ágil com reversão auditada |
| Estado conversacional no SQLite | Sobrevive a reinícios do bot sem perder perguntas pendentes |
| Valores em centavos | Evita erro de ponto flutuante |
| Long polling | Dispensa domínio e HTTPS |
| Staging antes de importar | Impede poluir os totais e isola linhas inválidas na prévia |
| Cancelar/editar com auditoria | Preserva histórico completo (antes/depois e status) |
| Importação síncrona (sem worker) | Menos peças; arquivos pequenos na demo |
| Bot só em conversa privada | Evita exposição acidental de dados pessoais |
