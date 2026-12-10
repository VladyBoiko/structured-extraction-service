"""Personal data in free text: find it and replace it with a label ([PHONE], [CARD] ...).

Own rules, each with a check beyond the pattern, so that a number that only looks like personal data is left alone:

  CARD     15, 16 or 19 digits, first digit 2-6, Luhn checksum; together or in the usual groups (4-4-4-4).
           Not 13/14 digits: a Ukrposhta (13) or Nova Poshta (14) tracking number must not become a "card"
  IBAN     UA + 27 characters (29 in all), groups of 4 allowed, ISO 7064 mod-97 == 1
  PHONE    a Ukrainian number: +380 / 380 / 0 + 9 digits, with spaces, dashes or brackets
  TAX_ID   RNOKPP (individual tax number): 10 digits whose last digit is the checksum of the first nine
  EMAIL    name@domain.tld

A match must not be glued to other letters or digits: "JJD000390012345678901" (a DHL number) or the middle of a
longer number are not personal data. Detectors run in the order above and a span is taken by the first one, so a
10-digit number starting with 0 is a phone, not a tax number.

The labels are not reversible on purpose: the agent never needs the customer's card or phone to answer, and the
customer's contacts for an operator come from the profile, not from the chat.
"""

import re
from collections import Counter
from dataclasses import dataclass

SEP = r"[ \-]?"                      # one optional separator (IBAN: written in groups of 4)
EDGE_L = r"(?<![\w+])"                # not glued to a letter, digit or '+' on the left
EDGE_R = r"(?![\w])"                  # nor on the right

CARD_RE = re.compile(EDGE_L + r"(?:[2-6]\d{14,18}"                     # written together
                      r"|[2-6]\d{3}(?:[ \-]\d{4}){3}(?:[ \-]\d{3})?"    # 4-4-4-4 (-3)
                      r"|3\d{3}[ \-]\d{6}[ \-]\d{5})" + EDGE_R)         # 4-6-5 (American Express)
# Only these groupings: prices in a row ("2 500 3 999 4 200 грн") must not join into a "card".
IBAN_RE = re.compile(r"(?<![\w])UA\d{2}(?:" + SEP + r"[0-9A-Z]){25}" + EDGE_R, re.I)
PHONE_RE = re.compile(EDGE_L + r"(?:\+?\s?38[\s\-]?0[\s\-]?\(?\d{2}\)?"     # +380 67 / +38 (067) / +380 (67)
                       r"|\+?\s?38[\s\-]?\(0\d{2}\)"
                       r"|\(?0\d{2}\)?)"                                      # 067 / (067)
                       r"[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}" + EDGE_R)
TAX_ID_RE = re.compile(EDGE_L + r"\d{10}" + EDGE_R)
EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?![\w-])", re.I)


def digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def iban_ok(iban: str) -> bool:
    s = re.sub(r"[\s\-]", "", iban).upper()
    if len(s) != 29 or not s.startswith("UA"):
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


TAX_WEIGHTS = (-1, 5, 7, 9, 4, 6, 10, 5, 7)


def tax_id_ok(number: str) -> bool:
    if len(number) != 10 or not number.isdigit():
        return False
    check = sum(w * int(d) for w, d in zip(TAX_WEIGHTS, number)) % 11 % 10
    return check == int(number[9])


def card_ok(match: str) -> bool:
    d = digits(match)
    return len(d) in (15, 16, 19) and luhn_ok(d)


def phone_ok(match: str) -> bool:
    d = digits(match)
    return (len(d) == 12 and d.startswith("380")) or (len(d) == 10 and d.startswith("0"))


DETECTORS = [            # (label, pattern, check); the order decides who takes a span
    ("CARD", CARD_RE, card_ok),
    ("IBAN", IBAN_RE, iban_ok),
    ("PHONE", PHONE_RE, phone_ok),
    ("TAX_ID", TAX_ID_RE, tax_id_ok),
    ("EMAIL", EMAIL_RE, lambda m: True),
]


@dataclass(frozen=True)
class Found:
    kind: str
    start: int
    end: int
    text: str


def find(text: str) -> list[Found]:
    """Every piece of personal data in `text`, in order, without overlaps."""
    taken: list[Found] = []
    for kind, pattern, check in DETECTORS:
        for m in pattern.finditer(text):
            if any(m.start() < f.end and f.start < m.end() for f in taken):
                continue
            if check(m.group()):
                taken.append(Found(kind, m.start(), m.end(), m.group()))
    return sorted(taken, key=lambda f: f.start)


def mask(text: str) -> tuple[str, Counter]:
    """(text with every piece replaced by [KIND], how many of each kind)."""
    if not text:
        return text, Counter()
    found = find(text)
    out, pos = [], 0
    for f in found:
        out += [text[pos:f.start], f"[{f.kind}]"]
        pos = f.end
    out.append(text[pos:])
    return "".join(out), Counter(f.kind for f in found)


def mask_text(text: str) -> str:
    return mask(text)[0]


def mask_obj(obj):
    """The same for every string inside a JSON-like value (a trace record): dict keys are left as they are."""
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v) for v in obj]
    return obj
