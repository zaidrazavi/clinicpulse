# ClinicPulse: the AI front desk for clinics

**A patient website plus a live team lead desk, kept in sync.** Patients send an enquiry on the clinic's website. In about a second, ClinicPulse works out the treatment, urgency, booking intent and spam, and drafts a reply in the clinic's tone. The enquiry then appears **live** on every signed-in team member's screen, so the right person calls the right patient first.

> Website: **https://clinicpulse-tdv1.onrender.com** · Team desk: **https://clinicpulse-tdv1.onrender.com/app** · API docs: **https://clinicpulse-tdv1.onrender.com/docs**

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

## Architecture

```
 Clinic website form ─┐
 Typeform / Tally ────┼─► FastAPI ─► Redact PII ─► Gemini (JSON, schema-validated)
 Zapier / any JSON ───┘      │                       │ no key / error → rules engine
                             │                       ▼
                             ├──── SQLite (WAL): leads · events · users · sessions · settings
                             │
                             └──► Broadcaster ──SSE /api/stream──► every open team desk
                                                                 └► Slack alert (urgent / hot)
```

- **Backend:** Python 3.11, FastAPI, SQLite (WAL), httpx. No ORM or build step.
- **Live sync:** Server-Sent Events. Lead created, lead updated, note added, settings and team changes are pushed to all desks. After a reconnect the desk re-syncs anything it missed.
- **AI:** Google Gemini (`gemini-3.5-flash`) via REST, JSON output validated with Pydantic, plus a rules engine as the fallback.
- **Frontend:** plain HTML/CSS/JS. The public site uses GSAP 3.15 (ScrollTrigger + ScrollSmoother) for scroll reveals, a pinned card stack, and word-by-word scrubbing. It is loaded from jsDelivr with Subresource Integrity hashes.

## Security

- **Auth:** scrypt password hashes. Session tokens are random, only their SHA-256 is stored, and they live in an HttpOnly + SameSite=Lax (+ Secure in prod) cookie for 14 days. Changing a password or deactivating a user revokes their sessions.
- **CSRF:** every write to the team API requires an `X-Requested-With: ClinicPulse` header, which cross-site forms can't send.
- **First-run setup** is protected by `SETUP_TOKEN` and only works while no users exist.
- **Login:** timing-safe (a dummy hash is checked for unknown emails) and rate-limited per IP.
- **Patient privacy:** names, phones, emails and links are **redacted before anything reaches the LLM**.
- **Prompt-injection resistant:** the enquiry is treated as untrusted data and the output must match a strict schema. If it doesn't, the rules engine takes over.
- **Emergency safety net:** rules can only *raise* urgency, so "can't breathe" or "face swelling" is never missed.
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
```

There are 28 tests. Core: PII redaction, rules triage, emergency escalation, and the Gemini path (mocked: redaction, cost, bad-output fallback, treatment clamping), plus Typeform/Tally parsing. API: public enquiry hides internal triage, rate limiting, auth required on every team route, one-time setup + setup token, cookie flags, CSRF, the lead workflow with its event timeline, live-sync events, the webhook secret, settings flowing to the website and the AI, roles (staff can't change settings or the team), deactivation ending sessions, password change, and adding/removing sample data.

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
| `GET` | `/api/leads` · `/api/leads/{id}` | team | Leads (detail includes the timeline) |
| `PATCH` | `/api/leads/{id}` | team | `{status?, assigned_to?, unassign?}` |
| `POST` | `/api/leads/{id}/notes` · `/activity` | team | Add a note / log a reply or call |
| `GET` | `/api/stats` | team | KPIs and demand breakdowns |
| `GET/PUT` | `/api/settings/clinic` | admin to edit | Clinic profile |
| `GET/POST/PATCH` | `/api/team` | admin to edit | Team members and roles |

Interactive docs at `/docs`.

## Roadmap

- Multi-clinic (one deployment, many clinics, each with its own profile and webhook key)
- WhatsApp Business API sending after human approval; push to GoHighLevel / HubSpot
- Response-time SLA alerts ("hot lead not contacted in 15 min")
- AI-search (GEO) visibility check: does the clinic show up when patients ask ChatGPT or Gemini?

---
Built by Zayed Kazim · [github.com/zaidrazavi](https://github.com/zaidrazavi)
