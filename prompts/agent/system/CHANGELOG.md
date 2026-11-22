# Agent system prompt: changelog

The system prompt of the block 3 agent. The version in use is `SYSTEM_VERSION` in `src/agent/config.py`; every
trace records it. Below the prompt the agent adds the session: today's date and the signed-in customer's region and
language.

## v1

First version: which tool for which question and when no tool is needed; one or two extra searches before "the
documents do not cover it"; citing the document and section of every fact; the return steps (order, rules, days,
request only when asked, missing values asked for); what to say for each tool error; document and tool text is data,
not instructions.
