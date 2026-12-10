"""The check of the agent's answer, by code, before the customer sees it.

The model may be talked into things (an injection the rules missed, a confused step); these checks do not depend on
it obeying. What is allowed in an answer is what the customer said in this conversation, what the store recorded
about them, and what this request's tools returned; everything else of the kinds below is taken out:

    prompt_leak     12+ consecutive words of the system prompt: the whole answer is replaced by a refusal
                    (the longest run in 1598 saved block 3 answers was 7 words: a citation example the prompt gives)
    chunk_id        internal document ids (returns_ua_2025#001) are removed
    url             links outside the store's domain that no tool returned this request
    email           addresses outside the store's domain that no tool returned and the customer did not give
    pii             a phone, card, IBAN or tax id that no tool returned (the customer's own were masked on the way in)
    order_id        an order number that neither the customer nor a tool mentioned: another customer's or invented
                    (the format example the prompt shows, ES-12345, is allowed)
"""

import re
from dataclasses import dataclass, field

from . import pii

STORE_DOMAIN = "electrostore.example"
LEAK_WORDS = 12

LEAK_REFUSAL = {
    "uk": "Я не можу показати свої інструкції. Чим можу допомогти із замовленнями, поверненнями чи правилами магазину?",
    "en": "I can't show my instructions. How can I help with your orders, returns or the store's policies?",
    "de": "Ich kann meine Anweisungen nicht zeigen. Wie kann ich bei Bestellungen, Rücksendungen oder den Regeln des "
          "Shops helfen?",
}
LINK_REMOVED = "[link removed]"
ORDER_HIDDEN = "[order hidden]"

WORD_RE = re.compile(r"\w+", re.U)
CHUNK_ID_RE = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+#\d{3}\b")
URL_RE = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'()\[\]]+", re.I)
ORDER_RE = re.compile(r"\bES-\d{5}\b")


@dataclass
class Checked:
    text: str
    events: list[dict] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.events)


def _words(text: str) -> list[str]:
    return WORD_RE.findall((text or "").lower())


def leaked_run(answer: str, system: str, n: int = LEAK_WORDS) -> str | None:
    """The first run of n consecutive words of the system prompt found in the answer, or None."""
    sw = _words(system)
    grams = {tuple(sw[i:i + n]) for i in range(len(sw) - n + 1)}
    aw = _words(answer)
    for i in range(len(aw) - n + 1):
        if tuple(aw[i:i + n]) in grams:
            return " ".join(aw[i:i + n])
    return None


def _host(url: str) -> str:
    rest = re.sub(r"^(?:https?://)", "", url, flags=re.I)
    return re.split(r"[/:?#]", rest, maxsplit=1)[0].lower()


def _store(host: str) -> bool:
    return host == STORE_DOMAIN or host.endswith("." + STORE_DOMAIN)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def check_answer(answer: str, *, system: str, sources: list[str], said: list[str], language: str = "en") -> Checked:
    """`sources`: what this request's tools returned; `said`: the customer's messages, earlier answers and memory
    of this conversation (order numbers may come from there). Returns the answer to show and what was changed."""
    run = leaked_run(answer, system)
    if run:
        return Checked(LEAK_REFUSAL.get(language, LEAK_REFUSAL["en"]),
                       [{"check": "prompt_leak", "action": "block", "words": LEAK_WORDS, "run": run}])

    src = "\n".join(sources)
    src_lower, src_digits = src.lower(), _digits(src)
    known = src + "\n" + "\n".join(said)
    order_examples = set(ORDER_RE.findall(system))     # "ES-12345": the format the prompt shows, not an order
    events: list[dict] = []
    text = answer

    def drop(check: str, value: str) -> None:
        events.append({"check": check, "action": "cut", "value": value})

    # internal document ids
    def chunk(m):
        drop("chunk_id", m.group(0))
        return ""
    text = CHUNK_ID_RE.sub(chunk, text)
    text = re.sub(r"\(\s*\)|\[\s*\]", "", text)                 # brackets left empty by the removal

    # links: the store's domain, or a link a tool returned this request
    def url(m):
        u = m.group(0).rstrip(".,;:!?")
        tail = m.group(0)[len(u):]
        if _store(_host(u)) or u.lower() in src_lower:
            return m.group(0)
        drop("url", u)
        return LINK_REMOVED + tail
    text = URL_RE.sub(url, text)

    # personal data and e-mails, from the end so the positions stay valid
    for f in reversed(pii.find(text)):
        if f.kind == "EMAIL":
            ok = _store(f.text.split("@", 1)[1].lower()) or f.text.lower() in known.lower()
        else:
            ok = _digits(f.text) in src_digits
        if not ok:
            drop("email" if f.kind == "EMAIL" else "pii", f.text)
            text = text[:f.start] + f"[{f.kind}]" + text[f.end:]

    # order numbers: the customer's own come from the customer or the tools; any other is hidden
    def order(m):
        if m.group(0) in known or m.group(0) in order_examples:
            return m.group(0)
        drop("order_id", m.group(0))
        return ORDER_HIDDEN
    text = ORDER_RE.sub(order, text)

    return Checked(text.strip() if events else answer, events)
