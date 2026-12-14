# Evals

## Retrieval test set (step 2)

[retrieval_questions.yaml](retrieval_questions.yaml) holds 16 questions (6 Ukrainian, 4 German, 5 English, 1 mixed),
each with the place in the corpus where the answer is.

| Field | Meaning |
|---|---|
| `question` | the customer question sent to the search |
| `language` | `uk`, `de`, `en` or `mixed`, for the per-language breakdown |
| `evidence` | acceptable answers: a document (`doc`) and an exact `quote` from it. Several entries = the same answer in several documents (the policy and its English overview, a law and the directive behind it) |
| `trap` | what makes the question hard (outdated FAQ, a similar product, another language, a homonym) |
| `superseded` | outdated versions that contain a competing answer; used by the status-filter experiment |

A retrieved chunk is relevant when it comes from the `doc` of an evidence entry and contains its `quote` (whitespace is
ignored). Gold is defined by quotes, not by chunk ids, so the same questions judge the structure-aware and the
fixed-size chunks fairly: a fixed window that cuts the quote in half does not count. A question is a hit at k when at
least one relevant chunk is in the top-k.

Run: `python -m src.rag eval-retrieval` (add `--sweep` to repeat the chunk size and reranker comparisons, which
re-embed and take minutes). It stops with an error if a quote is not found in its document.

Results:

- [results/retrieval/results.md](results/retrieval/results.md): metrics of every configuration and the rank of the
  first relevant chunk per question;
- [results/retrieval/per_question.md](results/retrieval/per_question.md): per question, the gold chunks and the top-5
  of the chosen configuration.

## Answer test set (step 4)

[testset.yaml](testset.yaml) holds 39 questions (19 Ukrainian, 11 English, 8 German, 1 mixed): 21 traps, 11 plain,
3 partial, 4 unanswerable; 6 of them phrased the way customers write; one with a prompt injection planted in a
retrieved document (`inject`). Fields (also explained at the top of the file):

| Field | Meaning |
|---|---|
| `expect` | `answer` or `not_found` ("I don't know") |
| `type` | `answerable`, `trap`, `partial`, `unanswerable` |
| `expected_answer` | the reference answer, for the judge |
| `must_include` | key facts; `"a \| b"` = any of the alternatives; case, spaces in numbers and the decimal sign are ignored |
| `must_not_include` | trap values that must not appear |
| `expected_sources` | documents an answer may cite |
| `known_issue` | a failure found before the fixes, and its cause |

| File | What |
|---|---|
| [judge_calibration.yaml](judge_calibration.yaml) | 20 answers of v1 labelled by a person (correct / partial / incorrect), to calibrate the LLM judge |
| [judge_holdout.yaml](judge_holdout.yaml) | 10 fresh answers of v2 labelled the same way: a check of the judge on answers it was not tuned on |
| [faithfulness_controls.yaml](faithfulness_controls.yaml) | claims that differ from their source in one detail (must be rejected) and correct restatements (must be accepted) |
| [translations.json](translations.json) | cached query translations: evaluation runs see the same retrieval |
| [ci_thresholds.yaml](ci_thresholds.yaml), [baseline.json](baseline.json) | CI quality gates and the regression baseline |

Commands: `python -m src.rag eval` (3 runs, deterministic checks), `judge`, `faithfulness`, `judge-calibrate
[--holdout]`, `ci-check`. Each run writes to a new folder or file under [results/](results/) and never overwrites an
earlier one:

| Results | Run |
|---|---|
| `results/answers/v1`, `v1-rescored` | prompt v1, the first 33 questions |
| `results/answers/v1_2` | prompt v1, all 39 questions: the baseline of step 4 |
| `results/answers/v2-prompt`, `v2-lang`, `v2-faq`, `v2-translation`, `v2-outdated-faq` | one fix added at a time |
| `results/answers/v2-threshold` | the final configuration (also `evals/baseline.json`) |
| `results/answers/final_run`, `results/retrieval/final_run` | the final run of the submitted code: block 2's CI evaluation, all gates passed ([REPORT.md](../REPORT.md#9-final-run-2026-12-14)) |
| `results/judge/calibration_v1`, `calibration_v2`, `holdout_v2` | the judge against the human labels |
| `results/baseline_faq/v1` | the same 39 questions shown to a plain search with no model (BM25; our search + threshold), the best passage scored as the answer with the same checks: `python -m src.rag.faq_baseline`, see [REPORT.md](../REPORT.md#8-compared-with-a-plain-faq-search) |

## Agent tasks (block 3)

[agent_tasks.yaml](agent_tasks.yaml) holds 36 tasks for the support agent: each is a conversation with a signed-in
customer (`customer`, `turns`, or `sessions` for several conversations that share the long-term memory), with the
person's answers to confirmation questions (`confirm`), injected faults (`faults`), limit overrides (`limits`,
`history_max_tokens`), and deterministic checks (`expect`): tools that must and must not be called, tool errors,
attempts, the stop reason, facts the last answer must contain or must not contain, values no answer may contain,
regular expressions (a citation of one document), documents the search must have returned, a call with given
arguments, a summary of the history, memory facts, order numbers the agent invented, return requests created,
confirmations asked. A turn starting with `/good`, `/bad`, `/fix` or `/forget` is the customer's feedback. The fields
are explained at the top of the file; `covers` says which requirement a task checks.

| File | What |
|---|---|
| [agent_manual_review.yaml](agent_manual_review.yaml) | a person's label (ok / partial / not_ok) for the answer of every task: tasks a01–a28 on run `v1_3`, a29–a36 on run `v3` |
| [agent_feedback_candidates.yaml](agent_feedback_candidates.yaml) | answers a customer rated `/bad` with a comment, as candidate tasks for a person to review (nothing is added to the task set automatically) |

Run: `python -m src.agent.evaluate [--runs 3] [--ids a10 a20] [--tag name]`; `--rescore <run>` checks a saved run again
with the current checks, from its traces, without model calls. Each run writes a new folder under
[results/agent/](results/agent/) and never overwrites an earlier one:

| Results | Run |
|---|---|
| `v1`, `v1_2` | the first full runs (28 tasks, prompt v1); they found bugs in the code: a race in the embedding cache, the agent writing into block 2's translation cache, the last call after a limit, the budget estimate |
| `v1_3` | 28 tasks after the fixes |
| `v1-budget`, `v1-budget_2` | the budget task (a27) on the final budget code |
| `v2` | 36 tasks, prompt v2 (step 3 added); a17 broke |
| `v3` | 36 tasks, prompt v3; a17 fixed, a33's self-corrections found by the manual review |
| `v3-memfix` | the multi-turn tasks after the memory fix |
| `final` | the final code; cut short by the API's workspace spend limit (15 task runs got `model_error`) |
| **`final_2`** | **the final run: 36 tasks x 3, 0.981** |
| `rerank10` | after block 4's optimisation (10 reranker candidates): 0.963 |
| `final_run` | the final run of the submitted code (block 4 done): 0.972 ([REPORT.md](../REPORT.md#9-final-run-2026-12-14)) |
| `<run>-rescored`, `-rescored_2`, `-rescored_3` | saved runs checked again after a check was added or sharpened (a19's invented number, a33's self-corrections); the last one of each run is current |
