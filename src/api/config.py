"""Settings of the HTTP service. Secrets (API keys, the Anthropic key) come from the environment / .env only."""

import os

from dotenv import load_dotenv

from src.agent import config as AC

load_dotenv(AC.ROOT / ".env")          # before the settings below are read; real environment variables win

DATA_DIR = AC.ROOT / "data" / "api"
ROOT_API = AC.ROOT / "src" / "api"

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Conversations (short-term memory) and actions waiting for confirmation are in Redis, so a restart of the service
# keeps them; long-term memory is on disk (data/agent/memory/).
SESSION_TTL_S = 30 * 60               # a conversation without messages for this long is dropped
SESSION_LOCK_S = 200                  # one message at a time per conversation; longer than the request timeout
PENDING_TTL_S = 15 * 60               # an action waiting for the customer's confirmation expires after this
MAX_MESSAGE_CHARS = 2000              # one customer message

# Limits per API key. A cached answer counts against the rate, not against the budget (it costs nothing).
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "20"))      # /v1 requests per key per minute
DAILY_BUDGET_USD = float(os.getenv("DAILY_BUDGET_USD", "1.00"))      # model spend per key per day (UTC)
DAILY_TOKENS = int(os.getenv("DAILY_TOKENS", "1000000"))             # input + output tokens per key per day

# Answer cache (see src/api/cache.py for what is and is not cached)
CACHE_TTL_S = int(os.getenv("CACHE_TTL_S", str(24 * 3600)))

API_KEY_HEADER = "X-API-Key"
OPERATOR_KEY_HEADER = "X-Operator-Key"


def operator_keys_from_env(value: str | None = None) -> list[str]:
    """OPERATOR_KEYS="key1,key2": the keys of the store's operators, who read the handed-off tickets (the customers'
    conversations). Separate from API_KEYS: a customer's key never opens them. Empty: nobody can read them."""
    if value is None:
        value = os.getenv("OPERATOR_KEYS", "")
    keys = [k.strip() for k in value.split(",") if k.strip()]
    if any(len(k) < 16 for k in keys):
        raise ValueError("OPERATOR_KEYS: every key must have at least 16 characters")
    return keys


def api_keys_from_env(value: str | None = None) -> dict[str, str]:
    """API_KEYS="key1:c01,key2:c02" -> {key: customer_id}. A key identifies the signed-in customer: in a real
    store this is the customer's session token; the model never chooses the customer."""
    if value is None:       # API_KEYS_EXTRA: temporary keys of the benchmark (src/api/bench.py), never in .env
        value = os.getenv("API_KEYS", "") + "," + os.getenv("API_KEYS_EXTRA", "")
    keys: dict[str, str] = {}
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        key, sep, customer = part.rpartition(":")
        if not sep or len(key) < 16 or not customer:
            raise ValueError("API_KEYS: every entry is <key of at least 16 characters>:<customer id>")
        keys[key] = customer
    return keys
