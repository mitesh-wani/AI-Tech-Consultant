# AI Tech Consultant

One system that knows a software product, answers its customers' emails, and turns client meetings into a scope of work. A human approves everything before it goes out.

Built for the Business Labs capstone, using the public Brilliant Directories help center.

## The three parts

| Folder | What it does | Port |
|---|---|---|
| `task1_brain` | Reads 1,718 help-center pages (text and screenshots). Answers with sources. Says "I don't know" when unsure and sends the question to a human expert. Refreshes daily. | 8010 |
| `task2_inbox` | Sorts customer emails, drafts replies using Task 1, learns from every human edit. After 20 untouched sends of one kind, that kind can send itself. | 8020 |
| `task3_scope` | Turns meeting transcripts into requirements, hour estimates and a proposal. After a second meeting, shows what changed and what to quote extra. | 8030 |

Tasks 2 and 3 call Task 1 over HTTP only. They never import its code. All three tasks are Python 3.12 (FastAPI, Pydantic, SQLite).

## Run it

1. Create a `.env` file in the repo root:

```
LLM_PROVIDER=gemini                  # "anthropic" is the default in code
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_API_KEY=your-key
ANTHROPIC_API_KEY=your-key           # needed for the Claude runs
```

2. Set up each task once (PowerShell):

```
cd task1_brain
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

Repeat in `task2_inbox` and `task3_scope`.

3. Build Task 1's memory once (about 25 minutes for the crawl):

```
python -m app.crawler
python -m app.parser
python -m app.indexer
python -m app.vision --limit 100
```

4. Start the three services, one terminal each:

```
python run_server.py
```

Open `http://127.0.0.1:8010` (chat), `:8020` (inbox) and `:8030` (scope).

5. Run the tests with `pytest` inside each task folder.

> One-command run (`docker compose up`): TODO. Not done. Use the three terminals above.

## Good to know

- The free Gemini tier allows about 15 requests a minute, shared by all three services. Run one live job at a time.
- Daily refresh: `python -m app.refresh` (Task 1), also scheduled inside the server.
- Documents: `DESIGN.md` (why), `EVALS.md` (numbers), `AI_LOG.md` (how I used the AI tool).