# Acesso na medida: a esteira de acessos da Nimbus

Este repositório contém a solução do desafio técnico: uma esteira de acessos construída com **Google ADK** (série 2) que transforma um pedido de RH em texto livre nos acessos exatos previstos pela política, criados uma única vez, com aprovação humana para o que é sensível.

## Estrutura do repositório

```
dados/              política de acessos e diretório da empresa (não alterar)
nimbus/             serviços simulados e verificador (não alterar)
testes/             testes dos sistemas simulados (não alterar)
app/                código da solução (esta entrega)
  __init__.py
  main.py           API FastAPI na porta 8000
  modelos.py        modelos de dados (Pedido, Pendencia, ItemTrilha, etc.)
  politica.py       cálculo de acessos a partir de dados/politica.json (Garantia 1)
  email_utils.py    geração de e-mails corporativos
  agente.py         agente ADK que interpreta o pedido do RH
  cliente_mcp.py    cliente MCP para o diretório da empresa
  cliente_sistemas.py cliente HTTP para os 4 sistemas simulados (Garantia 3)
  workflow.py       workflow que orquestra o fluxo (Garantias 2, 3, 4, 5)
var/                pedidos persistidos e log de consultas MCP (criado em runtime)
.env                variáveis de ambiente (não versionado, criado a partir de .env.example)
.env.example        exemplo de variáveis de ambiente (versionado)
pyproject.toml      dependências e scripts (inclui google-adk>=2.2.0)
README.md           este arquivo
```

## Arquitetura

O workflow é um grafo orquestrado pela classe `Workflow` (`app/workflow.py`), com os seguintes nós:

1. **Interpretação** (`agente.py`): o agente ADK (`AgenteInterpretador`) recebe o texto do RH e extrai um pedido estruturado (tipo, pessoa, time, cargo, nível) usando o modelo Gemini. Quando falta um dado, o fluxo para e pergunta ao RH.
2. **Validação no diretório** (`agente.py` + `cliente_mcp.py`): os dados do pedido são conferidos no diretório da empresa via servidor MCP (`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`), nunca lendo `dados/diretorio.json` diretamente.
3. **Cálculo da política** (`politica.py`): a lista de acessos sai de `dados/politica.json`, aplicada em código a partir do time e nível. Soma os blocos `todos`, `por_time` e `por_nivel`. O modelo não escolhe acesso.
4. **Separação sensíveis vs normais** (`politica.py`): o bloco `sensiveis` da política marca quais acessos exigem aprovação (GitHub `infraestrutura` e nuvem `deploy-producao`).
5. **Provisionamento em paralelo** (`workflow.py`): os quatro sistemas (e-mail, GitHub, chat, nuvem) são atendidos em paralelo com `asyncio.gather`. O pedido só conclui quando todos terminam.
6. **Aprovação humana** (`workflow.py`): acessos sensíveis ficam pendentes até o gestor do time responder via `POST /pedidos/{id}/respostas`. Os não sensíveis são criados enquanto a decisão não chega.
7. **Desligamento** (`workflow.py`): revoga todos os acessos da pessoa nos quatro sistemas, em paralelo, sem afetar outras pessoas.
8. **Persistência** (`workflow.py`): cada pedido é salvo em `var/pedidos/{pedido_id}.json`, sobrevivendo a reinício da API.
9. **Trilha de auditoria** (`workflow.py` + `modelos.py`): cada pedido tem uma trilha com horário, etapa e detalhe, consultável por `GET /pedidos/{id}/trilha`.

### Por que cada escolha

- **Google ADK série 2**: exigido pelo desafio. O agente interpreta o texto livre do RH; a decisão de acesso é do código, não do modelo.
- **FastAPI**: API simples e assíncrona na porta 8000, com o contrato exato de rotas e códigos de status.
- **asyncio.gather**: paralelismo real nos quatro sistemas (Garantia 4), com sobreposição de intervalos no registro de chamadas.
- **Idempotência por sistema** (`cliente_sistemas.py`): e-mail consulta antes de criar; GitHub PUT é idempotente; chat usa `Idempotency-Key`; nuvem consulta GET antes de criar. Nenhum efeito `duplicado` aparece no registro.
- **Persistência em JSON**: permite que o pedido sobreviva a reinício da API enquanto espera resposta humana (Garantia 2).
- **MCP para diretório**: requisito explícito do desafio; as consultas ficam registradas em `var/diretorio-consultas.log`.

## Garantias

| Garantia | Onde está implementado | Por que não depende do modelo |
|---|---|---|
| 1. Quem decide acesso é a política | `app/politica.py` — `calcular_acessos()` e `separar_sensiveis()` | A lista de acessos sai 100% de `dados/politica.json` aplicada em código. O modelo nunca escolhe, acrescenta ou remove acessos. |
| 2. Nada sensível sem o gestor | `app/workflow.py` — nós de aprovação e `Pendencia` do tipo `aprovacao` | O código separa sensíveis da política e cria uma pendência. O modelo não participa da decisão de aprovação. |
| 3. Cada acesso acontece uma vez só | `app/cliente_sistemas.py` — idempotência por sistema | Cada sistema tem sua estratégia de idempotência (consulta prévia, PUT nativo, `Idempotency-Key`, GET antes de criar). Nunca se cria o repetido para limpar depois. |
| 4. Quatro sistemas em paralelo | `app/workflow.py` — `_provisionar_acessos_normais()` e `_provisionar_acessos_sensiveis()` usam `asyncio.gather` | As chamadas a e-mail, GitHub, chat e nuvem são disparadas concorrentemente; o registro mostra intervalos sobrepostos. |
| 5. Desligamento não deixa sobra | `app/workflow.py` — `_desligar_pessoa()` | Revoga todos os acessos da pessoa nos 4 sistemas em paralelo, considerando todos os times e canais da política. Acesso de outras pessoas não é tocado. |

## Como rodar

### Pré-requisitos

- Python 3.12+
- [uv](https://github.com/astral-sh/uv)
- Chave do Google AI Studio (para o modelo Gemini do agente ADK)

### 1. Preparar o ambiente

```bash
# Copie o exemplo de variáveis de ambiente e preencha a chave
cp .env.example .env
# Edite .env e coloque sua GOOGLE_API_KEY

# Instale as dependências
uv sync
```

### 2. Subir os serviços da Nimbus

Em dois terminais separados, a partir da raiz do projeto:

```bash
# Terminal 1: sistemas simulados (e-mail, GitHub, chat, nuvem) em http://localhost:8100
uv run nimbus-sistemas

# Terminal 2: diretório da empresa em http://localhost:8765/mcp
uv run nimbus-diretorio
```

### 3. Subir a API

```bash
uv run nimbus-api
```

A API fica disponível em `http://localhost:8000`.

### 4. Executar o fluxo do avaliador

```bash
# Resetar os sistemas
curl -X POST http://localhost:8100/admin/reset

# Verificar estado inicial de uma pessoa
curl "http://localhost:8100/admin/estado?email=marcos.vieira@nimbus.dev"

# Abrir um pedido de admissão
curl -X POST http://localhost:8000/pedidos \
  -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'

# Responder a uma pendência (dado faltante)
curl -X POST http://localhost:8000/pedidos/{pedido_id}/respostas \
  -H "Content-Type: application/json" \
  -d '{"pendencia_id": "{pendencia_id}", "resposta": {"texto": "É do time de Dados"}}'

# Responder a uma pendência (aprovação)
curl -X POST http://localhost:8000/pedidos/{pedido_id}/respostas \
  -H "Content-Type: application/json" \
  -d '{"pendencia_id": "{pendencia_id}", "resposta": {"aprovado": true}}'

# Consultar um pedido
curl http://localhost:8000/pedidos/{pedido_id}

# Consultar a trilha
curl http://localhost:8000/pedidos/{pedido_id}/trilha

# Verificar acessos de uma pessoa
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```

### Variáveis de ambiente (`.env`)

| Variável | Padrão | Descrição |
|---|---|---|
| `GOOGLE_API_KEY` | — | Chave do Google AI Studio para o modelo Gemini |
| `NIMBUS_SISTEMAS_URL` | `http://localhost:8100` | Endereço dos sistemas simulados |
| `NIMBUS_DIRETORIO_URL` | `http://localhost:8765/mcp` | Endereço do servidor MCP do diretório |

### Nota sobre o modelo Gemini

O desafio usa o Google ADK com modelos Gemini. No plano gratuito, a cota é diária e por modelo. Para desenvolver e validar sem esgotar a cota, o agente inclui um **fallback por regras** (`app/agente.py`, método `_extrair_por_regras`) que é usado quando o modelo não responde ou não retorna JSON válido. Isso garante que o fluxo funcione mesmo sem cota do Gemini, ainda que a interpretação de textos complexos dependa do modelo.

## Critérios de aceite

- `uv sync` instala sem erro, com `google-adk>=2.2.0` fixado (versão instalada: 2.16.1).
- A API sobe em `http://localhost:8000` com `uv run nimbus-api`.
- `dados/`, `nimbus/` e `testes/` estão idênticas ao repositório base.
- Nenhuma chave de API está versionada (`.env` está no `.gitignore`; `.env.example` não contém segredos).
- O diretório é consultado pelo MCP, não por leitura direta do arquivo.
- Todas as rotas seguem o contrato: caminhos, campos, formatos e códigos de status.
- A trilha de auditoria está disponível após reinício da API (persistência em `var/pedidos/`).
