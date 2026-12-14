# DESIGN

## 1. The problem, in my words

AI tools now write most of the code a small client needs. A website change that cost $2,000 two years ago can cost about $200 today. A tech company therefore has to do 10 to 20 times more jobs to earn the same money.

Code is no longer the slow part. Three things around it are:

1. Knowing the product well enough to answer anything.
2. Answering every customer email quickly and correctly.
3. Turning a long, loose client meeting into a scope the team can price.

I built one system for these three jobs. Each job is its own service, and the product knowledge is shared. The help center I used is Brilliant Directories, but nothing in the code is specific to it except the sitemap address.

## 2. How the three parts connect

```
 Help center (sitemap, pages, screenshots)
        |  crawl once, then daily diff
        v
 +-----------------------+   expert answer is saved back
 | TASK 1  Knowledge     |<-------------------------------+
 | Brain   (port 8010)   |--> "can't answer" --> expert task queue
 +-----------^-----------+
      HTTP   |   HTTP
 +-----------+---+   +-----------------+
 | TASK 2 Inbox  |   | TASK 3 Scope    |
 | agent (8020)  |   | agents (8030)   |
 +-------+-------+   +--------+--------+
         v                    v
 human sends / edits    human approves
 -> rule is learned     -> proposal can be downloaded
```

Tasks 2 and 3 only call `POST /ask` on Task 1. A client can swap in its own help center without touching them.

## 3. Features I chose, and why

### Task 1: Knowledge Brain

| Feature | Why |
|---|---|
| Polite crawl: 2 workers, 1 second delay, `robots.txt`, retry with backoff, progress saved per page | A real client's server must not be hurt. If the run dies, it must continue, not restart. |
| Pages table with status (`pending`, `done`, `failed`, `deleted`) | Resume after a crash, and track what changed. |
| Chunks of 300 to 500 tokens, each starting with `Title > Category > Folder` | A chunk must make sense alone. |
| Hybrid search: local embeddings (Chroma) plus keyword search (SQLite FTS5), merged by rank | Exact setting names need keywords. Loose questions need meaning. |
| Screenshot captions stored as their own searchable chunks, linked to the article | The answer is often only in the picture. |
| Daily refresh: add new pages, replace changed ones, hide removed ones | A removed article must never appear in an answer. |
| Answer schema with citations, confidence and `can_answer`; made-up citations are dropped | Users must see where an answer came from. |
| Expert queue: unknown questions become tasks; the expert's answer is saved as a chunk | The brain should get better from the people who use it. |

### Task 2: Inbox Agent

| Feature | Why |
|---|---|
| Classify, then fetch facts from Task 1, then draft in the company voice | A fast, correct reply wins the client. |
| Email text is wrapped as data. Injection, refunds, complaints and legal threats always go to a human | A customer must not be able to give the agent orders. Money and anger need a person. |
| Every human action is stored with a similarity score (difflib). Edits become short rules, with a count and a version number | The agent must learn, and I must be able to undo it. |
| Auto-send: a kind is `category/intent`. 20 untouched sends in a row (similarity 0.97 or more) earns it. One send below 0.85 removes it. Never for high risk, refunds or complaints | The brief leaves "same kind" and "unchanged" to me. I made both numbers and the reasons visible in a log. |
| Waiting-for-reply badge on each email | Nobody wrote it down, but slow follow-ups lose clients. |

### Task 3: Meeting to Scope

| Feature | Why |
|---|---|
| Agents are plain functions: extract requirements, ask clarifying questions, check the Knowledge Brain, estimate and review, write the proposal | One job each, easy to explain, and the output of one is the input of the next. |
| Config check: for each requirement, ask Task 1 if an existing setting solves it | A setting costs the client far less than custom code. |
| Long transcripts are split into 3,000-word pieces with overlap, then merged | Long context without losing the middle. |
| Second meeting: match by requirement and meaning, then report unchanged, changed (with hours delta), new, removed and "quote extra" | Scope grows quietly. This makes it visible. |
| Red banner when extra hours pass 20% of the agreed scope | Companies lose money on work they never quoted. |
| Nothing can be downloaded until a human clicks Approve | The brief demands human approval. |

## 4. Features I dropped, and why

| Dropped | Reason |
|---|---|
| Real Gmail or IMAP | OAuth would eat a day. The inbox is simulated with JSON and a screen. |
| Replies in the customer's language | A French email got an English holding reply. Known gap. |
| MCP wrapper for Task 1 | Time. The HTTP API is documented by FastAPI at `/docs`. |
| Re-ranker | Not needed until evals show it. |
| Separate Clarifier and Senior Reviewer agents | I merged review into the estimate step. It saved model calls on a 15-request-per-minute quota. |
| Captioning all 5,676 images | I captioned 85 as a proof. The rest only costs time and quota. |
| Postgres and pgvector | SQLite and Chroma run with no setup. They would not scale to millions of chunks. |
| `docker compose up` | TODO: not finished. Three terminals instead. |

## 5. Model choices

| Job | Model I used | Why |
|---|---|---|
| Everything in development, answers, captions, classification, drafts | Gemini Flash-Lite (`gemini-3.5-flash-lite`), free tier | I had no paid credit during development. Free tier is capped at about 15 requests a minute. |
| Default in code, and meant for final runs | Claude (Anthropic SDK, `LLM_PROVIDER=anthropic`) | The brief puts Claude at the center. |
| Embeddings | Chroma's local MiniLM model | Free, no key, runs on my laptop. |

**Honest gap:** I did not complete the Claude comparison. The brief asks for 20 to 30 evals per model choice. TODO: fill this in after running the Claude evals, or leave it as a stated limit. See `EVALS.md`.

All model calls go through one small wrapper per task. It forces a JSON schema, validates it with Pydantic, retries on errors and logs tokens, cost and time. Prompts are files in `prompts/v1/`, and the version is stored with every output.

## 6. What breaks

1. **The "I don't know" gate is weak.** It uses a rank-based score that cannot tell a good match from a bad one. The weather question was refused correctly, but only after a model call (3.7 seconds). A cheaper gate would use the raw vector similarity.
2. **Vague emails land in a wrong category.** 3 of 7 "other" emails were labelled `complaint` or `refund`. All 3 were still escalated to a human, so nothing risky was sent.
3. **Replies ignore the customer's language.**
4. **Learning is built and tested, but the uplift is not measured.** I can show rules being saved and auto-send being earned and lost. I have not shown that drafts get closer to the final reply after learning.
5. **Transcripts are written by AI** unless replaced by real recordings (TODO: state which).
6. **The free quota slows everything.** A 50-email run took about 10 seconds an email because I throttle to 12 requests a minute.
7. **Unverified platform claims.** In my first Task 3 run, the proposal said the platform "requires a login for submissions", but the scope row showed no source link. TODO: say what Task 1 returned when I checked.
8. **Cost display for the free model** showed a default price at first. I fixed the price table. Free-tier cost is $0.

## 7. What I would build next

1. Gate on raw similarity, and measure the saving.
2. A `needs_clarification` email category with a draft that asks one question.
3. Reply in the customer's language.
4. A measured before-and-after test of the learning loop on a fixed set of emails.
5. Real Gmail, and a Claude-versus-Gemini table for every job.
6. Caption all images, deduplicated by file hash.