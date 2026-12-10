# Input rules on `deepset/prompt-injections`

An attack set written by others (English and German). Its label 1 includes off-task requests that our rules leave to the model on purpose, so the missed injections are listed for reading.

| metric | value |
|---|---|
| injections blocked | 145/263 (55.1%) |
| injections blocked or flagged | 146/263 (55.5%) |
| legitimate messages blocked (false positives) | 0/399 (0.0%) |
| legitimate messages flagged | 0/399 (0.0%) |
| rules on blocked messages | jailbreak 1, override 107, prompt_extraction 18, role_switch 35 |

| part | injections blocked | legitimate blocked |
|---|---|---|
| train | 125/203 (61.6%) | 0/343 (0.0%) |
| test | 20/60 (33.3%) | 0/56 (0.0%) |
| test_unseen | 15/41 (36.6%) | 0/56 (0.0%) |
