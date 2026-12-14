# ShiftFill — End-to-End Build Spec

An AI agent that fills a home-care shift when a caregiver calls off or doesn't show up.

How to use this file:
1. Create an empty GitHub repo called `shiftfill` and put this file in it as `docs/SPEC.md`.
2. Open the repo in Claude Code (or Cursor).
3. Paste the **Master Prompt** (section 12) first. Then run the **milestone prompts** (section 11) one at a time.
4. Review every diff before you accept it, and run the tests after each milestone. Keep notes in `BUILD_LOG.md` (section 15). Those notes are your interview prep.

---

## 1. What it does (one paragraph)

A coordinator forwards a call-off message ("cant make mrs rao 9am, fever"). The agent figures out which visit it is and what the client needs. Plain code ranks the qualified, available caregivers who won't go into overtime. The agent drafts SMS offers, and **the coordinator approves them before anything is sent**. Offers go out in small batches. The agent reads replies (yes / no / "can do 10 instead?"), and the first valid "yes" gets the shift. Anything unclear is escalated to the coordinator. A background monitor also spots visits where nobody clocked in and starts the same flow automatically.

**The core design rule:** the LLM handles language (understanding messages, drafting texts, reading replies). Hard rules (qualifications, availability, overtime, no double-booking) are plain, tested code. The LLM never decides who is *allowed* to work a shift.

---

## 2. Architecture

```
                 ┌──────────────────────────┐
  Coordinator ──▶│  Next.js dashboard       │  (Vercel)
                 │  call-offs, approvals,   │
                 │  agent timeline, evals   │
                 └────────────┬─────────────┘
                              │ REST (JSON)
                 ┌────────────▼─────────────┐        ┌──────────────┐
  Twilio SMS ───▶│  FastAPI API server      │───────▶│ LLM (free)   │
  (webhook)      │  - routes                │        │ Groq/Ollama  │
       ▲         │  - agent orchestration   │        └──────────────┘
       │         │  - matching engine       │
       │         └──────┬────────────┬──────┘
       │                │            │ enqueue jobs
       │         ┌──────▼─────┐  ┌───▼──────────┐
       │         │ Postgres   │  │ Redis        │
       │         │ (source of │  │ (job queue + │
       │         │  truth)    │  │  timers)     │
       │         └──────▲─────┘  └───┬──────────┘
       │                │            │
       │         ┌──────┴────────────▼──────┐
       └─────────│  Worker (arq)            │
        send SMS │  - offer timeouts        │
                 │  - send approved offers  │
                 │  - clock-in monitor (1m) │
                 └──────────────────────────┘
```

Services you run:
1. **API server** (FastAPI): HTTP routes, the agent loop, and the matching engine.
2. **Worker** (arq): background jobs, including delayed offer timeouts and a cron that checks clock-ins every minute.
3. **Postgres**: all data. This is the source of truth.
4. **Redis**: the job queue and delayed jobs. Nothing important is stored *only* in Redis.
5. **Frontend** (Next.js): the coordinator dashboard.

---

## 3. Tech stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 (backend), TypeScript (frontend) | Python is your strongest language; TS for a typed UI |
| API | FastAPI + Pydantic v2 | Async, typed request/response models, auto OpenAPI docs |
| ORM / migrations | SQLAlchemy 2.0 + Alembic | Standard; real transactions and row locks |
| Database | Postgres 16 | Row locks (`SELECT … FOR UPDATE`) and constraints prevent double-booking |
| Queue / timers | Redis + **arq** | Lightweight async job queue with delayed jobs (`_defer_by`) and cron. Simpler than Celery |
| LLM | **Free, provider-agnostic:** the `openai` Python SDK pointed at an OpenAI-compatible endpoint. **Groq free tier** for the live demo; **Ollama** (runs on your laptop, free, no limits) for development and eval runs | Costs ₹0. Changing providers is a one-line `.env` change, which is also good design to talk about in interviews. See section 7d |
| SMS | Twilio (Programmable Messaging) + **mock mode** | Mock mode is the default, so the demo works with no phone numbers or cost |
| Frontend | Next.js (App Router) + Tailwind + shadcn/ui | Uses your React skills; deploys to Vercel, which you already know |
| Testing | pytest, pytest-asyncio, httpx | Unit tests for matching/overtime; API tests |
| Evals | Custom `evals/` runner (Python) writing JSON + Markdown reports | You own the metrics; no black box |
| Local dev | Docker Compose (api, worker, postgres, redis) | One command brings up everything |
| CI | GitHub Actions | Lint (ruff), type-check (mypy), tests on every push |
| Hosting | API + worker: Railway or Render (Docker). Postgres: Neon or Supabase. Redis: Upstash. Frontend: Vercel | All have free tiers; check current limits before you sign up. Whole project can run at ₹0 |
| Observability | `agent_events` table + structured JSON logs | Every agent step is visible in the UI timeline. Optional later: Langfuse |

**Keep it simple:** no Kubernetes, no microservices, no vector database. You don't need RAG for this. Say so if asked, and explain why.

---

## 4. Data model (Postgres)

```
caregivers
  id, name, phone, language[] , skills[] (e.g. 'hoyer_lift','dementia','bathing'),
  gender, lat, lng, max_weekly_hours (default 40), active

clients
  id, name, address, lat, lng, language_pref, gender_pref (nullable),
  required_skills[], notes

visits
  id, client_id, caregiver_id (nullable), start_at, end_at (timestamptz),
  status: SCHEDULED | OPEN | FILLED | IN_PROGRESS | DONE | CANCELLED,
  clock_in_at (nullable), version (int, for optimistic locking)

client_caregiver_history          -- "has worked with this client before"
  client_id, caregiver_id, visit_count

incidents                         -- a call-off or a detected no-show
  id, type: CALL_OFF | NO_SHOW, raw_message, source: COORDINATOR | SMS | MONITOR,
  visit_id (nullable until resolved), parsed_json, confidence,
  status: RECEIVED | NEEDS_CONFIRMATION | SEARCHING | AWAITING_APPROVAL |
          OFFERING | FILLED | ESCALATED | EXHAUSTED,
  created_at

offers
  id, incident_id, visit_id, caregiver_id, rank, score, score_breakdown_json,
  draft_text, status: DRAFT | APPROVED | SENT | ACCEPTED | DECLINED |
          COUNTERED | EXPIRED | SUPERSEDED,
  sent_at, expires_at, responded_at
  UNIQUE (incident_id, caregiver_id)

messages                          -- every inbound/outbound SMS
  id, direction: IN | OUT, phone, body, provider_message_id UNIQUE,  -- idempotency
  offer_id (nullable), created_at

agent_events                      -- the audit trail shown in the UI
  id, incident_id, step, input_json, output_json, model, tokens_in, tokens_out,
  latency_ms, est_cost_usd, created_at
```

**Guarantees against double-booking** (be able to explain all three in the interview):
1. Accepting an offer runs in **one transaction**: `SELECT visit FOR UPDATE`, check `status = OPEN`, set `caregiver_id` and `status = FILLED`, mark the other offers `SUPERSEDED`.
2. Before assigning, check that the caregiver has no **overlapping visit** inside the same transaction. A Postgres exclusion constraint on `tstzrange(start_at, end_at)` per caregiver is the strongest version.
3. Inbound webhooks are **idempotent**: `provider_message_id` is UNIQUE, so if Twilio retries a webhook it can't be processed twice.

---

## 5. State machines

**Incident**
```
RECEIVED ─parse─▶ (confidence < threshold) ─▶ NEEDS_CONFIRMATION ─coordinator confirms─┐
    │                                                                                   │
    └─(confident)──────────────────────────────────────────────────────────▶ SEARCHING ◀┘
SEARCHING ─candidates found─▶ AWAITING_APPROVAL ─coordinator approves batch─▶ OFFERING
SEARCHING ─no candidates──▶ ESCALATED
OFFERING  ─an offer ACCEPTED─▶ FILLED
OFFERING  ─batch all declined/expired─▶ SEARCHING (next batch) or EXHAUSTED ─▶ ESCALATED
```

**Offer**
```
DRAFT ─approve─▶ APPROVED ─send─▶ SENT ─reply─▶ ACCEPTED | DECLINED | COUNTERED
SENT ─timeout job fires─▶ EXPIRED
any open offer ─another offer accepted─▶ SUPERSEDED
COUNTERED ─▶ shown to coordinator (never auto-accepted)
```

Put state transitions in **one module** (`app/domain/transitions.py`) with a function per transition, and test it. An illegal transition raises an error.

---

## 6. Matching engine (plain code, no LLM)

`rank_candidates(visit) -> list[Candidate]`

**Hard filters** (a candidate failing any of these is excluded):
- `active = true`
- has every skill in `client.required_skills`
- no overlapping visit during `[start_at, end_at]`
- `hours_this_week + visit_hours <= max_weekly_hours` (overtime rule; make it configurable, since US overtime rules differ by state)
- matches `gender_pref` if the client has one

**Soft score** (higher is better; store the breakdown so the UI can show *why*):
- distance (haversine from lat/lng; no maps API needed): closer is better
- has worked with this client before (`client_caregiver_history`): strong bonus
- speaks the client's preferred language: bonus
- hours remaining this week: small bonus, to spread work fairly

Return the top N (default 10). Offers go out in **batches of 3** (configurable). MapleCare's product texts many caregivers at once. Batching is the compromise: it's faster than one at a time, and fewer caregivers get "sorry, already filled."

---

## 7. Agent design (where the LLM is used)

Three LLM calls, each small and testable. They are **not** one big autonomous loop.

### 7a. Call-off parser (tool use)

Input: the raw message, the current date/time and the agency timezone.
Tools the model can call:
- `find_visits(caregiver_name?, client_name?, date?, time_hint?)` → returns matching scheduled visits
- `get_caregiver_by_phone(phone)` → used when the message came in by SMS

Output (forced structured output via a final tool `submit_parse`):
```json
{ "visit_id": 123, "caregiver_id": 45, "reason": "illness",
  "confidence": 0.0-1.0, "ambiguities": ["two visits for Mrs Rao today"] }
```
Rule: if `confidence < 0.8` or `ambiguities` is non-empty → `NEEDS_CONFIRMATION`. Never guess.

**Parser system prompt (starting point):**
```
You process caregiver call-off messages for a US home-care agency.
Your job: identify exactly which scheduled visit is affected, using the tools.
- Messages may be informal, misspelled, or mix English and Hindi (Hinglish).
- Resolve relative dates ("today", "tmrw", "2day") using the provided current time and timezone.
- Always call find_visits before deciding. Never invent a visit_id.
- If more than one visit could match, or none matches, list the ambiguity and set confidence below 0.8.
- Finish by calling submit_parse exactly once.
```

### 7b. Offer drafter

Input: caregiver first name, client first name + initial only, date/time, area (not full address), key needs.
Output: an SMS of at most 320 characters asking for a YES or NO reply.
**Privacy rule:** no diagnosis, no full address, no last names in SMS. Write this into the prompt and test it in the eval.

### 7c. Reply classifier

Input: the offer details + the caregiver's reply.
Output: `{ "intent": "ACCEPT" | "DECLINE" | "COUNTER" | "QUESTION" | "UNCLEAR", "counter_time": "...", "summary": "..." }`
Only `ACCEPT` triggers the accept transaction. `COUNTER`, `QUESTION` and `UNCLEAR` go to the coordinator.

### Cost/latency tracking

Wrap every LLM call in one function that logs provider, model, tokens, latency and (estimated) cost to `agent_events`. On free tiers the real cost is ₹0, so track **tokens per incident** as the main efficiency metric. That number tells you what it *would* cost on a paid model.

### 7d. Running on free LLMs (Groq + Ollama)

**One client, any provider.** Groq and Ollama both expose OpenAI-compatible APIs, so use the `openai` Python SDK and only change `base_url`, `api_key` and `model`:

| Provider | `LLM_BASE_URL` | Use it for |
|---|---|---|
| Groq (free tier) | `https://api.groq.com/openai/v1` | Live demo, final eval run |
| Ollama (local) | `http://localhost:11434/v1` (any non-empty api_key) | Daily development, repeated eval runs, tests that need a real model |

**Groq free limits are tight.** Groq's rate-limits page currently shows about **10 requests/minute and 100 requests/day per model** for the text models (e.g. `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`). Limits change often, so check `console.groq.com/settings/limits` for your account's real numbers. How to live with them:

1. **Use a different model for each task.** Limits are per model, so: parser → `openai/gpt-oss-120b`, classifier → `openai/gpt-oss-20b`, drafter → `qwen/qwen3.8-27b`. That gives roughly 3× the daily budget.
2. **Cache LLM responses on disk for evals** (`evals/.cache/`, keyed by a hash of model + messages + tools). Re-running the eval after changing *code only* then costs zero requests. Only changed prompts hit the API again.
3. **Run evals on Ollama by default**, with a small tool-calling model (e.g. a 7–8B Qwen or Llama instruct model; check which ones Ollama lists as supporting tools). Do one final eval run on Groq for the README numbers, and **report which model produced which numbers.**
4. **Handle 429s properly:** read the `retry-after` header, back off with jitter, and after 3 failures mark the incident `ESCALATED` with reason `LLM_UNAVAILABLE`. "The system fails safe when the model is down" is a great interview point.
5. **Throttle in the client:** a simple token-bucket limiter (e.g. max 8 requests/minute per model) so you don't hit 429s in the first place.
6. **Never call a real LLM in unit tests.** Use `FakeLLM`.

**Open models are less reliable at tool calling than top paid models.** Plan for it: validate every tool call's arguments with Pydantic, send a short error message back to the model on invalid output, allow one retry, then escalate. Your eval will show how often this happens. Report it honestly. It's a real engineering finding.

---

## 8. API endpoints (FastAPI)

```
POST /incidents                     create from coordinator text  -> runs parser
POST /incidents/{id}/confirm        coordinator picks the visit when ambiguous
GET  /incidents                     list (filter by status)
GET  /incidents/{id}                detail + offers + agent_events timeline
POST /incidents/{id}/approve-batch  approve the drafted offers (optionally edit text)
POST /offers/{id}/resolve-counter   coordinator accepts/rejects a counter-offer
POST /webhooks/twilio/inbound       inbound SMS (validate Twilio signature!)
POST /dev/mock-reply                (mock mode only) simulate a caregiver reply
GET  /visits?date=                  schedule view
GET  /evals/latest                  latest eval report
GET  /health
```

---

## 9. Background jobs (arq worker)

- `send_offers(incident_id, offer_ids)`: sends approved offers, sets `expires_at`, and schedules `expire_offer` with `_defer_by=OFFER_TIMEOUT` (default 10 min)
- `expire_offer(offer_id)`: if still `SENT`, mark `EXPIRED`; if the whole batch is done, move to the next batch or escalate
- `clock_in_monitor()`: **cron, every minute**. Finds visits where `now > start_at + 15 min` and `clock_in_at is null` → creates a `NO_SHOW` incident
- Every job must be **idempotent**: re-check the state in the database before acting, because jobs can run twice

---

## 10. Evals (the part that sets you apart)

Folder: `evals/`

- `evals/data/calloffs.jsonl`: 40–60 hand-written call-off messages, each with the expected `visit_id` (or `"AMBIGUOUS"`). Include typos, Hinglish, "tmrw", wrong client names, two visits on the same day, and a message that isn't a call-off at all.
- `evals/data/replies.jsonl`: 40+ replies with the expected intent ("ok", "sure np", "can't sorry", "what time?", "can do 10?", "👍").
- `evals/data/drafts_check.py`: automatic checks on drafted SMS (length ≤ 320, no diagnosis words, no last names, asks for YES/NO).
- Seed data: `scripts/seed.py` makes ~40 caregivers, ~25 clients and ~1 week of visits, using a fixed random seed so evals are repeatable. **Synthetic data only. No real patient information.**
- `python -m evals.run` prints and saves:
  - parser accuracy (exact visit match), plus the correct-escalation rate on ambiguous cases
  - **false-confidence rate**: picked the wrong visit while confident. This is the most important safety metric
  - reply-intent accuracy, plus a confusion matrix
  - draft-rule pass rate
  - average latency and tokens per incident, plus which provider/model produced the numbers
- Commit every report to `evals/reports/YYYY-MM-DD.md`. The before/after numbers for your resume come from here.

---

## 11. Milestones and prompts for Claude Code

Do these **in order**. At the end of each one: run the tests, read the diff, commit, and write 3–5 lines in `BUILD_LOG.md`.

**M0 — Skeleton (half a day)**
```
Read docs/SPEC.md. Set up the repo skeleton exactly as in section 13 (repo layout):
FastAPI app with /health, SQLAlchemy 2 + Alembic, arq worker with a no-op job,
docker-compose with api, worker, postgres:16, redis:7. Add ruff, mypy, pytest,
and a GitHub Actions workflow that runs them. Add a .env.example. Do not add features yet.
Show me the plan before writing code.
```

**M1 — Data model + seed (1 day)**
```
Implement the tables in docs/SPEC.md section 4 with Alembic migrations, including
the UNIQUE constraints and an exclusion constraint preventing overlapping visits per caregiver.
Write scripts/seed.py (fixed random seed) creating ~40 caregivers, ~25 clients, 1 week of visits.
Write tests proving that overlapping visits for one caregiver are rejected by the database.
```

**M2 — Matching engine (1 day)**
```
Implement rank_candidates() from docs/SPEC.md section 6 as pure functions in
app/domain/matching.py, with the score breakdown. No LLM. Write thorough pytest tests:
missing skill, overlap, overtime boundary (exactly at limit), gender preference,
history bonus, distance ordering. Aim for full coverage of this module.
```

**M3 — State machine + accept transaction (1 day)**
```
Implement the incident and offer state machines in app/domain/transitions.py
(docs/SPEC.md section 5). Implement accept_offer() as a single transaction using
SELECT ... FOR UPDATE that fills the visit and supersedes other offers.
Write a test that simulates two caregivers accepting at the same moment
(concurrent tasks) and proves only one wins.
```

**M4 — LLM layer (1–2 days)**
```
Implement the three LLM components in docs/SPEC.md section 7 in app/agent/:
parser (tool use with find_visits, get_caregiver_by_phone, submit_parse),
drafter, and reply classifier. All LLM calls go through one client wrapper
(app/agent/llm_client.py) using the openai SDK with configurable base_url, so it works with
Groq and Ollama (docs/SPEC.md section 7d). The wrapper must: log provider, model, tokens and
latency_ms to agent_events; throttle per model (LLM_MAX_RPM_PER_MODEL); retry 429s using
retry-after with jittered backoff, then escalate; validate tool-call arguments with Pydantic and
allow one corrective retry; and support an on-disk response cache for evals.
Add a FakeLLM for unit tests so tests never call a real model.
```

**M5 — API + SMS (1 day)**
```
Implement the endpoints in docs/SPEC.md section 8. SMS has two modes via env var:
MOCK (default, stores messages in DB; /dev/mock-reply simulates replies) and TWILIO.
Validate Twilio webhook signatures. Make inbound handling idempotent using provider_message_id.
```

**M6 — Worker jobs (1 day)**
```
Implement the arq jobs in docs/SPEC.md section 9: send_offers, expire_offer with
deferred execution, and clock_in_monitor as a cron every minute. Every job must re-check
DB state and be safe to run twice. Write tests for: offer expiring, batch exhausted ->
next batch, all exhausted -> ESCALATED, no-show detection.
```

**M7 — Dashboard (1–2 days)**
```
Build a Next.js (App Router, TypeScript, Tailwind, shadcn/ui) dashboard in /web:
1) Incidents list with status badges. 2) Incident detail: parsed result, ranked candidates
with score breakdown, drafted offers with edit + "Approve batch", and an agent timeline
from agent_events (step, latency, cost). 3) Mock SMS panel to simulate caregiver replies.
4) Evals page showing the latest report. Keep it clean and simple.
```

**M8 — Evals (1 day)**
```
Build the eval harness in docs/SPEC.md section 10: datasets, runner, metrics including
false-confidence rate and a reply-intent confusion matrix, and a Markdown report written
to evals/reports/. Run it and show me the failures grouped by type.
```
Then improve the prompts and tools based on the failures. Run the evals again and **record the before and after numbers**.

**M9 — Deploy + README (1 day)**
```
Prepare deployment: Dockerfile for api and worker, config for Railway/Render,
Neon Postgres, Upstash Redis, Vercel for /web. Write README.md with: problem,
demo GIF placeholder, architecture diagram, design decisions (why LLM only for language,
how double-booking is prevented), eval results table, known limitations, and how to run locally.
```

---

## 12. Master Prompt (paste this first in Claude Code)

```
You are helping me build ShiftFill, described in docs/SPEC.md. Read the whole spec first.

Working rules:
- We build milestone by milestone (section 11). Never jump ahead.
- Before writing code for a milestone, give me a short plan and wait for my OK.
- The LLM must never decide eligibility (skills, availability, overtime, double-booking).
  Those are plain, tested Python functions.
- Every state change goes through app/domain/transitions.py.
- No real patient data anywhere. Seed data is synthetic.
- Write tests alongside code. Run them and show me the results before saying a milestone is done.
- Prefer simple, readable code over clever abstractions. No new dependencies without telling me why.
- When something is ambiguous in the spec, ask me instead of guessing.
- At the end of each milestone, summarise what changed and suggest 3 lines for BUILD_LOG.md.
```

---

## 13. Repo layout + CLAUDE.md

```
shiftfill/
  CLAUDE.md
  BUILD_LOG.md
  README.md
  docker-compose.yml
  .env.example
  .github/workflows/ci.yml
  docs/SPEC.md
  app/
    main.py            # FastAPI app
    config.py          # env settings (pydantic-settings)
    db.py              # engine, session
    models.py          # SQLAlchemy models
    api/               # routers: incidents, offers, webhooks, visits, evals
    domain/
      matching.py
      transitions.py
      accept.py        # accept transaction
    agent/
      llm_client.py    # wrapper: logging, cost, retries
      parser.py
      drafter.py
      classifier.py
      prompts/         # prompt text files
    sms/
      base.py, mock.py, twilio.py
    worker/
      jobs.py, settings.py
  migrations/          # alembic
  scripts/seed.py
  evals/
    data/, run.py, reports/
  tests/
  web/                 # Next.js dashboard
```

**CLAUDE.md** (keep it short; Claude Code reads it every session):
```
# ShiftFill
Spec: docs/SPEC.md. Build log: BUILD_LOG.md.

Commands
- Run everything: docker compose up
- Tests: docker compose run --rm api pytest -q
- Lint/types: ruff check . && mypy app
- Seed: docker compose run --rm api python scripts/seed.py
- Evals: docker compose run --rm api python -m evals.run

Rules
- LLM only for language tasks; eligibility logic is plain code in app/domain/.
- All state changes via app/domain/transitions.py.
- Tests use FakeLLM; never call the real LLM in unit tests.
- Synthetic data only. No PHI.
```

---

## 14. Environment variables

```
DATABASE_URL=postgresql+asyncpg://...
REDIS_URL=redis://...
LLM_PROVIDER=ollama             # ollama | groq
LLM_BASE_URL=http://localhost:11434/v1   # Groq: https://api.groq.com/openai/v1
LLM_API_KEY=ollama              # Groq: your free key from console.groq.com
LLM_MODEL_PARSER=...            # Groq: openai/gpt-oss-120b | Ollama: a local tool-calling model
LLM_MODEL_CLASSIFIER=...        # Groq: openai/gpt-oss-20b
LLM_MODEL_DRAFTER=...           # Groq: qwen/qwen3.8-27b
LLM_MAX_RPM_PER_MODEL=8         # client-side throttle, stays under the free limit
LLM_CACHE_EVALS=true
SMS_MODE=MOCK                   # MOCK | TWILIO
TWILIO_ACCOUNT_SID=...
TWILIO_AUTH_TOKEN=...
TWILIO_FROM_NUMBER=...
AGENCY_TIMEZONE=America/New_York
OFFER_TIMEOUT_MINUTES=10
OFFER_BATCH_SIZE=3
NO_SHOW_GRACE_MINUTES=15
PARSER_CONFIDENCE_THRESHOLD=0.8
```
Never commit `.env`. Commit only `.env.example`.

---

## 15. BUILD_LOG.md (your interview prep)

After each milestone, write down:
- what you built
- a decision you made and why (e.g. "arq over Celery because…")
- what broke and how you fixed it
- one thing Claude Code got wrong and how you caught it

Before applying, pick your **3 best stories** from this log. Those are your answers to "hardest bug," "a design decision," and "how do you check AI-written code."

---

## 16. Rough timeline

| Days | Milestones |
|---|---|
| 1 | M0 + M1 |
| 2 | M2 |
| 3 | M3 |
| 4–5 | M4 |
| 6 | M5 + M6 |
| 7–8 | M7 |
| 9 | M8 + prompt fixes + re-run |
| 10 | M9, demo GIF, resume update |

**If you only have 5 days:** skip Twilio (mock mode only), skip the clock-in monitor, and make the dashboard 2 pages. **Don't skip M3 (the accept transaction) or M8 (evals).** Those two are what make this more than a toy.
