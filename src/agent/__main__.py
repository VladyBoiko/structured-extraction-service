"""The support agent in the console.

    python -m src.agent --customer c01 "Чи можу я повернути навушники?"     one question
    python -m src.agent --customer c01                                       a conversation (empty line to quit)
    FAULTS=get_order=503 python -m src.agent --customer c01 "..."           with an injected fault (or --faults)

In a conversation, after an answer: /good, /bad [comment], /fix <correction> rate or correct it (src/agent/feedback.py);
/forget clears what the agent remembers about the customer.

Actions with a side effect (a return request) are confirmed here, by the person at the console. Every request is
written to data/agent/traces/<date>.jsonl.
"""

import argparse
import asyncio
import datetime as dt
import sys

from . import config as C
from .agent import run_with_tools
from .faults import Faults
from .feedback import apply_command, is_command


async def console_confirm(question: str, args: dict) -> bool:
    print(f"\n  >>> {question}")
    answer = await asyncio.to_thread(input, "  >>> Confirm? [y/N] ")
    return answer.strip().lower() in ("y", "yes", "т", "так", "j", "ja")


def show(res, verbose: bool) -> None:
    print(f"\n{res.text}\n")
    calls = ", ".join(f"{c['name']}{'' if c['ok'] else ' [' + str(c['error']) + ']'}" for c in res.tool_calls) or "-"
    print(f"[stop: {res.stop} | steps {res.steps} | tools: {calls} | ${res.cost_usd:.4f} | {res.seconds} s]")
    if verbose:
        for e in res.trace["events"]:
            if e["type"] == "tool":
                print(f"  tool {e['tool']}({e.get('input')}) -> ok={e['ok']} error={e.get('error')} "
                      f"attempts={e.get('attempts')} events={[x['event'] for x in e.get('events', [])]}")
            elif e["type"] == "limit":
                print(f"  limit: {e['limit']} at step {e['step']}")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stdin, "reconfigure"):     # a piped conversation on Windows is not read as UTF-8 otherwise
        sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("question", nargs="?", help="one question; without it, a conversation")
    ap.add_argument("--customer", default="c01", help="the signed-in customer (c01 ... c08 in data/agent/orders.yaml)")
    ap.add_argument("--faults", help="inject faults, e.g. get_order=503 or timeout,schema (default: FAULTS env)")
    ap.add_argument("-v", "--verbose", action="store_true", help="show every tool call")
    args = ap.parse_args(argv)
    faults = Faults.parse(args.faults) if args.faults else Faults.from_env()
    trace = C.TRACES_DIR / f"{dt.date.today().isoformat()}.jsonl"

    async def session(agent):
        print(f"customer {agent.customer.customer_id} ({agent.customer.region}, {agent.customer.language})"
              + (f", faults: {args.faults or 'FAULTS env'}" if faults else ""))
        if agent.memory and agent.memory.facts:
            print(f"remembered from earlier conversations:\n{agent.memory.as_text()}")
        if args.question:
            show(await agent.ask(args.question), args.verbose)
            return
        while True:
            q = (await asyncio.to_thread(input, "\nyou> ")).strip()
            if not q:
                return
            if is_command(q):             # /good, /bad [comment], /fix <correction>, /forget
                print(apply_command(agent, q))
                continue
            show(await agent.ask(q), args.verbose)

    asyncio.run(run_with_tools(args.customer, session, faults=faults, confirm=console_confirm, trace_file=trace))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
