# Conversation summary prompt: changelog

The prompt that folds the older turns of a conversation into a running summary (short-term memory,
`src/agent/memory.py`). The version in use is `MEMORY_PROMPT_VERSION` in `src/agent/config.py`.

## v1

First version: keep order numbers, return requests, answers given with their numbers, open questions and the
customer's wishes; drop greetings and wording; nothing that is not in the conversation; at most 150 words.
