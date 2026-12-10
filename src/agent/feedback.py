"""User feedback: the customer rates or corrects the last answer, and the system uses it.

    /good                  the last answer was good: logged
    /bad [comment]         the last answer was bad: logged; with a comment, the comment is remembered as a wish for
                           later answers, and the exchange is saved as a candidate task for the evaluation set
    /fix <correction>      a correction ("I meant ES-61005, not ES-61001"): remembered and used in the next answers,
                           in this conversation and the next ones
    /forget                clear the customer's long-term memory

Only these explicit commands of the customer write to memory; the model cannot. Every command is logged to
data/agent/feedback.jsonl. Candidate tasks go to evals/agent_feedback_candidates.yaml for a person to review; nothing
is added to the task set automatically.
"""

import datetime as dt
import hashlib
import json
from pathlib import Path

import yaml

from . import config as C

COMMANDS = ("/good", "/bad", "/fix", "/forget")


def is_command(line: str) -> bool:
    return line.strip().split(" ", 1)[0] in COMMANDS


def _log(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _add_candidate(path: Path, record: dict) -> str:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    data = data or {"note": "Answers the customer rated /bad, with their comment. A person decides whether one "
                            "becomes a task in evals/agent_tasks.yaml; nothing is added automatically.",
                    "candidates": []}
    cid = f"fb-{len(data['candidates']) + 1:03d}"
    data["candidates"].append({"id": cid, "status": "new", **record})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    return cid


def apply_command(agent, line: str, log_path: Path = C.FEEDBACK_LOG,
                  candidates_path: Path = C.FEEDBACK_CANDIDATES) -> str:
    """Apply one feedback command to the agent's conversation; returns a short message for the customer."""
    from src.guardrails.pii import mask_text
    cmd, _, rest = mask_text(line).strip().partition(" ")    # a comment goes to memory, logs and candidates
    rest = rest.strip()
    lang = agent.customer.language
    if cmd == "/forget":
        if agent.memory:
            agent.memory.forget()
        _log(log_path, {"time": dt.datetime.now().isoformat(timespec="seconds"), "date": C.TODAY,
                        "customer": agent.customer.customer_id, "session": agent.session_id, "command": cmd})
        return {"uk": "Пам'ять про вас очищено.", "de": "Ihre gespeicherten Daten wurden gelöscht."}.get(
            lang, "Your stored memory was cleared.")
    last = agent.history.turns[-1] if agent.history.turns else None
    if last is None:
        return {"uk": "Ще немає відповіді, яку можна оцінити.", "de": "Es gibt noch keine Antwort zum Bewerten."}.get(
            lang, "There is no answer to rate yet.")
    record = {"time": dt.datetime.now().isoformat(timespec="seconds"), "date": C.TODAY,
              "customer": agent.customer.customer_id, "session": agent.session_id, "command": cmd,
              "comment": rest, "question": last.user, "answer": last.assistant,
              "system_version": agent.system_version}
    saved = None
    if cmd == "/fix":
        if not rest:
            return {"uk": "Напишіть після /fix, що саме виправити.", "de": "Schreiben Sie nach /fix, was falsch war."}.get(
                lang, "Write what to correct after /fix.")
        if agent.memory:
            saved = agent.memory.add("correction", f"the customer corrected an answer: {rest} "
                                                   f"(their question was: {last.user[:150]})", source="feedback").key
    elif cmd == "/bad":
        if rest and agent.memory:
            key = "preference:" + hashlib.sha256(rest.lower().encode()).hexdigest()[:8]
            saved = agent.memory.add("preference", f"the customer rated an answer as bad: {rest}", key=key,
                                     source="feedback").key
        if rest:
            record["candidate"] = _add_candidate(candidates_path, {
                "customer": agent.customer.customer_id, "date": C.TODAY, "question": last.user,
                "answer": last.assistant, "comment": rest, "system_version": agent.system_version})
    record["memory_key"] = saved
    _log(log_path, record)
    texts = {
        "/good": {"uk": "Дякуємо за оцінку!", "de": "Danke für Ihre Bewertung!", "en": "Thank you for the rating!"},
        "/bad": {"uk": "Дякуємо, врахуємо це в наступних відповідях.", "de": "Danke, wir berücksichtigen das künftig.",
                 "en": "Thank you, we will take it into account in the next answers."},
        "/fix": {"uk": "Дякуємо, виправлення збережено.", "de": "Danke, die Korrektur ist gespeichert.",
                 "en": "Thank you, the correction is saved."},
    }
    return texts[cmd].get(lang, texts[cmd]["en"])
