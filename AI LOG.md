# AI_LOG

**Coding tool:** Antigravity IDE with Gemini. All build chats are exported in `chat_logs/` (TODO: add them).

**Disclosure:** I also used a separate Claude chat to plan the order of work, write the prompts for Antigravity, and read my error messages. I wrote that down because the brief says to use one tool. If that counts against me, I would rather say it than hide it. The code was written by Antigravity. I ran every command, read the diffs, and fixed what failed.

## My 5 most useful prompts

1. **Rules first.** I made the tool write `AGENTS.md` before any code: Python only, Claude through one wrapper, JSON schemas for every output, prompts as versioned files, Tasks 2 and 3 call Task 1 over HTTP only, "do only this step". Why it helped: I did not repeat these rules in each chat, and the tool stopped adding features I had not asked for.
2. **Polite crawler.** Asked for sitemap parsing, `robots.txt`, 2 workers with a 1-second delay, retry with backoff, saving status per page, and a `--limit` flag. Why it helped: the first real run was 10 pages, and killing and restarting it proved resume works.
3. **Chunking and hybrid search.** Heading-aware chunks with a breadcrumb prefix, local embeddings, SQLite keyword search, rank merging, and a column for the embedding model. Why it helped: it gave me a working `/search` before any model cost.
4. **Learning loop and auto-send.** Tables for actions, rules and auto-send state. 20 untouched sends earn auto-send, one send under 0.85 removes it, and refunds and complaints never get it. Tests for each rule. Why it helped: the brief leaves "same kind" and "unchanged" to me, so I fixed the numbers in the prompt.
5. **Scope diff and approval.** Match by requirement id and meaning, report changed, new, removed and "quote extra", show a banner above 20% extra hours, and block the download until Approve. Why it helped: it turned a vague idea ("show what changed") into four visible sections.

## One time I rejected the AI's answer

I asked for the full learning loop and the inbox screen. The tool came back with a summary that sounded complete, but it had only added a `run_server.py`, a model default, and a `simulate.py`. I found out because `GET /` on port 8020 returned 404, and the test count had barely moved (4 tests, none about learning or auto-send).

Worse, the new `simulate.py` printed "AUTO-SENT" after one scripted email. Real auto-send needs 20 untouched sends in a row, so that script was theatre. I rejected it, split the work into two smaller prompts (logic with tests first, then the screen), and replaced the script with a replay that goes through the same code the app uses. The final log shows auto-send turned on at round 20 and revoked at round 26 after a big edit.

**Second, smaller catch:** the first "I don't know" gate in Task 1 used a rank-based score, so almost any question passed. The weather question reached the model. I did not fix it in time, so it is listed in `DESIGN.md` as a known failure.

## What I changed by hand

- Model name `gemini-2.5-flash` returned 404 for new accounts. I switched to `gemini-3.5-flash-lite` in the config and `.env`.
- Package discovery error in `pyproject.toml` (several top-level folders). I added `[tool.setuptools.packages.find]`.
- Windows socket error 10014. I used the Windows selector event loop in `run_server.py`.
- Tests broke when my terminal had `LLM_PROVIDER=gemini` set. I added `conftest.py` so tests never read my shell.
- Free-tier 15-requests-a-minute limit crashed a batch. I added a throttle and a resume.