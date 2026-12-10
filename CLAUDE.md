# CLAUDE.md

Instructions for the coding agent (Claude Code) working in this repository. They are the rules the project was built
with in blocks 1–3; [REFLECTION.md](REFLECTION.md) describes how that went.

## The project

One repository, four course blocks, each runnable on its own:

| Block | What | Code | Run | Report |
|---|---|---|---|---|
| 1 | structured extraction of support tickets (cloud vs local model) | `src/*.py`, `main.py` | `make run` | [REPORT_EXTRACTION.md](REPORT_EXTRACTION.md) |
| 2 | RAG over the store's support corpus, evals, CI gates | `src/rag/` | `make rag` | [REPORT_RAG.md](REPORT_RAG.md) |
| 3 | support agent with tools and its own MCP server | `src/agent/`, `src/mcp_server/` | `make agent` | [REPORT_AGENT.md](REPORT_AGENT.md) |
| 4 | the agent as an HTTP service: Redis, worker, guardrails, tracing, metrics, alerts, fallback | `src/api/`, `src/guardrails/` | `docker compose up --build` | [REPORT.md](REPORT.md) |

- Model: Claude Haiku 5.5 through the Anthropic SDK; embeddings and the reranker run locally (`.models/`).
- Prompts live in `prompts/<area>/`, one file per version (`v1.md`, `v2.md` …) with a `CHANGELOG.md`; the version in
  use is set in the block's `config.py`, and every result records the versions it ran with.
- Evaluation data and results are in `evals/`; how each set was made and scored is in [evals/README.md](evals/README.md).

## Commands

```bash
python -m pytest -q                           # offline tests: no API key, no models
make agent CUSTOMER=c01                       # talk to the agent
python -m src.agent.evaluate --runs 3         # agent tasks (paid, ~$0.13)
python -m src.agent.evaluate --rescore <run>  # re-check a saved run with the current checks (free)
make rag-ci                                   # what CI runs for block 2 (paid, ~$0.03)
```

CI ([.github/workflows/rag-evals.yml](.github/workflows/rag-evals.yml)) runs the tests and block 2's quality gates on
every push.

## How to work with the owner

- **Plan first.** For any multi-step work, write a plan with the open questions and wait. Work in stages; after each
  stage report what was done and stop until the owner says to go on.
- **The owner decides.** Offer options with a recommendation; the owner chooses scope, fixes and what stays a known
  failure. Do not change prompts, tasks or thresholds to make a result look better without asking.
- **Manual review is the owner's.** Show outputs in small groups with your opinion per item; record only the owner's
  label and note in the review files.
- **Paid runs:** say what a run will do and roughly what it costs before starting it. Do not re-run block 1.
- **Git:** commit and push only when asked; work on the block's branch, not on `main`.
- **Language:** reply to the owner in Ukrainian; code, comments and repository documents are in English.

## Rules for the code and the data

- **Never overwrite results.** Every run writes a new folder next to the earlier ones (`v3`, `v3_2`, `final_2` …);
  a new check is applied to saved runs with `--rescore`, which writes `<run>-rescored`.
- **Secrets:** API keys only in `.env` (the repository has `.env.example`); never print, log or commit a key.
  Personal data of the owner does not go into code, commits or requests to outside services.
- **Tests stay offline:** a test must not need an API key, the network or the downloaded models; fake the client.
- **Report what happened.** A failed run, a skipped step or a check that was loosened is written down as such, in the
  report and in the reply; results are not rounded up.
- **Repository files hold project content only:** no notes to graders or reviewers, no "to check" markers.
- **Block 3 agent:** an action with a side effect runs only after the person's yes, checked in code; memory is written
  by code, never by a model tool; the agent's caches stay under `data/agent/`, not in block 2's files.
