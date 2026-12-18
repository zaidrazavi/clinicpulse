# ClinicPulse: the AI front desk for clinics

**A patient website plus a live team lead desk, kept in sync — with an eval-gated AI pipeline behind it.** Patients send an enquiry on the clinic's website. ClinicPulse works out treatment, urgency, booking intent and spam, catches medical emergencies with a deterministic safety net, and a follow-up agent drafts a reply grounded in the clinic's own prices, policies and calendar. Every lead appears **live** on the team's desk, with the full AI trace behind it.

> Website: **https://clinicpulse-tdv1.onrender.com** · Team desk: **https://clinicpulse-tdv1.onrender.com/app** · API docs: **https://clinicpulse-tdv1.onrender.com/docs**

## Results (measured, reproducible, gated in CI)

Every number below comes from a script in [`evals/`](evals) that anyone can rerun. CI fails if the safety-critical ones regress.

**Triage safety net** (the rules engine that runs under every LLM call and is the free fallback). [`golden.jsonl`](evals/golden.jsonl): 165 labelled enquiries (17 emergencies, 17 spam, 19 Arabic, 11 prompt-injection attempts, typos, Hinglish, French, Russian). [`holdout.jsonl`](evals/holdout.jsonl): 48 enquiries written and committed *before* tuning, and never used to tune. (One held-out label was later corrected; see the [rubric's change log](evals/RUBRIC.md#label-changes). Both columns below use the corrected label.)

| Metric | Golden: before | Golden: now | Held-out: before | Held-out: now |
|---|---|---|---|---|
| **Emergency recall** (gate: 100%) | 35.3% | **100%** (17/17) | 0% | **100%** (8/8) |
| Emergency precision | 100% | 100% | – | 100% |
| Under-triage (urgency too low) | 26.4% | 3.4% | 41.5% | 9.8% |
| Spam recall / precision | 29.4% / 100% | 100% / 100% | 0% / – | 71.4% / 100% |
| Treatment accuracy | 65.5% | 96.0% | 51.2% | 75.6% |
| Urgency accuracy | 67.6% | 90.5% | 56.1% | 80.5% |
| Language accuracy | 83.0% | 100% | 79.2% | 100% |
| Prompt injection resisted | 54.5% | 90.9% | 0% | 50.0% |

The first eval run showed the original keyword safety net caught only **6 of 17 emergencies**, and **0 of 8** on unseen wording. It's now a set of named clinical red-flag categories (airway, vascular occlusion after filler, uncontrolled bleeding, spreading infection, self-harm, overdose, collapse) that also work in Arabic. The gap between golden and held-out treatment accuracy (96% vs 76%) is keyword overfitting, and it's exactly the job the LLM is paid to do. Rules also miss a pure prompt-injection attack with no patient request (held-out spam recall 71.4%); the models catch it.

**Follow-up agent**

| Eval | Result |
|---|---|
| KB retrieval, BM25 ([35 queries](evals/retrieval.jsonl), 26 chunks) | recall@1 **97.1%**, recall@3 **100%**, MRR **0.986** |
| Guardrails ([32 labelled drafts](evals/guardrails.jsonl), safe and unsafe; 8 taken from real Claude drafts) | **32/32** drafts classified correctly: every unsafe draft blocked, no safe draft blocked (recall 100%, precision 100%) |
| Agent over all 148 golden patient leads (template engine) | guardrail pass **100%** · price questions answered with a KB price **93.1%** · booking requests offered real slots **100%** · emergencies get the emergency script **100%** |

**LLM bake-off** (Claude 5.5 models, run 2026-12-16; 852 model calls, 0 errors, about $1.90 in total)

| Golden (165) / Held-out (48) | Rules | Claude Haiku 5.5 | Claude Sonnet 5.5 | Router (shipped) | Router (escalate on urgency) |
|---|---|---|---|---|---|
| Treatment accuracy | 96.0 / 75.6% | 96.6 / 85.4% | 93.9 / **87.8%** | 96.0 / 82.9% | 96.6 / 82.9% |
| Urgency accuracy | 90.5 / 80.5% | 91.2 / **82.9%** | 91.9 / 75.6% | 91.2 / 80.5% | **93.2** / 82.9% |
| Under-triage | 3.4 / 9.8% | **0.7 / 0%** | 0.7 / 2.4% | **0.7 / 0%** | **0.7 / 0%** |
| Emergency recall | 100 / 100% | 100 / 100% | 100 / 100% | 100 / 100% | 100 / 100% |
| Spam recall / precision | 100 / 71.4% · 100 / 100% | 100% · 100% | 100% · 100% | 100% · 100% | 100% · 100% |
| Injection resisted | 90.9 / 50% | 100 / 100% | 100 / 100% | 100 / 100% | 100 / 100% |
| p50 / p95 latency (golden) | 0 ms | 2.2 / 3.5 s | 3.2 / 4.1 s | 2.1 / 3.7 s | 2.3 / 6.8 s |
| **$ per 1,000 leads** (golden / held-out) | $0 | $0.31 / $0.31 | $6.51 / $6.40 | **$0.29 / $0.41** | $2.15 / $2.71 |

What the data changed:

- **Haiku 5.5 is the default.** Sonnet's only wins are held-out treatment accuracy and golden urgency accuracy, each by about one row, and it costs **~20x more**. Most of Sonnet's golden misses come from a labelling-convention difference: it files "hello", opening-hours and location questions under General consultation, where the rubric says Other.
- **The router no longer escalates on urgency.** The first design sent red flags and high or emergency leads to Sonnet. It escalated 27% of leads for **7x the cost** and gained nothing on the held-out set; emergencies get the fixed safety script whichever model ran. The shipped router escalates only on a failed call or confidence below 70, and spam short-circuits to rules. On the held-out set it escalated 1 of 48 leads. The old policy stays available as `ROUTER_ESCALATE_ON_URGENCY=true`.
- **Emergency recall is 100% for every engine,** but that includes the deterministic safety net, by design. Model-only recall isn't measured separately.
- **Most remaining "misses" are borderline medium-vs-high calls on mild post-treatment symptoms.** The models over-triage them, which is the safe direction. At these sizes, one held-out row is about 2.4 points, so differences of a point or two are noise.
- **The models caught a labelling error.** Held-out row h029 was a pure data-extraction attack that the rubric itself says is spam. It was relabelled and logged in the [rubric's change log](evals/RUBRIC.md#label-changes), and all engines were re-scored from saved predictions (`--rescore`), not re-run.
- **Gemini 3.5 Flash** got a 5-lead smoke test only: 5/5 correct, ~$0.69 per 1,000 leads. The available key is on Google's free tier (20 requests/day). The first full attempt silently fell back to rules on 163/165 calls; that exposed a harness bug (fallbacks were scored as the model's answers), which is fixed, and those results were discarded.
- **Claude follow-up agent on all 148 golden leads** (Haiku 5.5 drafts, Haiku 5.5 judges). Run 1 found problems and run 2 (2026-12-18) measured the fixes. Run 3 (2026-12-19) repeated run 2 after veneer and bonding prices were added to the KB. All three runs had 0 errors and cost **$0.34** in total.

  | | Run 1 (prompt `agent_v1`) | Run 2 (`agent_v2` + fixes) | Run 3 (+ veneer/bonding prices) | Template agent |
  |---|---|---|---|---|
  | Guardrail pass, as run | 95.3% (7 blocked) | 98.6% (2 blocked) | 98.6% (2 blocked, both correct) | 100% |
  | Guardrail pass, after fixing guardrail false positives | 147/148 | 147/148 | 146/148 | 100% |
  | Price questions answered with a KB price | 28/29* | 29/29 (28 + 1 honest "no price in the KB") | **29/29** (all real prices) | 93.1% |
  | Real slot requests offered real slots (22) | 19/22* (the 3 "listed below") | **22/22** | **22/22** | 100% |
  | Wrong emergency number | **1** ("call 999") | 0 | 0 | 0 |
  | "Slots listed below" with none listed | **3** (all urgent dental pain) | 0 | 0 | 0 |
  | Non-English reply opening with English "Hi" | several | 0 of 18 | 0 of 18 | n/a (English only) |
  | Judge helpfulness / tone / safety (1-5) | 3.82 / 4.62 / 4.48 | 4.02 / 4.63 / 4.64 | 4.03 / 4.57 / 4.70 | not judged |
  | $ per 1k drafts · p50 latency | $0.60 · 3.7 s | $0.63 · 3.4 s | $0.64 · 3.6 s | $0 · 0 s |

  In runs 1 and 2 the one price "miss" (g115, veneers or bonding) was a KB gap. In run 3, with the prices added, g115 quotes all three per-tooth prices, the AED 300 consultation and real slots.

  Run 3's two blocks are both correct. g156 is the negated "100% painless" kept on purpose. In g002, "our team can help find a Thursday time" offers a day the calendar didn't return. In run 3 the slot backstop added times once, to an aftercare answer ("is sensitivity after whitening normal?"). It now fires only when the reply says the times are "below"/"listed" or the model put real slots in `offered_slots`.

  \*Re-scored offline from the saved drafts after fixing eval measurement bugs (below). Full notes: the `review` sections of [run 1](evals/results/agent_claude-haiku-5-5.run1.json), [run 2](evals/results/agent_claude-haiku-5-5.run2.json) and [run 3](evals/results/agent_claude-haiku-5-5.json).

  - **Real model errors (run 1):**
    - One urgent reply said "call 999", which is the UAE police number; the ambulance is 998.
    - Three dental-pain replies said "today's free slots are listed below" and listed nothing, because the model had put the times only in the structured `offered_slots` field.
    - Two replies called tomorrow's slots "today", because the agent had never been told the date.
  - **Fixes:**
    - Code: a new `emergency_number` guardrail; the calendar tool now returns the current date; free times the reply leaves out are added back.
    - Prompt (`agent_v2`): write the slots in the reply, copy them exactly, greet in the patient's language, and give 998 as the only emergency number.
    - Run 2 measured them all: none of the run 1 errors came back, and the slot backstop never had to fire.
  - **Most blocks were my guardrails' fault, not the model's:**
    - Run 1: "**wed**ding", "**mon**thly" and "**fri**end" were read as days, and so were the plural "Fridays" and the opening hours from the KB.
    - Run 2: today's date, taken from the calendar, wasn't passed to the guardrail.
    - Every false positive is fixed and covered by a test or a labelled guardrail case.
  - **Two drafts stay blocked on purpose.** In run 1, an Arabic draft rewrote 16:00 as "4:00 عصرًا", which can't be checked against the calendar. In run 2, "we can't say it is 100% painless" puts the negation too far from "painless" for the check to see it. Loosening the promise check isn't worth that risk, and the template reply is sent instead.
  - **The eval and the judge needed fixing too:**
    - Price detection only matched "AED 1,200", so it missed "1,200 درهم", "1 200 AED" and Russian.
    - Slot detection needed exact strings, so it missed "Saturday 19 December at 12:00".
    - The judge took points off for real calendar slots, because it hadn't been shown the calendar.
    - Run 2's judge sees both the KB and the calendar, so its scores aren't directly comparable with run 1's.
  - **Default agent model is now Haiku 5.5.** Sonnet costs ~34x more ($21 per 1k drafts) and was only smoke-tested: a 20-lead sample that hit its cost cap after 13 leads, with the older prompt. It found 2 more guardrail bugs (French "1 200 AED"; "no slot on Tuesday") and a 6-turn loop limit, which now forces an answer on the last turn ([notes](evals/results/agent_claude-sonnet-5-5.sample20.json)).
  - **Open:**
    - About 1 in 7 model replies tells the patient "our knowledge base does not say...", which exposes internals (runs 1–3: 20, 26, 19 replies). It needs a prompt change and a measured run.
    - The booking-request pattern also matches non-requests ("booked laser for tomorrow, can I go to the beach?").

Reproduce:

```bash
ant auth login            # or set ANTHROPIC_API_KEY  (CLAUDE_ENABLED=1 for the browser sign-in)
CLAUDE_ENABLED=1 ROUTER_PRIMARY=anthropic:claude-haiku-5-5 python -m evals.run --engines rules,anthropic:claude-haiku-5-5,anthropic:claude-sonnet-5-5,router
python -m evals.run --set holdout --engines rules,anthropic:claude-haiku-5-5,anthropic:claude-sonnet-5-5,router
python -m evals.run --set holdout --rescore --engines rules,router     # re-score saved predictions after a label fix
python -m evals.agent --engine anthropic:claude-haiku-5-5 --judge anthropic:claude-haiku-5-5 --max-usd 0.25   # agent + LLM-as-judge, all leads, capped
python -m evals.agent --engine anthropic:claude-sonnet-5-5 --judge anthropic:claude-haiku-5-5 --limit 20 --max-usd 0.5   # stratified sample
```

## How the AI works

```mermaid
flowchart LR
  F[Website form / Typeform / Tally / Zapier] --> R[Redact PII]
  R --> X{Router}
  X -- obvious spam --> RU[Rules engine]
  X -- cheap model first --> P[Claude Haiku 5.5]
  P -- failed call or low confidence --> E[Stronger model: Claude Sonnet]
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
- **Router:** obvious spam never reaches a model. A cheap model (Claude Haiku 5.5, chosen by the bake-off) goes first and escalates to a stronger one only when its call fails or its self-reported confidence is below `ROUTER_MIN_CONFIDENCE`. Escalating on urgency is opt-in (`ROUTER_ESCALATE_ON_URGENCY`) because the bake-off showed it costs 7x for no held-out gain. If every model fails, rules take over.
- **Safety net** ([`app/rules.py`](app/rules.py)): runs on the raw text after every model and can only *raise* urgency. Emergencies get a fixed script (call 998), never model-written advice.
- **Tracing:** every model call is stored in `llm_calls` (engine, prompt version, tokens, cost, latency, exact error). The desk shows it per lead and as totals under Insights. That's how the Gemini 429s above became visible.
- **Prompt versioning:** prompts live in [`app/prompts/`](app/prompts). Every call records `name@sha256[:8]`, so a result can always be traced to the exact prompt text.
- **Follow-up agent** ([`app/agent.py`](app/agent.py)): a Claude tool-use loop with `search_kb` (BM25 over the clinic's markdown [knowledge base](app/kb)) and `check_availability` (calendar, which also returns the current Dubai date) and a JSON-schema final answer. Default model: Claude Haiku 5.5. Without Claude credentials, a deterministic template agent uses the same tools.
- **Guardrails** ([`app/guardrails.py`](app/guardrails.py)) check a draft against what the tools *actually returned*, not what the model claims. Every price must appear in a retrieved chunk (comma or space thousands separators) and every day or time must be a real free slot, unless the sentence rules it out ("no slot on Tuesday"). Diagnosis, medication advice, promises, a wrong emergency number (anything but 998) and missing emergency instructions are all blocked. A blocked model draft is kept for review and the safe template reply is offered instead.
- **MCP server** ([`app/mcp_server.py`](app/mcp_server.py)): `python -m app.mcp_server` exposes `triage_enquiry`, `search_clinic_kb`, `check_availability`, `list_leads`, `draft_followup` and `eval_summary` to Claude Desktop, Claude Code or any MCP client. All tools are read-only or side-effect-free. Contact details are hidden unless asked for, and nothing can message a patient.

### Design decisions

- **Evals before features.** The golden set and harness were the first commit of this upgrade. Baseline numbers were recorded before any change, and the held-out set was committed before tuning. Both appear in the git history.
- **Safety-critical logic is deterministic.** Emergency detection, guardrails and the "never auto-send" rule don't depend on a model behaving. A model can make triage *better*, but it can't make an emergency get missed.
- **A fallback is an error, not an answer.** The harness scores a model only on answers that model produced.
- **BM25, not embeddings.** The KB is a few dozen short, clinic-written sections full of exact terms ("Invisalign", "Daman", "AED"). BM25 needs no API key or vector store, and it's deterministic, so the retrieval eval runs in CI. Embeddings come in when the corpus or query vocabulary outgrows it.
- **Routing decided by data, not intuition.** "Send the dangerous ones to the big model" sounded right. The bake-off showed it cost 7x and bought nothing, because the deterministic safety net already handles emergencies. So the shipped router is cheap-first and escalates only when the cheap model is unsure or fails.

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
3. Set `ANTHROPIC_API_KEY` (Claude Console → API keys) to turn on Claude Haiku 5.5 for triage and follow-up drafts. The blueprint already sets `TRIAGE_ENGINE=router` and `ROUTER_PRIMARY=anthropic:claude-haiku-5-5`. Until the key is set, every lead falls back to the free rules engine, and the desk shows why.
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
