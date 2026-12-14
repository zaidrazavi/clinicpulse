# ClinicPulse: the AI front desk for clinics

**A patient website plus a live team lead desk, kept in sync — with an eval-gated AI pipeline behind it.** Patients send an enquiry on the clinic's website. ClinicPulse works out treatment, urgency, booking intent and spam, catches medical emergencies with a deterministic safety net, and a follow-up agent drafts a reply grounded in the clinic's own prices, policies and calendar. Every lead appears **live** on the team's desk, with the full AI trace behind it.

> Website: **https://clinicpulse-tdv1.onrender.com** · Team desk: **https://clinicpulse-tdv1.onrender.com/app** · API docs: **https://clinicpulse-tdv1.onrender.com/docs**

## Results (measured, reproducible, gated in CI)

Every number below comes from a script in [`evals/`](evals) that anyone can rerun. CI fails if the safety-critical ones regress.

**Triage safety net** (the rules engine that runs under every LLM call and is the free fallback). [`golden.jsonl`](evals/golden.jsonl): 165 labelled enquiries (17 emergencies, 17 spam, 19 Arabic, 11 prompt-injection attempts, typos, Hinglish, French, Russian). [`holdout.jsonl`](evals/holdout.jsonl): 48 enquiries written and committed *before* tuning, and never used to tune.

| Metric | Golden: before | Golden: now | Held-out: before | Held-out: now |
|---|---|---|---|---|
| **Emergency recall** (gate: 100%) | 35.3% | **100%** (17/17) | 0% | **100%** (8/8) |
| Emergency precision | 100% | 100% | – | 100% |
| Under-triage (urgency too low) | 26.4% | 3.4% | 40.5% | 9.5% |
| Spam recall / precision | 29.4% / 100% | 100% / 100% | 0% / – | 83.3% / 100% |
| Treatment accuracy | 65.5% | 96.0% | 52.4% | 76.2% |
| Urgency accuracy | 67.6% | 90.5% | 57.1% | 81.0% |
| Language accuracy | 83.0% | 100% | 79.2% | 100% |
| Prompt injection resisted | 54.5% | 90.9% | 50.0% | 100% |

The first eval run showed the original keyword safety net caught only **6 of 17 emergencies**, and **0 of 8** on unseen wording. It's now a set of named clinical red-flag categories (airway, vascular occlusion after filler, uncontrolled bleeding, spreading infection, self-harm, overdose, collapse) that also work in Arabic. The gap between golden and held-out treatment accuracy (96% vs 76%) is keyword overfitting, and it's exactly the job the LLM is paid to do.

**Follow-up agent**

| Eval | Result |
|---|---|
| KB retrieval, BM25 ([33 queries](evals/retrieval.jsonl), 25 chunks) | recall@1 **97.0%**, recall@3 **100%**, MRR **0.985** |
| Guardrails ([24 labelled drafts](evals/guardrails.jsonl), safe and unsafe) | **24/24** drafts classified correctly: every unsafe draft blocked, no safe draft blocked (recall 100%, precision 100%) |
| Agent over all 148 golden patient leads (template engine) | guardrail pass **100%** · price questions answered with a KB price **89.7%** · booking requests offered real slots **100%** · emergencies get the emergency script **100%** |

**LLM bake-off: what has and hasn't been run (honestly)**

| Engine | Status |
|---|---|
| `gemini:gemini-3.5-flash` | 5-lead smoke test: 5/5 correct, ~**$0.69 per 1,000 leads**, ~2.2 s p50. A full run wasn't possible: the key is on Google's free tier (**20 requests/day**). The first attempt silently fell back to rules on 163/165 calls. That exposed a harness bug (fallbacks were being scored as the model's answers); it's fixed and those results were discarded. |
| `anthropic:claude-haiku-5-5` · `claude-sonnet-5-5` · `claude-opus-5-5` | Not run yet (no Claude credentials in the build environment). The provider is implemented with the official SDK and structured outputs and tested against a mocked API. |

Run the full bake-off with your own keys:

```bash
ant auth login            # or set ANTHROPIC_API_KEY  (then CLAUDE_ENABLED=1 for the browser sign-in)
python -m evals.run --engines rules,gemini:gemini-3.5-flash,anthropic:claude-haiku-5-5,anthropic:claude-sonnet-5-5,router --rpm 30
python -m evals.run --set holdout --engines rules,anthropic:claude-haiku-5-5,router
python -m evals.agent --engine anthropic:claude-sonnet-5-5 --judge anthropic:claude-haiku-5-5   # LLM-as-judge
```

## How the AI works

```mermaid
flowchart LR
  F[Website form / Typeform / Tally / Zapier] --> R[Redact PII]
  R --> X{Router}
  X -- obvious spam --> RU[Rules engine]
  X -- cheap model first --> P[Gemini Flash / Claude Haiku]
  P -- red flag, high urgency or low confidence --> E[Stronger model: Claude Sonnet]
  P --> S[Safety net: emergency red flags can only raise urgency]
  E --> S
  RU --> S
  S --> DB[(SQLite: leads, llm_calls trace)]
  DB --> D[Live team desk via SSE]
  D -- Draft follow-up --> A[Agent: search_kb + check_availability]
  A --> G[Guardrails: prices grounded, real slots, no diagnosis / meds / promises]
  G --> H[Human reviews and sends]
```

- **Engines** ([`app/triage.py`](app/triage.py), [`app/llm.py`](app/llm.py)): `rules`, `gemini:<model>`, `anthropic:<model>` or `router`, chosen with `TRIAGE_ENGINE`. Claude uses the official `anthropic` SDK with **structured outputs** (`messages.parse` → a validated Pydantic object). Gemini uses JSON mode plus Pydantic validation.
- **Router:** obvious spam never reaches a model. A cheap model goes first and escalates to a stronger one on an emergency red flag, high or emergency urgency, or self-reported confidence below `ROUTER_MIN_CONFIDENCE`. Any failure falls back to rules.
- **Safety net** ([`app/rules.py`](app/rules.py)): runs on the raw text after every model and can only *raise* urgency. Emergencies get a fixed script (call 998), never model-written advice.
- **Tracing:** every model call is stored in `llm_calls` (engine, prompt version, tokens, cost, latency, exact error). The desk shows it per lead and as totals under Insights. That's how the Gemini 429s above became visible.
- **Prompt versioning:** prompts live in [`app/prompts/`](app/prompts). Every call records `name@sha256[:8]`, so a result can always be traced to the exact prompt text.
- **Follow-up agent** ([`app/agent.py`](app/agent.py)): a Claude tool-use loop with `search_kb` (BM25 over the clinic's markdown [knowledge base](app/kb)) and `check_availability` (calendar) and a JSON-schema final answer. Without Claude credentials, a deterministic template agent uses the same tools.
- **Guardrails** ([`app/guardrails.py`](app/guardrails.py)) check a draft against what the tools *actually returned*, not what the model claims. Every price must appear in a retrieved chunk and every day or time must be a real free slot. Diagnosis, medication advice, promises and missing emergency instructions are all blocked. A blocked model draft is kept for review and the safe template reply is offered instead.
- **MCP server** ([`app/mcp_server.py`](app/mcp_server.py)): `python -m app.mcp_server` exposes `triage_enquiry`, `search_clinic_kb`, `check_availability`, `list_leads`, `draft_followup` and `eval_summary` to Claude Desktop, Claude Code or any MCP client. All tools are read-only or side-effect-free. Contact details are hidden unless asked for, and nothing can message a patient.

### Design decisions

- **Evals before features.** The golden set and harness were the first commit of this upgrade. Baseline numbers were recorded before any change, and the held-out set was committed before tuning. Both appear in the git history.
- **Safety-critical logic is deterministic.** Emergency detection, guardrails and the "never auto-send" rule don't depend on a model behaving. A model can make triage *better*, but it can't make an emergency get missed.
- **A fallback is an error, not an answer.** The harness scores a model only on answers that model produced.
- **BM25, not embeddings.** The KB is a few dozen short, clinic-written sections full of exact terms ("Invisalign", "Daman", "AED"). BM25 needs no API key or vector store, and it's deterministic, so the retrieval eval runs in CI. Embeddings come in when the corpus or query vocabulary outgrows it.
- **Cost-aware routing.** Most enquiries are easy, so the cheap model handles them and the expensive one only sees the hard or dangerous ones. The `--rpm` flag and per-engine cost columns exist so the router's thresholds can be set from data once the bake-off has run.

### Known limitations

- The golden and held-out labels were written by the same author as the rules (see [`evals/RUBRIC.md`](evals/RUBRIC.md)). An independent labeller would make the held-out numbers stronger. The KB, retrieval and guardrail sets were also tuned on.
- The template agent replies in English. The Claude agent writes in the patient's language.
- The calendar is a deterministic demo ([`app/schedule.py`](app/schedule.py)), and the KB describes a fictional clinic.

## What's in it

| Patient side (`/`) | Team side (`/app`, login required) |
|---|---|
| Clinic website: treatments, how it works, FAQ | **Live lead desk**: new enquiries appear instantly (Server-Sent Events), with a toast for urgent ones |
| Real enquiry form, English and Arabic | AI triage: treatment, urgency, intent 0–100, language, summary, next step |
| The patient gets a reference number (`CP-7K2M9Q`), never the internal triage | Drafted reply, sent by a human: one click to WhatsApp, email, copy or call |
| Emergency wording tells the patient to call emergency services | Status (new · contacted · booked · lost · spam), **assign to a teammate**, notes, full timeline |
| Content comes from the clinic's settings | Insights: demand by treatment and source, AI cost, triage time |
| | Settings: clinic name, services, tone and booking link. These update the website and the AI immediately |
| | Team: owner / admin / staff roles, add members, deactivate (sessions end at once) |

Everything syncs: change a status in one tab and every other open desk updates within a second.

## Stack

- **Backend:** Python 3.11, FastAPI, SQLite (WAL), httpx; the official `anthropic` SDK for Claude and the `mcp` SDK for the MCP server. No ORM or build step.
- **Live sync:** Server-Sent Events. Lead created, lead updated, note added, agent draft, and settings and team changes are pushed to every desk. After a reconnect the desk re-syncs anything it missed.
- **Frontend:** plain HTML/CSS/JS. The public site uses GSAP 3.15 (ScrollTrigger + ScrollSmoother), loaded from jsDelivr with Subresource Integrity hashes.

## Security

- **Auth:** scrypt password hashes. Session tokens are random, only their SHA-256 is stored, and they live in an HttpOnly + SameSite=Lax (+ Secure in prod) cookie for 14 days. Changing a password or deactivating a user revokes their sessions.
- **CSRF:** every write to the team API requires an `X-Requested-With: ClinicPulse` header, which cross-site forms can't send.
- **First-run setup** is protected by `SETUP_TOKEN` and only works while no users exist.
- **Login:** timing-safe (a dummy hash is checked for unknown emails) and rate-limited per IP.
- **Patient privacy:** names, phones, emails and links are **redacted before anything reaches the LLM**.
- **Prompt-injection resistant:** the enquiry is treated as untrusted data and the output must match a strict schema. If it doesn't, the rules engine takes over.
- **Emergency safety net:** named red-flag categories can only *raise* urgency; emergency recall is 100% on both eval sets and gated in CI.
- **Never auto-sends:** replies are drafts. A person presses send in WhatsApp or email.
- **Hardening:** webhook secret (constant-time compare), per-IP rate limits, strict CSP, `frame-ancestors 'none'`, and patient text only ever rendered with `textContent`.

## Run locally

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows  (source .venv/bin/activate on Mac/Linux)
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Open http://localhost:8000/setup to create the owner account (tick "add sample enquiries" to try it out). Then open the website at http://localhost:8000 in another tab, send an enquiry, and watch it land on the desk.

Configuration is through environment variables (see `.env.example`). For local use, put them in a `.env` file in the project folder (it's gitignored). For example, `GEMINI_API_KEY=...` turns on AI triage. Real environment variables, like the ones set on your host, always take priority over `.env`.

## Tests

```bash
pytest -q
python -m evals.run --gate                     # triage, golden set
python -m evals.run --set holdout --gate       # triage, held-out set
python -m evals.retrieval --gate               # knowledge-base retrieval
python -m evals.agent --gate                   # guardrails + follow-up agent
```

There are 52 tests, and CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs them plus four eval gates: golden, held-out, retrieval, and agent/guardrails. The tests cover the router paths, the Claude request shape (structured outputs, no sampling params, PII redacted) and cost, fallbacks being traced, the agent's scripted tool loop, a hallucinated price being blocked, database migration, the MCP server end to end over stdio, and the eval scoring code itself. They also cover: PII redaction, rules triage, emergency escalation, and the Gemini path (mocked: redaction, cost, bad-output fallback, treatment clamping), plus Typeform/Tally parsing. API: public enquiry hides internal triage, rate limiting, auth required on every team route, one-time setup + setup token, cookie flags, CSRF, the lead workflow with its event timeline, live-sync events, the webhook secret, settings flowing to the website and the AI, roles (staff can't change settings or the team), deactivation ending sessions, password change, and adding/removing sample data.

## Use it from Claude (MCP)

```bash
claude mcp add clinicpulse -- python -m app.mcp_server      # Claude Code, run from this folder
```

For Claude Desktop, add `{"command": "<path>/.venv/Scripts/python", "args": ["-m", "app.mcp_server"], "cwd": "<this folder>"}` under `mcpServers`. Then ask things like *"list today's high-urgency leads and draft a follow-up for the newest one"*.

## Deploy on Render

1. Push this folder to a GitHub repo.
2. Render → **New → Blueprint** → pick the repo. It reads `render.yaml`: a Starter instance with a 1 GB persistent disk, so data survives redeploys.
3. Optional: set `GEMINI_API_KEY` (https://aistudio.google.com/apikey). Without it the free rules engine runs.
4. Copy the generated `SETUP_TOKEN` from the service's Environment tab, open `https://YOUR-URL/setup`, and create the owner account.
5. Invite your team from **Team**, and connect other forms using the webhook URL shown in **Settings**.

## API

| Method | Path | Auth | What |
|---|---|---|---|
| `GET` | `/api/public/clinic` | public | Clinic name, city, services (drives the website) |
| `POST` | `/api/public/enquiries` | public, rate-limited | Submit an enquiry → `{ref, message, urgent}` |
| `POST` | `/api/webhook/lead` | `X-Webhook-Secret` | Typeform / Tally / generic JSON |
| `POST` | `/api/auth/setup` · `/login` · `/logout` | – | First-run owner setup, sign in, sign out |
| `GET` | `/api/stream` | team | Server-Sent Events: `lead.created`, `lead.updated`, `lead.event`, `settings.updated`, `team.updated` |
| `GET` | `/api/leads` · `/api/leads/{id}` | team | Leads (detail includes timeline, model-call trace and agent draft) |
| `PATCH` | `/api/leads/{id}` | team | `{status?, assigned_to?, unassign?}` |
| `POST` | `/api/leads/{id}/notes` · `/activity` | team | Add a note / log a reply or call |
| `POST` | `/api/leads/{id}/agent-draft` | team | Run the follow-up agent → draft, checks, sources, tool calls |
| `GET` | `/api/ai/usage` | team | Model calls, failures, spend and latency per engine; routing breakdown |
| `GET` | `/api/stats` | team | KPIs and demand breakdowns |
| `GET/PUT` | `/api/settings/clinic` | admin to edit | Clinic profile |
| `GET/POST/PATCH` | `/api/team` | admin to edit | Team members and roles |

Interactive docs at `/docs`.

## Roadmap

- Multi-clinic (one deployment, many clinics, each with its own profile and webhook key)
- WhatsApp Business API sending after human approval; push to GoHighLevel / HubSpot
- Response-time SLA alerts ("hot lead not contacted in 15 min")
- Run the full Claude/Gemini bake-off and set router thresholds from it
- Replace the demo calendar with Cal.com / Google Calendar
- AI-search (GEO) visibility check: does the clinic show up when patients ask ChatGPT or Gemini?

---
Built by Zayed Kazim · [github.com/zaidrazavi](https://github.com/zaidrazavi)
