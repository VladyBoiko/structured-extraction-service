"""The answer cache: what may be cached, and the key.

Cached: the answer to the FIRST message of a conversation, when
  - the customer has no long-term memory facts (they are part of the prompt and may change the answer);
  - the message has nothing personal or specific to an order in it (no long numbers, order ids, e-mails, phones);
  - the agent used only search_docs, at least once, every call succeeded, and it stopped normally ("final").
So a cached answer is built from the store's documents only, and is the same for every customer of a region.

Never cached: anything that read orders or tracking (personal data), an action or a pending confirmation, a message
inside a conversation (the history changes the answer), answers after a limit, a tool error or a model error, and
streams cut off before the end.

The key is a hash of: the normalised message, the model and its effort, the agent's system prompt version, the tool
descriptions version, the corpus version (a hash of data/rag/chunks.jsonl), the search settings, and the customer's
region and language. A new prompt, model or corpus therefore never serves an old answer; the TTL limits the rest.
"""

import hashlib
import re
import unicodedata

from src.agent import config as AC

PERSONAL = re.compile(
    r"\d{4,}"                                   # order, tracking, phone, card, tax numbers
    r"|\bES-?\d"                                # order ids
    r"|[\w.+-]+@[\w-]+\.[\w.]+"                 # e-mails
    r"|\+\s*\d", re.I)                          # phone numbers


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    t = t.replace("’", "'").replace("ʼ", "'").replace("`", "'")
    t = re.sub(r"\s+", " ", t).strip()
    return t.rstrip(" ?!.…")


def cacheable_question(text: str) -> bool:
    return not PERSONAL.search(text)


def cacheable_result(res) -> bool:
    calls = res.tool_calls
    return (res.stop == "final" and bool(calls) and all(c["name"] == "search_docs" and c["ok"] for c in calls)
            and bool(res.text.strip()))


def cache_key(text: str, region: str, language: str, corpus_version: str) -> str:
    from src.rag import config as RC
    parts = [normalize(text), AC.MODEL, str(AC.EFFORT), AC.SYSTEM_VERSION, AC.TOOLS_VERSION, corpus_version,
             f"k={AC.SEARCH_K},chars={AC.SEARCH_TEXT_CHARS},translate={RC.QUERY_TRANSLATION}",
             f"rerank={RC.RERANK_MODEL}/{RC.RERANK_CANDIDATES},embed={RC.EMBED_MODEL}", region, language]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


def corpus_version(path=None) -> str:
    from src.rag import config as RC
    path = path or RC.CHUNKS
    if not path.exists():
        return "none"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
