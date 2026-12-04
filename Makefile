PYTHON ?= python

install:           ## the packages, and the tokenizer vocabulary (the only download the tests would otherwise need)
	$(PYTHON) -m pip install -r requirements.txt
	$(PYTHON) -c "import src.rag.chunking"

run:
	$(PYTHON) main.py

report:
	$(PYTHON) main.py --report-only

test:
	$(PYTHON) -m pytest -q

errors:
	$(PYTHON) -m src.errors

smoke:
	$(PYTHON) main.py --config config.smoke.yaml

# ---- Block 2: RAG (independent of block 1: none of these run the extraction service)
rag-data:          ## build store documents, download external ones, ingest -> data/rag/chunks.jsonl
	$(PYTHON) -m src.rag data

rag-ingest:        ## re-ingest only (incremental: unchanged files come from the cache)
	$(PYTHON) -m src.rag ingest

rag-index:         ## embed chunks and build the Qdrant collections
	$(PYTHON) -m src.rag index

rag-eval-retrieval:  ## recall@5 / MRR on evals/retrieval_questions.yaml
	$(PYTHON) -m src.rag eval-retrieval

rag-ask:           ## answer a question with sources: make rag-ask Q="Скільки днів на повернення?"
	$(PYTHON) -m src.rag ask "$(Q)"

rag-eval:          ## answer the test set 3 times and score the answers (calls Claude)
	$(PYTHON) -m src.rag eval

rag-ci:            ## what the CI runs: retrieval and one answer run, then the quality gates (~$0.03)
	$(PYTHON) -m src.rag eval-retrieval-quick --tag ci
	$(PYTHON) -m src.rag eval --runs 1 --tag ci
	$(PYTHON) -m src.rag ci-check --answers ci --retrieval ci

rag-full:          ## full answer evaluation of the final configuration: 3 runs, judge, faithfulness, gates (~$0.10)
	$(PYTHON) -m src.rag eval --prompt v2 --tag full
	$(PYTHON) -m src.rag judge --tag full --latest
	$(PYTHON) -m src.rag faithfulness --tag full --latest
	$(PYTHON) -m src.rag ci-check --answers full --retrieval run

# Block 2 in one command: corpus -> chunks -> index -> retrieval evaluation -> answers, judge, faithfulness -> gates.
# Every step writes new results next to the earlier ones (full, full_2 ...; run, run_2 ...).
rag:
	$(PYTHON) -m src.rag data
	$(PYTHON) -m src.rag index
	$(PYTHON) -m src.rag eval-retrieval --tag run
	$(MAKE) rag-full

# ---- Block 3: the support agent and its MCP server
# The first run downloads the embedding and reranker models and builds the index from data/rag/chunks.jsonl.
CUSTOMER ?= c01

agent:             ## a conversation with the agent as a customer: make agent CUSTOMER=c02
	$(PYTHON) -m src.agent --customer $(CUSTOMER)

agent-ask:         ## one question: make agent-ask Q="Хочу повернути навушники" CUSTOMER=c02
	$(PYTHON) -m src.agent --customer $(CUSTOMER) -v "$(Q)"

agent-eval:        ## the 36 agent tasks, 3 runs, deterministic checks (~$0.13, ~25 min)
	$(PYTHON) -m src.agent.evaluate --runs 3

mcp-seed:          ## rebuild data/agent/orders.db from data/agent/orders.yaml
	$(PYTHON) -m src.mcp_server seed

mcp-server:        ## run the store-orders MCP server over stdio (for an MCP client): make mcp-server CUSTOMER=c01
	STORE_CUSTOMER_ID=$(CUSTOMER) $(PYTHON) -m src.mcp_server

# ---- Block 4: the agent as an HTTP service (API keys: API_KEYS in .env)
api:               ## the API on http://127.0.0.1:8000 (docs at /docs); one worker; needs Redis (REDIS_URL)
	$(PYTHON) -m src.api

worker:            ## the background worker (handoff to an operator); needs Redis
	arq src.api.worker.WorkerSettings

up:                ## everything in Docker: Redis, the API and the worker (one command)
	docker compose up --build

down:
	docker compose down

.PHONY: api worker up down install run report test errors smoke rag rag-full rag-data rag-ingest rag-index rag-eval-retrieval rag-ask rag-eval rag-ci agent agent-ask agent-eval mcp-seed mcp-server
