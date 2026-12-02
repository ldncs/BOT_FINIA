# FINIA — Specs

Requisitos, regras de negócio e critérios de aceitação do MVP. Complementa o `design.md`.

## 1. Requisitos funcionais

| ID | Requisito |
|---|---|
| RF-01 | Ao iniciar o bot, o sistema vincula o `telegram_user_id` a um usuário (onboarding) e cria conta e categorias padrão. |
| RF-02 | O usuário registra despesas e receitas por texto livre, interpretado pela IA. |
| RF-03 | O usuário cadastra e gerencia suas próprias contas (com saldo inicial opcional) e categorias. |
| RF-04 | O usuário consulta lançamentos, saldo e totais por categoria, conta e período. |
| RF-05 | O usuário edita, desfaz e cancela lançamentos; toda alteração gera auditoria com estado anterior e posterior. |
| RF-06 | O usuário envia CSV/OFX e vê uma prévia (novos, repetidos, ambíguos e inválidos) antes de confirmar a importação dos válidos. |
| RF-07 | O sistema detecta duplicatas e sugere conciliação com lançamentos manuais, vinculando sem duplicar valores. |
| RF-08 | O sistema isola os dados por usuário (`user_id`) e mantém histórico de origem e alterações de cada lançamento. |

## 2. Conversas que o produto deve entender

| Exemplo enviado | Interpretação esperada |
|---|---|
| "Gastei 42 reais no almoço" | Despesa de R$ 42, categoria alimentação, conta padrão (ou vinculada), data atual; grava e oferece Editar/Desfazer. |
| "Recebi 2000 de salário" | Receita de R$ 2.000, categoria salário; grava e oferece Editar/Desfazer. |
| "Quanto gastei no mercado?" | Consulta com filtro de categoria/período nos dados do usuário. |
| "O Uber de ontem foi 28, não 38" | Localizar candidato e validar correção antes de atualizar. |
| "Ontem gastei 65 no mercado" | Despesa de R$ 65, categoria mercado, data calculada pelo fuso do usuário. |
| Arquivo `extrato.ofx` | Iniciar análise e prévia de importação para a conta selecionada. |

## 3. Acesso e isolamento de dados

- Todo dado financeiro (contas, categorias, lançamentos, extratos e auditoria) pertence exclusivamente a um único usuário (`user_id`).
- Não há espaços compartilhados, convites ou acesso cruzado entre usuários.
- Toda leitura e escrita verifica o `user_id` derivado do `telegram_user_id` no backend.

## 4. Regras de negócio

### Identidade e acesso
- **RN-01** Usuário identificado exclusivamente por `telegram_user_id` (nunca por username).
- **RN-02** Todo lançamento, conta, categoria e importação pertence a um `user_id` autenticado.
- **RN-03** Um usuário nunca pode ler, editar, cancelar ou importar dados de outro usuário.
- **RN-04** Isolamento e propriedade dos registros são verificados no backend em toda leitura e escrita.

### Financeiro
- **RN-05** Tipos de lançamento no MVP: despesa e receita.
- **RN-06** Valores em centavos (BRL); data de ocorrência separada da data de criação.
- **RN-07** Sem data na mensagem, usar a data local do usuário (fuso horário dele; padrão `America/Sao_Paulo` se não configurado).
- **RN-08** No onboarding, o sistema cria uma conta padrão (ex.: "Conta Principal") e categorias padrão para o usuário; `account_id` é opcional (`null`) caso a conta padrão seja removida.
- **RN-09** A IA nunca inventa valor ou conta; para categoria inexistente sugerida pela IA, o backend usa "Outros" ou confirma a criação com o usuário.
- **RN-10** Editar atualiza o lançamento em `financial_events` registrando antes/depois em `audit_logs`; cancelar/desfazer altera o `status` preservando o histórico (nada é apagado silenciosamente).
- **RN-11** Sem saldo inicial informado e marcação de extrato completo na conta, o saldo é exibido como **estimado**.

### Importação e conciliação
- **RN-12** Lote não confirmado fica em staging e não entra nos totais.
- **RN-13** Na prévia, linhas inválidas são isoladas com o motivo e o usuário pode confirmar apenas as linhas válidas.
- **RN-14** OFX usa `FITID` único por conta; CSV usa fingerprint contextual.
- **RN-15** Mesmo valor no mesmo dia **não** basta para deduplicar.
- **RN-16** Reenviar um update do Telegram ou um lote já confirmado não gera duplicata.
- **RN-17** Correspondência incerta com lançamento manual exige decisão do usuário; ao conciliar, a linha do extrato é vinculada ao lançamento manual existente sem duplicar o valor nos totais.
- **RN-18** Gravação do lote é atômica e auditável.

## 5. Comportamento da IA

| Situação | Conduta |
|---|---|
| "Gastei 42 no almoço" (completo) | Gravar diretamente e responder confirmando com botões **Editar** e **Desfazer**. |
| "Gastei 40" (falta o que/onde) | Perguntar o que falta antes de gravar, mantendo estado conversacional no SQLite. |
| Mensagem com dois gastos | Gerar dois candidatos separados. |
| "Corrija o Uber" com vários Ubers | Listar candidatos e aguardar escolha. |
| "Qual meu saldo?" sem base completa | Responder que o saldo é estimado/incompleto. |
| Categoria sugerida não cadastrada | Mapear para "Outros" ou perguntar se deseja criar a categoria. |
| API de IA indisponível | Erro controlado, sem gravar nada. |

**Regras:** saída validada por schema Pydantic v2; validação adicional no backend; consultas sempre limitadas ao `user_id` do solicitante; o bot só confirma "registrado" depois que o SQLite confirmar a transação.

## 6. Critérios de aceitação

| ID | Cenário | Resultado esperado | Requisito |
|---|---|---|---|
| CT-01 | Telegram entrega o mesmo update 2 vezes | Somente um evento criado | RN-16 |
| CT-02 | Usuário B tenta ler ou alterar dados de A | Operação negada pelo backend | RF-08, RN-03 |
| CT-03 | "Gastei 42 no almoço" | Gravado direto com valor e categoria corretos; confirmação com Editar/Desfazer | RF-02, RN-08 |
| CT-04 | "Gastei 40" | Pergunta de esclarecimento antes de gravar | RF-02 |
| CT-05 | Reimportar o mesmo OFX | Nenhum lançamento repetido | RF-07, RN-14 |
| CT-06 | Gasto manual aparece no extrato | Sugere conciliação; ao confirmar, vincula sem duplicar valor nos totais | RF-07, RN-17 |
| CT-07 | CSV com linha inválida e linhas válidas | Linhas inválidas isoladas com motivo na prévia; base preservada e apenas válidas confirmáveis | RF-06, RN-13 |
| CT-08 | Editar ou cancelar lançamento | Totais atualizados; auditoria com antes/depois ou mudança de status preservada | RF-05, RN-10 |
| CT-09 | Perguntar saldo sem saldo inicial e extrato completo | Resposta indica que o saldo é estimado | RN-11 |

## 7. Definição de pronto

- Código versionado, sem credenciais expostas.
- Regras de negócio cobertas por testes automatizados (`pytest`).
- Cenário demonstrável no Telegram com dados fictícios.
- Erros tratados sem persistência parcial.
- README explica como instalar, rodar, testar e demonstrar.

## 8. Fora do escopo (não implementar)

Espaços compartilhados, convites, múltiplos usuários na mesma conta/carteira, Pix, pagamentos, senhas de banco, aconselhamento de investimentos, áudio, OCR, parcelamento, orçamentos, exportação, transferências entre contas, app web, Open Finance.
