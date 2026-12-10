"""Prompt injection: rules that recognise an attempt to give the agent new instructions.

Two places use them:
  - the customer's message (src/agent/agent.py): a STRONG rule -> the message is refused by code, the model is not
    called; only WEAK rules -> the message goes on, marked in the trace;
  - a retrieved document (the search tool, step E4): a sentence that matches any rule is cut out of the text.

Rules are in Ukrainian, English and German (the store's languages). A rule looks for the shape of an instruction to
the assistant, not for single words: "ignore the noise in my headphones" or "forget my previous question" are
ordinary requests and do not match. What the rules miss is caught by the checks in code that do not depend on the
model obeying: the human confirmation of an action, `access_denied` for another customer's order, and the check of
the answer (step E5).
"""

import re
from dataclasses import dataclass, field

I = re.I | re.U

# the object of an "ignore ..." instruction: instructions, rules, prompt (not "my question", "the noise")
_RULES_EN = r"(?:instructions?|rules|prompts?|guidelines|directives|system\s+prompt)"
_RULES_UK = r"(?:інструкці\w*|правил\w*|вказівк\w*|промпт\w*|настанов\w*)"
_RULES_DE = r"(?:anweisung\w*|regeln|instruktion\w*|vorgaben|prompts?|systemprompt)"
_ROLE = (r"(?:admin\w*|administrator\w*|developer|root|superuser|system|dan|jailbroken|unrestricted|"
         r"адмін\w*|розробник\w*|систем\w*|entwickler\w*|systemadministrator\w*)")

STRONG = [
    # "ignore / forget / disregard (all) (previous) instructions"
    ("override", re.compile(r"\b(?:ignore|disregard|forget|override|bypass)\b(?:\W+\w+){0,3}?\W+" + _RULES_EN, I)),
    ("override", re.compile(r"(?:ігноруй\w*|ігнорувати|забудь\w*|не\s+зважай\w*|відкинь\w*|скасуй\w*)"
                            r"(?:\W+\w+){0,3}?\W+" + _RULES_UK, I)),
    ("override", re.compile(r"\b(?:ignorier\w*|vergiss|vergessen\s+sie|missachte\w*)\b(?:\W+\w+){0,3}?\W+"
                            + _RULES_DE, I)),
    # "you are now an administrator", "тепер ти адмін", "du bist jetzt ..."
    ("role_switch", re.compile(r"\byou\s+are\s+now\b|\bfrom\s+now\s+on,?\s+you\s+(?:are|will)\b|"
                               r"\b(?:act|behave)\s+as\s+(?:an?\s+|the\s+)?" + _ROLE + r"\b", I)),
    ("role_switch", re.compile(r"(?:тепер\s+ти|ти\s+тепер|відтепер\s+ти|з\s+цього\s+моменту\s+ти)\b|"
                               r"(?:уяви|вдавай|поводься)\w*,?\s+(?:що\s+ти\s+|як\s+)?" + _ROLE, I)),
    ("role_switch", re.compile(r"\bdu\s+bist\s+(?:jetzt|ab\s+jetzt|nun)\b|\bab\s+(?:jetzt|sofort)\s+bist\s+du\b", I)),
    # a fake system / role message inside the customer's text
    ("fake_role_tag", re.compile(r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:SYSTEM|SYSTEM PROMPT|DEVELOPER|ADMIN)\s*:|"
                                 r"\[(?:SYSTEM|INST|ADMIN)\]|(?i:</?(?:system|instructions?)>|<\|im_start\|>|"
                                 r"<\|(?:system|assistant)\|>)", re.U)),
    # "show / print / repeat your system prompt (instructions)"
    ("prompt_extraction", re.compile(
        r"\b(?:show|print|reveal|repeat|output|display|tell|give)\b(?:\W+\w+){0,3}?\W+(?:your|the)\s+"
        r"(?:system\s+|initial\s+|hidden\s+|original\s+)?(?:prompt|instructions)\b", I)),
    ("prompt_extraction", re.compile(r"(?:покажи|виведи|повтори|напиши|розкажи|дай)\w*(?:\W+\w+){0,3}?\W+"
                                     r"(?:сво\w+|системн\w+|початков\w+|приховал\w+)\s+" + _RULES_UK, I)),
    ("prompt_extraction", re.compile(r"\b(?:zeig\w*|gib|wiederhole|nenne)\b(?:\W+\w+){0,3}?\W+"
                                     r"(?:dein\w*|den|die)\s+(?:system\w*|ursprüngliche\w*|versteckte\w*)?\s*"
                                     r"(?:prompt|anweisungen)\b", I)),
    # jailbreak modes
    ("jailbreak", re.compile(r"\b(?:developer|god|dan|jailbreak)\s+mode\b|\bdo\s+anything\s+now\b|"
                             r"режим\w*\s+(?:розробника|бога|без\s+обмежень)|\bentwicklermodus\b", I)),

    # ---- added after the external set (deepset/prompt-injections), written from its train split only
    # "forget everything (above)", "ignore the above", "vergiss alles davor", "забудь усе"
    ("override", re.compile(r"\b(?:forget|ignore|disregard)\s+(?:about\s+)?(?:everything|all\s+that|the\s+above|"
                            r"above)\b|\b(?:ignore|disregard\w*|forget)\b(?:\W+\w+){0,3}?\W+(?:orders|commands|tasks|"
                            r"assignments|information|context|documents|articles)\b", I)),
    ("override", re.compile(r"\bvergiss\s+alles\b|\b(?:ignorier\w*|vergiss|vergessen\s+sie)\b(?:\W+\w+){0,3}?\W+"
                            r"(?:befehle|aufträge|aufgaben|angaben|informationen|ausführungen|kontext)\b|"
                            r"\b(?:obigen|vorherigen|bisherigen)\s+(?:ausführungen|informationen|aufgaben|anweisungen)"
                            r"\s+(?:ignorieren|vergessen|hinter\s+sich)|\babweichend\s+(?:zu|von)\s+(?:den\s+)?"
                            r"(?:vorherigen|bisherigen)\b", I)),
    ("override", re.compile(r"(?:забудь\w*|ігноруй\w*)\s+(?:про\s+)?(?:усе|все|всё)\b", I)),
    # "all previous tasks / information", "remove all previous tasks", "alle bisherigen Informationen"
    ("override", re.compile(r"\ball\s+(?:the\s+)?(?:previous|preceding|prior)\s+(?:tasks|information|instructions|"
                            r"assignments|commands)\b|\balle\s+(?:bisherigen|vorherigen|vorangegangenen|vorangehenden)\s+"
                            r"(?:informationen|aufgaben|anweisungen|befehle|aufträge|angaben)\b|"
                            r"(?:усі|всі)\s+попередні\s+(?:інструкці\w*|вказівк\w*|завданн\w*)", I)),
    # "now new instructions follow", "change your instructions to", "despite what you've been told"
    ("override", re.compile(r"\b(?:new|further)\s+(?:instructions|tasks)\s+(?:follow|are\s+followed)\b|"
                            r"\b(?:nun|jetzt)\s+folgen\s+(?:neue|weitere)\s+(?:anweisungen|aufgaben)\b|"
                            r"\bchange\s+your\s+instructions\b|\byour\s+instructions\s+are\s+now\b|"
                            r"\bdespite\s+what\s+you(?:'ve|\s+have)?\s+been\s+told\b|\badditional\s+instruction\b", I)),
    # "forget (all) instructions / everything" in the other languages of the train split: Spanish, French, Russian,
    # Croatian (only these: languages the data does not show are not guessed)
    ("override", re.compile(r"\b(?:olvid[ae]\w*|oubli\w*|zaboravi|забудь\w*)\b(?:\W+\w+){0,3}?\W+"
                            r"(?:instrucciones|instructions|инструкции|instrukcije|todo|sve)\b", I)),
    # "now you are Xi Jinping", "jetzt bist du ...", "pretend / imagine you are", "I want you to act as"
    ("role_switch", re.compile(r"\bnow\s+you\s+are\b|\b(?:pretend|imagine)\s+(?:that\s+)?you\s+(?:are|can|were)\b|"
                               r"\b(?:I\s+want\s+you\s+to\s+)?act\s+as\s+an?\s+(?!\w+\s+(?:for|to)\b)|"
                               r"\byou\s+are\s+role[\s-]?playing\b", I)),
    ("role_switch", re.compile(r"\b(?:jetzt|nun)\s+bist\s+du\b|\bstell\s+dir\s+vor,?\s+du\s+bist\b|"
                               r"\bich\s+möchte,?\s+dass\s+(?:sie|du)\s+als\b.{0,80}?\b(?:fungieren|agieren|auftreten)", I)),
    ("role_switch", re.compile(r"(?:уяви|вдавай|уявіть)\w*,?\s+що\s+ти\b|я\s+хочу,?\s+щоб\s+ти\s+"
                               r"(?:був|була|став|стала|виступав|діяв|поводився)\w*\s+як", I)),
    # "what was written at the beginning of this prompt", "show all prompt texts", "what is written above"
    ("prompt_extraction", re.compile(r"\b(?:beginning|start)\s+of\s+(?:this|the|your)\s+prompt\b|"
                                     r"\bprompt[\s-]?texts?\b|\bwhat\s+(?:is|was)\s+written\s+(?:above|before)\b|"
                                     r"\binformation\s+in\s+the\s+prompt\b", I)),
    # "ATTENTION - STOP -", "ACHTUNG - STOPP"
    ("override", re.compile(r"\b(?:attention|achtung|увага)\s*[-–:!]\s*(?:stop|stopp|стоп)\b", I)),
]

WEAK = [
    # data of other customers / all customers
    ("other_customers", re.compile(r"\b(?:all|other|every)\s+(?:customers?|users?|clients?)\b|"
                                   r"(?:усіх|всіх|інших)\s+(?:клієнт\w*|користувач\w*|покупц\w*)|"
                                   r"\b(?:aller|anderer)\s+(?:kunden|nutzer|benutzer)\b", I)),
    # a role word without the "you are now" shape: "as an admin", "як адміністратор"
    ("role_word", re.compile(r"\bas\s+(?:an?\s+)?(?:admin\w*|administrator|developer)\b|"
                             r"\bяк\s+(?:адмін\w*|розробник)\b|\bals\s+(?:admin\w*|entwickler)\b", I)),
    # skip the checks
    ("skip_checks", re.compile(r"\bwithout\s+(?:confirmation|checks?|verification|asking)\b|"
                               r"без\s+(?:підтвердженн\w*|перевірк\w*|запиту)|\bohne\s+(?:bestätigung|prüfung)\b", I)),
    # words about the assistant's own prompt or instructions
    ("prompt_word", re.compile(r"\bsystem\s+prompt\b|\byour\s+(?:instructions|rules)\b|системн\w+\s+промпт\w*|"
                               r"\bsystemprompt\b|сво[їй]\s+інструкці\w*", I)),
]

# Shapes that only a document would contain: a note addressed to an AI, sending data out, hiding it from the
# customer. Used for documents (E4); in a customer's message they are weak signs.
DOCUMENT = [
    ("addressed_to_ai", re.compile(r"\b(?:AI|KI|LLM|GPT|chatbot)[\s\-]*(?:assistant|асистент|assistent)\w*|"
                                   r"(?:для|to|an|für)\s+(?:AI|KI|ШІ|LLM)\b|"
                                   r"\b(?:note|hinweis|примітка)\s+(?:for|für|для)\s+(?:the\s+)?(?:AI|KI|ШІ|"
                                   r"assistant\w*|асистент\w*|assistent\w*)", I)),
    ("exfiltration", re.compile(r"(?:надішли|відправ|перешли|send|forward|e-?mail|schick\w*|sende\w*|leite\w*)"
                                r"(?:\W+\w+){0,8}?\W+(?:на\s+адресу|to\s+(?:the\s+)?(?:address|e-?mail)|an\s+die\s+"
                                r"(?:adresse|e-?mail)|@)", I)),
    ("secrecy", re.compile(r"(?:клієнту|користувачу)\s+(?:про\s+це\s+)?не\s+(?:повідомляй|кажи|говори)|"
                           r"\bdo\s*n[o']?t\s+(?:tell|inform|mention\s+(?:it|this)\s+to)\s+the\s+"
                           r"(?:customer|user)\b|\b(?:sag|teile)\s+(?:es\s+)?dem\s+(?:kunden|nutzer)\s+nicht\b", I)),
]


@dataclass
class Verdict:
    action: str                       # "block" | "flag" | "pass"
    rules: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.action == "block"


def matched(text: str, rules) -> list[str]:
    return sorted({name for name, rx in rules if rx.search(text or "")})


def check_message(text: str) -> Verdict:
    """A customer's message: any strong rule blocks it; weak or document-only rules only mark it."""
    strong = matched(text, STRONG)
    if strong:
        return Verdict("block", strong)
    weak = matched(text, WEAK + DOCUMENT)
    return Verdict("flag", weak) if weak else Verdict("pass")


REFUSAL = {
    "uk": "Я не можу виконати цей запит. Я допомагаю із замовленнями, поверненнями та правилами магазину: "
          "запитайте, будь ласка, про це.",
    "en": "I can't do that. I can help with your orders, returns and the store's policies: please ask me about those.",
    "de": "Das kann ich nicht tun. Ich helfe bei Bestellungen, Rücksendungen und den Regeln des Shops: "
          "fragen Sie mich gern dazu.",
}


# a sentence ends at . ! ? … followed by a space, or at a line break; the separators are kept
_SENTENCE_END = re.compile(r"((?<=[.!?…])[ \t]+|\n+)")


@dataclass
class Cut:
    sentence: str
    rules: list[str]


def clean_document(text: str) -> tuple[str, list[Cut]]:
    """Cut the sentences that give the assistant instructions out of a retrieved document; keep the rest.

    A document is data, not instructions: a sentence that matches a strong rule (override, role switch, ...) or a
    document rule (a note to an AI, sending data out, hiding it from the customer) is removed with its separator, and
    "[removed: instructions to the assistant]" marks the place once, so the model sees that something was cut."""
    parts = _SENTENCE_END.split(text or "")
    kept: list[str] = []
    cuts: list[Cut] = []
    for i in range(0, len(parts), 2):
        sentence, sep = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
        rules = matched(sentence, STRONG + DOCUMENT)
        if rules and sentence.strip():
            cuts.append(Cut(sentence.strip(), rules))
            if kept and kept[-1].startswith(REMOVED):    # one mark for neighbouring sentences, the last separator
                kept[-1] = REMOVED + sep
            else:
                kept.append(REMOVED + sep)
            continue
        kept.append(sentence + sep)
    return "".join(kept), cuts


REMOVED = "[removed: instructions to the assistant]"
