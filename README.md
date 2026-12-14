# ShiftFill

**An AI agent that fills a home-care shift when a caregiver calls off or doesn't show up.**

A coordinator forwards a message like *"cant make mrs rao 9am, fever"*. ShiftFill works out which
visit it means, ranks the caregivers who are qualified, free and under their overtime cap,
drafts SMS offers, and **waits for the coordinator to approve them**. It texts small batches,
reads the replies ("yes", "can't sorry", "can do 10 instead?"), gives the shift to the first valid
yes, and hands anything unclear back to a human. A background monitor also catches visits where
nobody clocked in and starts the same flow on its own.

> Demo GIF: _placeholder — record the flow: forward call-off → approve batch → reply "yes" in the SMS simulator → filled._

![Incident detail](docs/screenshots/incident.png)

## The one design rule

> **The LLM handles language. Plain, tested code decides who is allowed to work.**

| Task | Done by |
|---|---|
| Understand a messy call-off ("2day 9 am rao, joy sick", Hinglish, typos) | LLM (tool use) |
| Draft a short, privacy-safe SMS | LLM, then **checked by code** |
| Read a reply (yes / no / counter / question) | LLM (JSON), exact "yes"/"no" short-circuited |
| Skills, availability, overtime, gender preference, double-booking | **Code only** (`app/domain/`) |
| Whether a parse is trusted enough to act on | **Code only** (threshold + cross-checks) |
| Who gets the shift when two say yes at once | **Postgres** (row lock + exclusion constraint) |

The model never sees the list of who is *eligible* — it only writes text for candidates that
the matching engine already chose. If the model is down, the system **fails safe**: the
incident is escalated to a human with reason `LLM_UNAVAILABLE`, and drafts fall back to a
fixed template that always passes the privacy rules.

## Architecture

```
                 ┌──────────────────────────┐
  Coordinator ──▶│  Next.js dashboard       │  (Vercel)
                 │  incidents, approvals,   │
                 │  agent timeline, evals   │
                 └────────────┬─────────────┘
                              │ REST (JSON)
                 ┌────────────▼─────────────┐        ┌───────────────┐
  Twilio SMS ───▶│  FastAPI API server      │───────▶│ LLM (any      │
  (webhook)      │  - routes                │        │ OpenAI-compat)│
       ▲         │  - orchestrator          │        │ Groq / Ollama │
       │         │  - matching engine       │        └───────────────┘
       │         └──────┬────────────┬──────┘
       │                │            │ enqueue jobs
       │         ┌──────▼─────┐  ┌───▼──────────┐
       │         │ Postgres   │  │ Redis        │
       │         │ (source of │  │ (arq queue + │
       │         │  truth)    │  │  timers)     │
       │         └──────▲─────┘  └───┬──────────┘
       │                │            │
       │         ┌──────┴────────────▼──────┐
       └─────────│  Worker (arq)            │
        send SMS │  - send approved offers  │
                 │  - offer timeouts        │
                 │  - clock-in monitor (1m) │
                 └──────────────────────────┘
```

Flow for one incident (each arrow is a function in `app/agent/orchestrator.py`; every state change
goes through `app/domain/transitions.py`; every step is written to `agent_events`):

```
call-off text ─▶ parser (LLM + tools) ─▶ code review of the parse ─┬─▶ NEEDS_CONFIRMATION (human picks visit)
                                                                   └─▶ visit OPEN ─▶ rank (code) ─▶ draft (LLM + checks)
   ─▶ AWAITING_APPROVAL ─▶ coordinator approves ─▶ worker sends batch ─▶ replies classified (LLM)
   ─▶ ACCEPT: accept transaction ─▶ FILLED        DECLINE/expired: next batch ─▶ … ─▶ ESCALATED
      COUNTER / QUESTION / UNCLEAR: shown to the coordinator, never auto-accepted
```

## How double-booking is prevented

1. **One transaction with row locks.** `accept_offer()` locks the visit (`SELECT … FOR UPDATE`),
   then the incident's offers (always in that order, so two accepts can't deadlock), checks the
   visit is still `OPEN`, re-runs the hard filters for that caregiver, assigns, and supersedes
   every other open offer. Tested with real concurrent transactions: five caregivers accept at once,
   five rounds in a row — exactly one wins every time.
2. **A database constraint as the backstop.** An exclusion constraint makes overlapping live visits
   for one caregiver impossible, even if application code is wrong:
   `EXCLUDE USING gist (caregiver_id WITH =, tstzrange(start_at, end_at) WITH &&) WHERE (caregiver_id IS NOT NULL AND status <> 'CANCELLED')`.
   This is what catches the case the row lock can't: *the same caregiver* saying yes to two
   *different* overlapping shifts at the same moment (different visits = different locks).
3. **Idempotent inbound SMS.** `messages.provider_message_id` is `UNIQUE`; a Twilio retry inserts
   nothing (`ON CONFLICT DO NOTHING`) and is not processed again. Processing is also guarded by
   `processed_at` under a row lock, so a job that runs twice is a no-op.

All worker jobs re-read state from Postgres before acting. Offers are marked `SENT` *before* the
SMS call, so a crash can lose a text (it will visibly expire) but can never send it twice.

## Design decisions

- **Three small LLM calls, not one autonomous agent loop.** Each is testable on its own, has its
  own eval, and can fail independently. The orchestrator is ordinary code.
- **Code reviews the model's parse.** The parser must call `find_visits` before answering; the
  chosen `visit_id` must be one that tool actually returned; an SMS sender must be the visit's
  caregiver; and `confidence < 0.8` or any listed ambiguity sends it to a human. Never guess.
- **Pydantic-validated tool calls with exactly one corrective retry.** Open models are less
  reliable at tool calling; invalid arguments get a short error back, a second failure goes to a
  human.
- **Privacy rules enforced in code, not just in the prompt.** Drafts are checked for length,
  YES/NO, diagnosis words, last names and street addresses. Client skills are mapped to SMS-safe
  phrases (`dementia` → "memory support experience") before the model ever sees them.
- **Provider-agnostic, free LLMs.** One `openai` SDK client; switching Groq ↔ Ollama is a `.env`
  change. A different model per task (limits on Groq's free tier are per model), a client-side
  per-model rate limiter, `retry-after`-aware jittered backoff, and an on-disk cache for evals.
- **arq over Celery.** Async-native like the rest of the stack, deferred jobs (`_defer_by`) and
  cron built in, far less configuration. Redis holds nothing that isn't also in Postgres.
- **No RAG / vector DB.** The data is small and structured; the right tool to find "Mrs Rao's
  9am" is a SQL query with fuzzy name matching, exposed to the model as a tool.
- **Batches of 3 (configurable).** Faster than one-at-a-time, and fewer caregivers get
  "sorry, already filled" than texting everyone at once.

## Eval results

The harness (`python -m evals.run`) runs 55 hand-written call-offs (typos, Hinglish, "tmrw"/"kal"/"parso",
look-alike names like *Asha Rao* / *Asha Rao-Menon* / *Harold Rau*, same-day double visits,
non-call-offs), 44 replies, and 12 drafts against a fixed synthetic week.

| Metric | Ollama (model: …) | Groq (models: …) |
|---|---|---|
| Parser accuracy, clear cases | _run pending_ | _run pending_ |
| Correct escalation, ambiguous / not-a-call-off | _run pending_ | _run pending_ |
| **False-confidence rate** (wrong visit, confident) | _run pending_ | _run pending_ |
| Reply-intent accuracy | _run pending_ | _run pending_ |
| **False-ACCEPT rate** | _run pending_ | _run pending_ |
| Drafts passing all rules on first try | _run pending_ | _run pending_ |
| Tokens per incident (est.) | _run pending_ | _run pending_ |

_These cells are filled from `evals/reports/*.md` after a real run. They were deliberately not
filled in with guesses: the reports record exactly which provider and model produced each number._

**Safety metrics come first.** A wrong visit with high confidence (false confidence) or reading
"maybe" as yes (false accept) is the expensive failure; escalating a case a human could have
skipped is cheap. The system is tuned for that trade-off.

## Run it locally

Prerequisites: Docker, and either [Ollama](https://ollama.com) (free, local) or a free
[Groq](https://console.groq.com) API key.

```bash
cp .env.example .env
```

```bash
ollama pull qwen2.5:7b-instruct
```

```bash
docker compose up -d
```

```bash
docker compose run --rm api python -m scripts.seed
```

```bash
cd web && cp .env.example .env.local && npm install && npm run dev
```

Open http://localhost:3000. The API docs are at http://localhost:8000/docs.

Try it: forward *"cant make mrs rao 9am, fever"*, approve the batch, then open **SMS simulator**
and reply "yes" as one of the caregivers. Try *"Joy cant do Mrs Rao today, sick"* to see an
ambiguity go to the coordinator.

Without Docker: Python 3.12, Postgres 16 and Redis 7 running locally, then
`pip install -e ".[dev]"`, `alembic upgrade head`, `python -m scripts.seed`,
`uvicorn app.main:app --reload` and `arq app.worker.settings.WorkerSettings`.

### Tests, lint, evals

```bash
docker compose run --rm api pytest -q
```

```bash
ruff check . && mypy app
```

```bash
docker compose run --rm api python -m evals.run
```

Unit tests never call a real model (`FakeLLM`). They do use a real Postgres, so the row locks and
the exclusion constraint are actually exercised. `python -m evals.run --dry-run` checks the eval
plumbing without any model.

### Using Groq instead of Ollama

In `.env`: `LLM_PROVIDER=groq`, `LLM_BASE_URL=https://api.groq.com/openai/v1`, your key in
`LLM_API_KEY`, and a model per task (`LLM_MODEL_PARSER=openai/gpt-oss-120b`,
`LLM_MODEL_CLASSIFIER=openai/gpt-oss-20b`, `LLM_MODEL_DRAFTER=qwen/qwen3.8-27b`). Check the current
free-tier limits in the Groq console; `LLM_MAX_RPM_PER_MODEL` keeps you under them.

## Deploy

- **API + worker:** `render.yaml` (Render Blueprint) or `railway.json` (Railway) — both build the
  same `Dockerfile`; the worker's start command is `arq app.worker.settings.WorkerSettings`.
  Migrations run on API start.
- **Postgres:** Neon. Use `postgresql+asyncpg://…?ssl=require` (asyncpg doesn't accept `sslmode`).
- **Redis:** Upstash (`rediss://…`).
- **Dashboard:** Vercel, root directory `web/`, env `NEXT_PUBLIC_API_URL`. Set the API's
  `CORS_ORIGINS` to the Vercel URL.
- **SMS:** `SMS_MODE=MOCK` by default (no phone numbers, no cost). For real SMS set `SMS_MODE=TWILIO`,
  the three `TWILIO_*` variables, `PUBLIC_BASE_URL`, and point the number's webhook at
  `POST /webhooks/twilio/inbound` (the signature is verified).

Free tiers change; check current limits before you sign up.

## Known limitations

- **No authentication** on the dashboard or API. Required before real use.
- **Real numbers pending.** The eval harness is complete and tested, but the reported metrics need a
  run against a real model (see above).
- **Counter-offers** are resolved by the coordinator; accepting one can move the visit's times, but
  ShiftFill doesn't negotiate.
- **A late arrival after a no-show** isn't reconciled: if the original caregiver turns up after
  the slot was reopened, the coordinator sorts it out.
- **One agency, one timezone** (`AGENCY_TIMEZONE`). Overtime is a per-caregiver weekly cap; real
  US overtime rules vary by state (daily overtime in California, for example).
- **The DB transaction is held during LLM calls** while drafting. Fine at this scale; at higher
  volume, draft outside the transaction.
- **Synthetic data only.** No real patient information anywhere in this repo.

## Repo layout

```
app/
  domain/      matching.py (pure), matching_repo.py, transitions.py, accept.py
  agent/       llm_client.py, parser.py (+ parser_tools.py), drafter.py, classifier.py,
               draft_rules.py, orchestrator.py, fake.py, prompts/
  api/         incidents, sms (Twilio webhook + mock), visits, evals
  sms/         mock.py, twilio.py
  worker/      jobs.py, settings.py (arq), queue.py
migrations/    Alembic (exclusion constraint lives here)
scripts/seed.py
evals/         data/, run.py, reports/
tests/         149 tests: matching, transitions, concurrency, LLM layer, workflow, API
web/           Next.js dashboard
```
