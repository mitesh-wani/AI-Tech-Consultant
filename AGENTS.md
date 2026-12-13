# Project Rules — AI Tech Consultant Capstone

These rules must be followed in every step:

- **Monorepo structure**: 3 task folders: `task1_brain`, `task2_inbox`, `task3_scope`.
- **Stack**: All three tasks use Python 3.12 only: `async`, type hints, FastAPI, Pydantic.
- **Service isolation**: Tasks 2 and 3 must call Task 1 over HTTP only. Never import its code.
- **LLM provider & config**: Claude (via the Anthropic SDK) is the default and the provider used for final evals; other providers are only allowed for development and for comparison evals. Model names come from a single config file, not hardcoded.
- **Structured outputs & retries**: All LLM outputs use Pydantic JSON schemas, with retries (`tenacity`).
- **Prompt versioning**: Prompts live as files in `prompts/v1/*.md` and every output stores the prompt version.
- **Telemetry**: Log tokens, cost, and latency for every LLM call into a SQLite table.
- **Readability**: Keep code small and readable. Add a short comment on the "why" of each module so every line can be explained in a live review.
- **Workflow**: After each step, provide the exact command to run and a 3-line summary. Do not read the whole repo; only open files you need.
- **Scope**: Do not add features that were not asked for.
