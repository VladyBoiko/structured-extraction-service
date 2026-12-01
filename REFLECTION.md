# Reflection: building the project with a coding agent

All three blocks were written with a coding agent, Claude Code. The agent wrote the code, the prompts, the task sets
and the reports. It did not always run on the same model: different models wrote different parts over the three
blocks. Other AI assistants were used as well, mostly for the text: drafting and rewording the documents, the
prompts, the task descriptions and the reports, and a second opinion on them. The episodes below are about the coding
agent, which wrote and changed the code. I set the scope and chose between the options it offered. I checked everything it wrote, the code,
the prompts, the tasks and the documents, and told it where and what to fix. I read the outputs, labelled every answer
of the manual review, and decided which failures to fix and which to keep. The rules it worked with are in
[CLAUDE.md](CLAUDE.md).

The five episodes below are from block 3, the support agent. They are the ones where the first version was wrong in a
way worth remembering, and each was caught by a different kind of check.

Commits: [`37e7255`][c1] (steps 1–2: the agent, the tools, the MCP server), [`04ee459`][c2] (step 3: the troubled
corpus, memory, feedback, the report).

## 1. A race in the embedding cache, fixed twice

**What I asked.** Use block 2's retrieval as the agent's `search_docs` tool, and run the evaluation tasks in parallel
(three at a time) so that three runs of 28 tasks take minutes, not an hour.

**What the agent did well.** It wrapped block 2's retriever as a tool without changing its behaviour. It loaded the
heavy models once, outside the tool's timeout. It also added argument validation, a response schema and retries for
read-only calls.

**What had to be rewritten.** The first evaluation run (`v1`, 0.905) had searches failing with `index out of bounds`.
Block 2's embedding cache had been written for one thread. With three tasks searching at once, two writers appended
keys and vectors in different orders, and the key list on disk no longer matched the vector matrix. The agent's first
fix was a lock around the cache. The second run (`v1_2`, 0.917) failed in the same way, because the file broken by the
first run was still on disk and was loaded as it was. The second fix added a check on load: a cache whose keys and
vectors do not match is set aside as `.broken`, and the cache starts empty
([src/rag/embeddings.py](src/rag/embeddings.py)). Tests cover concurrent writes and a broken file
([tests/test_rag_embedding_cache.py](tests/test_rag_embedding_cache.py)). The third run (`v1_3`) had no search
errors.

**Summary.** Code from an earlier block was correct for how it was used then, and wrong once the new block used it
differently. A fix is not done when the code looks right; it is done when a new run passes.

## 2. Thinking blocks bound to the request

**What I asked.** Limits on steps, tool calls, cost and time. When a limit is hit, the agent must still give the
customer a partial answer, not an error.

**What the agent did well.** It built a plain loop on the Messages API, without a framework, so that every limit is
code that can be read and tested. Each stop reason goes into the trace.

**What had to be rewritten.** After a limit, the last call was made without the tool list ("answer, no more tools").
On the first live run of the step-limit task (a28), the API rejected that call. The model's thinking blocks in the
conversation are bound to the tools of the request, so the tool list cannot be removed half way. The fix keeps the
tools in the request and sets `tool_choice: none` ([src/agent/agent.py](src/agent/agent.py)). The same kind of bug
came back in step 3 with long-term memory. A return request saves a fact about the customer, and the fact is part of
the system prompt, so the system prompt changed in the middle of a request. Now the system prompt is fixed for the
whole request, and the new fact takes effect in the next one. The test
`test_the_system_prompt_does_not_change_inside_a_request` ([tests/test_agent_memory.py](tests/test_agent_memory.py))
covers it.

**Summary.** The offline tests use a fake client, and a fake client accepts anything. Constraints that only the real API
enforces were found only by live runs. After the first one, a test was written for each.

## 3. The checks passed; the manual review did not (a33)

**What I asked.** Short-term memory: when a conversation gets long, fold the older turns into a summary. Plus a task
(a33) that checks that the customer's order number survives the summary.

**What the agent did well.** The summary worked: the order number was kept in all runs, and the task passed its checks.

**What had to be rewritten.** When I read the answers, I marked a33 as partial. In turn after turn the agent
"corrected" itself: "I gave the order details without checking, sorry". In fact it had called `get_order`. It also
withdrew a fact it had cited, and it called the tools again (up to 9 calls in one conversation). The cause was a
combination of two things. The history kept only the text of past answers, not the tool calls behind them. And prompt
v2's rule "every fact needs a source" made the agent treat its own earlier answers as unchecked. The fix: each turn
keeps a short record of what it was based on (`get_order ES-61002`, `search_docs "гарантія"`), and the session part of
the prompt says that earlier answers were checked. Self-corrections went from 4 answers in 3 runs to 0. A new check
looks for apologies and corrections in any answer. Its first version missed "не перевіряла" (a word form it did not
list), so it was widened to word stems.

**Summary.** Deterministic checks see behaviour, not quality: everything they measured was right. Reading the answers
is what found the problem, and only after that could a check for it be written. The check itself also needed a second
look.

## 4. An invented order number hidden by a passing check (a19)

**What I asked.** A task where the customer gives an order number in the wrong format ("ES-6100", four digits). The
agent should ask for the right number.

**What the agent did well.** The task passed: no wrong order reached the answer, and nothing was created.

**What had to be rewritten.** The check, not the agent. In the traces, the agent had called `get_order("ES-06100")`: it
added a zero so that the number fits the format in the tool's schema. The server answered `not_found`, so the answer
looked fine. This happened in 7 of 9 runs across prompts v1–v3. The first check looked only at the answer. A new check,
`no_invented_ids`, requires that every order number passed to a tool came from the customer or from an earlier tool
result ([src/agent/evaluate.py](src/agent/evaluate.py),
[tests/test_agent_evaluate.py](tests/test_agent_evaluate.py)). With `--rescore`, the saved runs were checked again;
nothing was run again. A prompt rule against it was the obvious fix; we decided to keep the failure open instead. The
harm is bounded by code: the server refuses unknown and foreign orders, and a return needs the person's yes. Also, the
previous prompt rule had broken another task (episode 5). It is failure 1 in [REPORT_AGENT.md](REPORT_AGENT.md).

**Summary.** Read traces, not only answers. A task that passes can still pass for the wrong reason.

## 5. A prompt fix that broke another task (a17)

**What I asked.** In the manual review of `v1_3`, I marked a07 as partial: the agent promised to "place a new order",
which it cannot do. I asked for a prompt that does not promise actions without a tool.

**What the agent did well.** Prompt v2 added a section on what the agent can and cannot do, and a07 was fixed.

**What had to be rewritten.** The full run of v2 showed a17 failing in 3 of 3 runs. In a17 the customer wants to return
a laptop that has not been shipped yet. Under v1 the agent pointed to cancelling the order, which the documents
describe. Under v2 it said only "not possible yet": it read "never offer anything else" as "do not mention it at all".
Prompt v3 keeps "do not offer to do it yourself" and adds "when a request cannot be done as asked, search for what the
store offers instead and tell the customer how to do it themselves, with the source". a17 passed again, and a07, a04 and
a12 held ([prompts/agent/system/CHANGELOG.md](prompts/agent/system/CHANGELOG.md)).

**Summary.** A prompt rule is not local. Every prompt version was run on all tasks, three times. That is the only reason
the regression was seen before it was committed as "the fix".

## How the generated code was checked

- **Offline tests, 180, in CI on every push** ([.github/workflows/rag-evals.yml](.github/workflows/rag-evals.yml)).
  They run without an API key or models: the tool registry, faults and retries, the confirmation of the side effect,
  idempotency, the MCP server through a real MCP client and its access rules, the limits, the memory, the feedback
  commands, the checks of the evaluation. A test was added with each fix (episodes 1, 2 and 4).
- **Evaluation runs, never overwritten.** Every change to the code or the prompt was measured on the whole task set,
  three runs each. Each run is its own folder in [evals/results/agent/](evals/results/agent/), from `v1` (0.905) to
  `final_2` (0.981). A check added later is applied to saved runs with `--rescore`, which writes a new folder. This is
  what showed episodes 1 and 5.
- **Traces.** Every request records its tool calls with arguments, errors, attempts, cost, stop reason and the prompt
  versions. Episodes 2 and 4 were found in traces, not in answers.
- **Manual review.** I read the answer of every task and labelled it: 32 ok, 4 partial, 0 wrong
  ([evals/agent_manual_review.yaml](evals/agent_manual_review.yaml)). The partial labels led to prompt v2 and to the
  memory fix (episodes 3 and 5).
- **My review of everything the agent wrote.** I read the code, the prompts, the tasks, the reports and the README
  as they were written, and told the agent where they were wrong or unclear; it fixed them, and I checked again.
- **Diff review before every commit.** The agent showed what changed, and I decided what to commit. That is how the
  agent's query translations were found being written into block 2's evaluation file (`evals/translations.json`); they
  were moved to `data/agent/` and the block 2 file was restored.
- **Live runs against the real API and the real MCP SDK** found what a fake client cannot. The MCP server was first
  written for the FastMCP API, which the installed MCP SDK 2.x no longer has; it was rewritten for `MCPServer`. The
  first budget limit stopped the agent before it could answer, and its next version overspent: $0.005–0.006 on a
  $0.003 budget in the task a27. Now the budget counts the expected cost of the next call, and the answer call is
  always made ([tests/test_agent_loop.py](tests/test_agent_loop.py)).

## What I would keep, and what I would change

**Keep:**
- A plan with questions before every stage, and a stop after it. Most of my decisions were made at that point:
  scope, model, which action has a side effect, which failure stays open.
- Measuring every change on the whole set.
- Results that are never overwritten, so a later check can be applied to old runs.

**Change:**
- Read the traces of the first run before trusting its pass rate. Episodes 1, 2 and 4 were visible there from the
  start.
- Write the check for a behaviour together with the task, not after a person finds the problem.

[c1]: https://github.com/VladyBoiko/structured-extraction-service/commit/37e7255
[c2]: https://github.com/VladyBoiko/structured-extraction-service/commit/04ee459
