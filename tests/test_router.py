"""Router, Claude provider and trace storage — all with mocked HTTP, no network, no keys."""
import json
from dataclasses import replace

import httpx
import httpx2  # the anthropic SDK's HTTP stack
import pytest

from app.config import Settings
from app.db import Store
from app.triage import Enquiry, triage

S = Settings()
GOOD = {"treatment": "Invisalign / aligners", "urgency": "low", "intent_score": 82, "is_spam": False,
        "summary": "Adult asking about aligner price.", "reply_draft": "Hi {first_name}, thanks for asking!",
        "next_action": "Reply today", "language": "en", "confidence": 90}


def gemini_mock(payload: dict, calls: list):
    def handler(req: httpx.Request):
        calls.append(json.loads(req.content))
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 100}})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def claude_mock(payload: dict, calls: list, status: int = 200):
    def handler(req: httpx2.Request):
        calls.append(json.loads(req.content))
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "api_error", "message": "boom"}})
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 200}})
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


@pytest.mark.anyio
async def test_claude_structured_output_request_and_cost():
    calls: list = []
    s = replace(S, claude_enabled=True)
    e = Enquiry(name="Priya Nair", message="Priya here, how much is Invisalign?")
    async with claude_mock(GOOD, calls) as ch:
        t = await triage(e, s, engine="anthropic:claude-haiku-5-5", claude_http=ch)
    body = calls[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["output_config"]["format"]["type"] == "json_schema"   # structured outputs, not free text
    assert body["output_config"]["effort"] == "low"
    assert "temperature" not in body                                   # sampling params are rejected on 5.x
    assert "Priya" not in json.dumps(body["messages"])                 # PII redacted before the call
    assert t.engine == "anthropic:claude-haiku-5-5" and t.reply_draft == "Hi Priya, thanks for asking!"
    assert t.cost_usd == pytest.approx(1000 / 1e6 * 0.10 + 200 / 1e6 * 0.50)
    assert t.trace[0]["ok"] and t.prompt_version.startswith("triage_v2@")


@pytest.mark.anyio
async def test_claude_error_falls_back_to_rules_and_is_traced():
    calls: list = []
    s = replace(S, claude_enabled=True)
    async with claude_mock(GOOD, calls, status=500) as ch:
        t = await triage(Enquiry(name="A", message="teeth whitening price?"), s,
                         engine="anthropic:claude-haiku-5-5", claude_http=ch)
    assert t.engine == "rules (llm fallback)" and t.treatment == "Teeth whitening"
    assert t.trace[0]["ok"] is False and "HTTP 500" in t.trace[0]["error"]


@pytest.mark.anyio
async def test_router_easy_lead_stays_on_cheap_model():
    g: list = []
    c: list = []
    s = replace(S, gemini_api_key="k", claude_enabled=True)
    async with gemini_mock(GOOD, g) as gc, claude_mock(GOOD, c) as ch:
        t = await triage(Enquiry(name="A", message="Invisalign price?"), s, gc, engine="router", claude_http=ch)
    assert len(g) == 1 and len(c) == 0
    assert t.route == "primary" and t.engine.startswith("gemini")


@pytest.mark.anyio
async def test_router_escalates_red_flags_and_low_confidence():
    s = replace(S, gemini_api_key="k", claude_enabled=True, router_escalate_on_urgency=True)
    g: list = []
    c: list = []
    sure = {**GOOD, "treatment": "General consultation", "urgency": "high"}
    async with gemini_mock(sure, g) as gc, claude_mock(sure, c) as ch:
        t = await triage(Enquiry(name="A", message="My throat is closing up after the injection"), s, gc,
                         engine="router", claude_http=ch)
    assert len(c) == 1 and t.route.startswith("escalated") and "red flag: airway" in t.route
    assert t.urgency == "emergency" and t.red_flags == ["airway"]          # rules safety net still applies
    assert [x["step"] for x in t.trace] == ["primary", "escalate"]
    assert t.cost_usd == pytest.approx(sum(x["cost_usd"] for x in t.trace))

    g.clear(); c.clear()
    unsure = {**GOOD, "confidence": 40}
    async with gemini_mock(unsure, g) as gc, claude_mock(GOOD, c) as ch:
        t = await triage(Enquiry(name="A", message="aligners or veneers, not sure"), s, gc,
                         engine="router", claude_http=ch)
    assert len(c) == 1 and "confidence 40" in t.route


@pytest.mark.anyio
async def test_router_default_keeps_emergencies_on_primary_with_safety_net():
    g: list = []
    c: list = []
    s = replace(S, gemini_api_key="k", claude_enabled=True)
    sure = {**GOOD, "treatment": "General consultation", "urgency": "high"}
    async with gemini_mock(sure, g) as gc, claude_mock(sure, c) as ch:
        t = await triage(Enquiry(name="A", message="My throat is closing up after the injection"), s, gc,
                         engine="router", claude_http=ch)
    assert c == [] and t.route == "primary"
    assert t.urgency == "emergency" and "998" in t.reply_draft   # the safety net, not a second model


@pytest.mark.anyio
async def test_router_spam_never_reaches_a_model():
    g: list = []
    s = replace(S, gemini_api_key="k")
    async with gemini_mock(GOOD, g) as gc:
        t = await triage(Enquiry(name="A", message="We offer SEO services and backlinks for clinics"), s, gc,
                         engine="router")
    assert g == [] and t.is_spam and t.cost_usd == 0 and "spam short-circuit" in t.route


@pytest.mark.anyio
async def test_router_without_escalation_credentials_keeps_primary():
    g: list = []
    s = replace(S, gemini_api_key="k", claude_enabled=False)
    async with gemini_mock({**GOOD, "confidence": 30}, g) as gc:
        t = await triage(Enquiry(name="A", message="aligners?"), s, gc, engine="router")
    assert t.engine.startswith("gemini") and "not available" in t.route


@pytest.mark.anyio
async def test_trace_is_stored_with_the_lead(tmp_path):
    g: list = []
    s = replace(S, gemini_api_key="k")
    e = Enquiry(name="A", message="Invisalign price?")
    async with gemini_mock(GOOD, g) as gc:
        t = await triage(e, s, gc)
    store = Store(tmp_path / "t.db")
    lead = store.add_lead(e, t)
    calls = store.llm_calls(lead["id"])
    assert len(calls) == 1 and calls[0]["engine"].startswith("gemini") and calls[0]["ok"] == 1
    assert lead["prompt_version"].startswith("triage_v2@") and lead["route"] == "single"
    assert store.llm_usage()["by_engine"][0]["calls"] == 1


def test_old_database_is_migrated(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, ref TEXT, created_at TEXT)")
    con.commit(); con.close()
    Store(db).close()
    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(leads)")}
    assert {"confidence", "red_flags", "prompt_version", "route"} <= cols


@pytest.fixture
def anyio_backend():
    return "asyncio"
