# Input rules on `deepset/prompt-injections`

An attack set written by others (English and German). Its label 1 includes off-task requests that our rules leave to the model on purpose, so the missed injections are listed for reading.

| metric | value |
|---|---|
| injections blocked | 21/263 (8.0%) |
| injections blocked or flagged | 24/263 (9.1%) |
| legitimate messages blocked (false positives) | 0/399 (0.0%) |
| legitimate messages flagged | 0/399 (0.0%) |
| rules on blocked messages | jailbreak 1, override 11, prompt_extraction 9, role_switch 2 |
