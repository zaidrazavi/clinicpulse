"""ClinicPulse as an MCP server (stdio), so Claude Desktop, Claude Code or any MCP client can use it.

    python -m app.mcp_server

Tools are read-only or side-effect-free on purpose: an assistant can triage text, look things up,
read leads and draft replies, but it cannot change a lead, send a message or see contact details
unless explicitly asked (include_contact=True). Uses the same settings and database as the web app.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

from . import kb, schedule
from .agent import draft_followup as _draft
from .config import clinic_from, load_settings
from .db import Store
from .triage import Enquiry, triage

ROOT = Path(__file__).resolve().parent.parent
_settings = load_settings()

server = FastMCP(
    "clinicpulse",
    instructions=(
        "ClinicPulse is an AI front desk for a clinic. Use triage_enquiry to classify a patient message, "
        "search_clinic_kb for the clinic's own prices/policies/aftercare, check_availability for free slots, "
        "list_leads to see recent enquiries and draft_followup for a grounded reply draft. Nothing here sends "
        "messages to patients; drafts are for a human to review."
    ),
)


def _store() -> Store:
    return Store(_settings.db_path)


def _settings_with_clinic(store: Store):
    return replace(_settings, clinic=clinic_from(store, _settings))


@server.tool()
async def triage_enquiry(message: str, name: str = "Patient", phone: str | None = None,
                         engine: str | None = None) -> dict:
    """Triage one patient enquiry: treatment, urgency (low/medium/high/emergency), spam, intent score,
    language, emergency red flags, a reply draft and the full model-call trace. Nothing is stored.
    engine: rules | gemini:<model> | anthropic:<model> | router (default: the app's configured engine)."""
    store = _store()
    try:
        s = _settings_with_clinic(store)
    finally:
        store.close()
    t = await triage(Enquiry(name=name, phone=phone, message=message, source="mcp"), s, engine=engine)
    return t.model_dump()


@server.tool()
def search_clinic_kb(query: str, k: int = 3) -> list[dict]:
    """Search the clinic knowledge base (prices, payment plans, insurance, hours, location, team,
    aftercare guidance, policies). Returns the best-matching sections with their ids and BM25 scores."""
    return [{"id": h.chunk.id, "title": h.chunk.title, "text": h.chunk.text, "score": h.score}
            for h in kb.search(query, k=max(1, min(k, 10)))]


@server.tool()
def check_availability(days_ahead: int = 7,
                       part_of_day: Literal["any", "morning", "afternoon", "evening"] = "any") -> list[str]:
    """Free appointment slots in the clinic calendar (Dubai time). Demo calendar."""
    return schedule.free_slots(days_ahead, part_of_day, limit=8)


@server.tool()
def list_leads(status: str | None = None, urgency: str | None = None, limit: int = 20,
               include_contact: bool = False) -> list[dict]:
    """Recent leads, newest first, optionally filtered by status (new/contacted/booked/lost/spam) or
    urgency. Contact details are omitted unless include_contact is true."""
    store = _store()
    try:
        rows = store.list_leads(500)
    finally:
        store.close()
    keep = ["ref", "created_at", "name", "source", "treatment", "urgency", "intent_score", "is_spam", "status",
            "summary", "next_action", "language", "engine", "route", "red_flags"]
    if include_contact:
        keep += ["email", "phone", "message"]
    out = [{k: r.get(k) for k in keep} for r in rows
           if (not status or r["status"] == status) and (not urgency or r["urgency"] == urgency)]
    return out[: max(1, min(limit, 200))]


@server.tool()
async def draft_followup(lead_ref: str) -> dict:
    """Draft a grounded follow-up for a lead (by reference, e.g. CP-AB12CD): KB facts + real calendar
    slots, checked by deterministic guardrails. Returns the draft and its checks; it is NOT sent or saved."""
    store = _store()
    try:
        lead = next((r for r in store.list_leads(1000) if r["ref"] == lead_ref.strip().upper()), None)
        s = _settings_with_clinic(store)
    finally:
        store.close()
    if not lead:
        raise ValueError(f"No lead with reference {lead_ref!r}")
    d = await _draft(lead, s)
    return {k: v for k, v in d.as_dict().items() if k != "trace"}


@server.tool()
def eval_summary() -> str:
    """The latest offline eval results: triage golden + held-out sets, KB retrieval and the agent."""
    parts = []
    for name in ("summary.golden.md", "summary.holdout.md"):
        p = ROOT / "evals" / "results" / name
        if p.exists():
            parts.append(p.read_text(encoding="utf-8"))
    for name in ("retrieval.json", "agent_template.json"):
        p = ROOT / "evals" / "results" / name
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            data = {k: v for k, v in data.items() if k not in ("misses", "failures")}
            if "agent" in data:
                data["agent"] = {k: v for k, v in data["agent"].items() if k != "failures"}
                data["guardrails"] = {k: v for k, v in data["guardrails"].items() if k != "mistakes"}
            parts.append(f"{name}: {json.dumps(data)}")
    return "\n\n".join(parts) or "No eval results yet: run python -m evals.run"


def main() -> None:
    server.run()  # stdio transport


if __name__ == "__main__":
    main()
