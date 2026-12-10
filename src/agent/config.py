"""Settings of the block 3 agent: the model, limits of the loop, tools, retries, timeouts."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------- the model and the loop
MODEL = "claude-haiku-5-5"
EFFORT = "medium"
MAX_TOKENS = 4096                      # per model response
SYSTEM_DIR = ROOT / "prompts" / "agent" / "system"   # v1.md ... + CHANGELOG.md
SYSTEM_VERSION = "v3"   # v1 -> v2 -> v3: prompts/agent/system/CHANGELOG.md
PRICE_PER_MTOK = {"claude-haiku-5-5": (0.10, 0.50)}  # USD per million input / output tokens; cache write 1.25x and
# cache read 0.1x of input (agent.py). Checked 2026-12-04 against platform.claude.com/docs/en/about-claude/pricing: these
# are Haiku 5.5's prices for prompts up to 100,000 tokens (above: 0.50 / 2.50); a request here is ~14,000 tokens

# Limits of one request (one customer message). When a soft limit is reached the agent makes one last call without
# tools and answers with what it has (a partial result). The budget check counts the expected cost of the next call
# (it reads all tool results so far). Past the hard budget only that one last call is made; past the time, none.
MAX_STEPS = 8                          # model calls per request; the last one is made without tools
MAX_TOOL_CALLS = 12                    # tool calls per request
BUDGET_USD = 0.02                      # per request: model calls + query translations in search
SOFT_BUDGET_SHARE = 0.8                # from here on: one last call without tools
CHARS_PER_TOKEN = 2                    # to estimate the next call from tool results (Ukrainian text is dense)
REQUEST_TIMEOUT = 150.0                # seconds for the whole request
MODEL_RETRIES = 2                      # the Anthropic SDK's own retries of a model call (429, 5xx, connection)
FINAL_CALL_RESERVE = 20.0              # seconds kept for the last call without tools
TRACES_DIR = ROOT / "data" / "agent" / "traces"   # one JSON line per request
# ---------------------------------------------------------------- memory (src/agent/memory.py)
HISTORY_MAX_TOKENS = 3000              # short-term: past this, older turns are folded into a summary
HISTORY_KEEP_TURNS = 2                 # ... except the last turns, kept word for word
MEMORY_PROMPT_DIR = ROOT / "prompts" / "agent" / "memory"
MEMORY_PROMPT_VERSION = "v1"
MEMORY_DIR = ROOT / "data" / "agent" / "memory"    # long-term: one JSON file per customer (git-ignored)
MEMORY_TTL_DAYS = {"return_request": 30, "correction": 90, "preference": 180}
MAX_FACTS = 20
# ---------------------------------------------------------------- user feedback (src/agent/feedback.py)
FEEDBACK_LOG = ROOT / "data" / "agent" / "feedback.jsonl"                    # every /good /bad /fix (git-ignored)
FEEDBACK_CANDIDATES = ROOT / "evals" / "agent_feedback_candidates.yaml"      # /bad with a comment: candidate tasks
# Query translations of the agent's searches: its own cache, not block 2's evals/translations.json
TRANSLATION_CACHE = ROOT / "data" / "agent" / "translations.json"

# The store's "today": fixed, so that "delivered 10 days ago" in data/agent/orders.yaml stays true and the tasks are
# reproducible. The agent is told this date.
TODAY = "2026-11-20"

# ---------------------------------------------------------------- tools
TOOLS_DIR = ROOT / "prompts" / "agent" / "tools"     # descriptions of the local tools, v1.yaml ... + CHANGELOG.md
TOOLS_VERSION = "v1"
RETURNS_DB = ROOT / "data" / "agent" / "returns.db"  # the only place the agent writes (create_return_request)
ORDERS_DB = ROOT / "data" / "agent" / "orders.db"    # read by the MCP server; the returns service checks orders in it
# Return window for an item the customer no longer wants, in days from delivery, by the order's region (from the
# store's return rules: returns_ua_2025, returns_eu_2025, returns_international_en). A region the rules do not list
# gets the shortest window they give. Faulty, wrong or damaged items go by warranty and damage rules, not this window.
RETURN_WINDOW_DAYS = {"UA": 30, "DE": 30, "AT": 30, "CH": 30, "PL": 14, "CZ": 14, "SK": 14}
RETURN_WINDOW_DEFAULT = 14
RETURN_WINDOW_REASONS = {"changed_mind", "other"}

# Timeout of one tool call, seconds. Search runs the reranker on CPU (about 5 s, more on a busy machine).
CALL_TIMEOUT = {"search_docs": 40.0, "default": 10.0}
# Retries of safe (read-only) calls after a timeout, 429 or 503: attempts = 1 + RETRIES, backoff doubles from
# BACKOFF_BASE up to BACKOFF_MAX seconds. Calls with a side effect are never retried.
RETRIES = 2
BACKOFF_BASE = 0.5
BACKOFF_MAX = 4.0

# search_docs: how much of each chunk the model gets (characters), and how many chunks
SEARCH_K = 5
SEARCH_TEXT_CHARS = 1500
RERANK_SCORE_CACHE = 20000         # reranker scores kept in memory, pairs (question, chunk): a repeated question skips
                                   # the reranker (src/rag/retrieve.py Retriever.use_score_cache)

# Region of the customer -> regions of documents that apply to them
REGION_DOCS = {
    "UA": ["UA", "INTL", "GLOBAL"],
    "DACH": ["DACH", "DE", "EU", "INTL", "GLOBAL"],
    "INTL": ["INTL", "EU", "GLOBAL"],
}

# ---------------------------------------------------------------- fault injection (FAULTS env, see faults.py)
FAULT_TIMEOUT_DELAY = None   # seconds a "timeout" fault sleeps; None = the call's timeout + 1
