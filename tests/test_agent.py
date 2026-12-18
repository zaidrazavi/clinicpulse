"""Follow-up agent: KB retrieval, calendar, guardrails and the Claude tool-use loop (mocked, no network)."""
import asyncio
import json
from dataclasses import replace

import httpx2
import pytest

from app import guardrails, kb, schedule
from app.agent import draft_followup
from app.config import Settings

S = Settings()
LEAD = {"name": "Sara Khan", "message": "How much is Invisalign? Can I come in next week?",
        "treatment": "Invisalign / aligners", "urgency": "low", "intent_score": 70, "is_spam": False,
        "language": "en"}


def run(coro):
    return asyncio.run(coro)


def test_kb_chunks_and_search():
    ids = [c.id for c in kb.load_chunks()]
    assert len(ids) == len(set(ids)) >= 20
    assert kb.search("how much for invisalign")[0].chunk.id == "prices#invisalign-and-aligners-price"


def test_calendar_is_deterministic_and_respects_friday_hours():
    from datetime import datetime
    fri = datetime(2026, 12, 18, 8, 0, tzinfo=schedule.DUBAI)
    slots = schedule.free_slots(days_ahead=1, now=fri, limit=20)
    assert slots == schedule.free_slots(days_ahead=1, now=fri, limit=20)
    assert all(int(x.split()[-1][:2]) >= 14 for x in slots if x.startswith("Fri"))


def test_guardrails_block_ungrounded_and_unsafe_replies():
    c = {x.name: x for x in guardrails.check_reply(
        "Hi Sara, aligners are AED 5,000 and we guarantee painless results. Take 400mg ibuprofen. "
        "See you Wed 17 Dec 10:00. You have an infection.",
        evidence=["Clear aligner treatment ranges from AED 9,000 to AED 18,000."],
        offered_slots=["Tue 16 Dec 11:00"], urgency="low")}
    assert not c["prices_grounded"].ok and "AED 5,000" in c["prices_grounded"].detail
    assert not c["slots_real"].ok and not c["no_promises"].ok
    assert not c["no_medication"].ok and not c["no_diagnosis"].ok


def test_guardrails_allow_negated_promises_and_grounded_facts():
    checks = guardrails.check_reply(
        "Hi Sara, clear aligners range from AED 9,000 to AED 18,000. Results vary and we can't guarantee "
        "specific outcomes. Tue 16 Dec 11:00 is free.",
        evidence=["Clear aligner treatment ranges from AED 9,000 to AED 18,000."],
        offered_slots=["Tue 16 Dec 11:00"], urgency="low")
    assert guardrails.passed(checks), [c for c in checks if not c.ok]


def test_template_agent_is_grounded():
    d = run(draft_followup(LEAD, S, "template"))
    assert d.engine == "template" and guardrails.passed([guardrails.Check(**c) for c in d.checks])
    assert "AED 9,000" in d.reply and d.slots and d.slots[0] in d.reply
    assert "prices#invisalign-and-aligners-price" in d.citations


def test_emergency_never_reaches_the_agent():
    d = run(draft_followup({**LEAD, "urgency": "emergency"}, S, "anthropic:claude-sonnet-5-5"))
    assert d.engine.startswith("policy") and "998" in d.reply and d.trace == []


def test_spam_is_refused():
    with pytest.raises(ValueError):
        run(draft_followup({**LEAD, "is_spam": True}, S))


def _claude(final_reply: str, calls: list):
    """Scripted Claude: search_kb -> check_availability -> final JSON answer."""
    def msg(content, stop):
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant",
                                          "model": "claude-sonnet-5-5", "content": content, "stop_reason": stop,
                                          "stop_sequence": None, "usage": {"input_tokens": 900, "output_tokens": 120}})

    def handler(req: httpx2.Request):
        body = json.loads(req.content)
        calls.append(body)
        n = len(calls)
        if n == 1:
            return msg([{"type": "tool_use", "id": "t1", "name": "search_kb",
                         "input": {"query": "invisalign price"}}], "tool_use")
        if n == 2:
            return msg([{"type": "tool_use", "id": "t2", "name": "check_availability",
                         "input": {"days_ahead": 7, "part_of_day": "any"}}], "tool_use")
        slots = json.loads(body["messages"][-1]["content"][0]["content"])["free_slots"]
        reply = final_reply.replace("<SLOT>", slots[0])
        return msg([{"type": "text", "text": json.dumps({"reply": reply, "offered_slots": [slots[0]],
                                                          "citations": ["prices#invisalign-and-aligners-price"]})}],
                   "end_turn")
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def test_claude_agent_tool_loop_grounded_reply_passes():
    calls: list = []
    s = replace(S, claude_enabled=True)

    async def go():
        async with _claude("Hi {first_name}, clear aligners range from AED 9,000 to AED 18,000. "
                           "<SLOT> is free — book at https://example.com/book", calls) as http:
            return await draft_followup(LEAD, s, "anthropic:claude-sonnet-5-5", claude_http=http)
    d = run(go())
    assert len(calls) == 3 and d.engine == "anthropic:claude-sonnet-5-5" and not d.blocked
    assert d.reply.startswith("Hi Sara,") and [t["tool"] for t in d.tool_calls] == ["search_kb", "check_availability"]
    assert calls[0]["tools"][0]["name"] == "search_kb" and calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert calls[2]["messages"][1]["role"] == "assistant"  # tool_use turn echoed back before results
    assert "Sara" not in json.dumps(calls[0]["messages"])   # name redacted from the model input
    assert d.cost_usd == pytest.approx(3 * (900 / 1e6 * 2 + 120 / 1e6 * 10))


def test_claude_agent_last_turn_forces_an_answer():
    """A model that keeps searching gets its tools switched off on the final turn, then must answer."""
    from app.agent import MAX_TURNS
    calls: list = []

    def handler(req: httpx2.Request):
        body = json.loads(req.content)
        calls.append(body)
        if body.get("tool_choice", {}).get("type") != "none":
            content, stop = [{"type": "tool_use", "id": f"t{len(calls)}", "name": "search_kb",
                              "input": {"query": "invisalign price"}}], "tool_use"
        else:
            content, stop = [{"type": "text", "text": json.dumps({
                "reply": "Hi {first_name}, clear aligners range from AED 9,000 to AED 18,000.",
                "offered_slots": [], "citations": ["prices#invisalign-and-aligners-price"]})}], "end_turn"
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant",
                                          "model": "claude-sonnet-5-5", "content": content, "stop_reason": stop,
                                          "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}})

    async def go():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
            return await draft_followup(LEAD, replace(S, claude_enabled=True), "anthropic:claude-sonnet-5-5",
                                        claude_http=http)
    d = run(go())
    assert len(calls) == MAX_TURNS and d.engine == "anthropic:claude-sonnet-5-5" and not d.blocked
    assert all("tool_choice" not in c for c in calls[:-1]) and calls[-1]["tool_choice"] == {"type": "none"}


def test_claude_agent_hallucinated_price_is_blocked():
    calls: list = []
    s = replace(S, claude_enabled=True)

    async def go():
        async with _claude("Hi {first_name}, aligners are only AED 4,999 this month! <SLOT> is free.", calls) as http:
            return await draft_followup(LEAD, s, "anthropic:claude-sonnet-5-5", claude_http=http)
    d = run(go())
    assert d.blocked and "AED 4,999" in d.blocked_draft and "AED 4,999" not in d.reply
    assert d.engine.startswith("template (blocked")
    assert any(c["name"] == "prices_grounded" and not c["ok"] for c in d.checks)


def test_claude_agent_credential_failure_falls_back_to_template():
    """An expired sign-in raises a plain AnthropicError (not an HTTP error); it must fall back, not crash."""
    import anthropic

    class Expired(anthropic.AnthropicError):
        pass

    def handler(req):
        raise Expired("user_oauth refresh failed")

    async def go():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
            return await draft_followup(LEAD, replace(S, claude_enabled=True), "anthropic:claude-sonnet-5-5",
                                        claude_http=http)
    d = run(go())
    assert d.engine == "template" and "Expired" in d.trace[0]["error"]


def test_slots_missing_from_reply_are_added():
    from app.agent import _ensure_slots, _Tools
    t = _Tools()
    t.slots = ["Sat 19 Dec 12:00", "Sat 19 Dec 16:00", "Sun 20 Dec 13:00", "Sun 20 Dec 18:00"]
    out = _ensure_slots("Hi Sam, our free slots are listed below.", ["Sun 20 Dec 13:00", "Fake 1 Jan 09:00"], t)
    assert out.endswith("Free times: Sun 20 Dec 13:00.")              # model's real pick only
    out = _ensure_slots("Hi Sam, the free slots are below.", [], t)
    assert "Sat 19 Dec 12:00; Sat 19 Dec 16:00; Sun 20 Dec 13:00" in out  # first three real ones
    kept = "Hi Sam, Saturday 19 December at 16:00 is free."
    assert _ensure_slots(kept, [], t) == kept                           # already names a slot time
    aftercare = "Hi Sam, sensitivity for 24 to 48 hours is common after whitening. Book here: https://x/book"
    assert _ensure_slots(aftercare, [], t) == aftercare                 # calendar checked, no slots meant
    no_cal = _Tools()
    assert _ensure_slots("Hi Sam, see you soon.", [], no_cal) == "Hi Sam, see you soon."


def test_guardrail_wrong_emergency_number_blocked_but_prices_are_not():
    bad = guardrails.check_reply("Hi Sam, if it gets worse call 999 straight away.", evidence=[], offered_slots=[],
                                 urgency="high")
    assert any(c.name == "emergency_number" and not c.ok for c in bad)
    ok = guardrails.check_reply("Hi Sam, the kit is AED 999. If you can't breathe, call 998.",
                                evidence=["Kit. AED 999."], offered_slots=[], urgency="low")
    assert guardrails.passed(ok)


def test_calendar_tool_reports_now():
    from app.agent import _Tools
    out = json.loads(_Tools().run("check_availability", {"days_ahead": 3, "part_of_day": "any"}))
    assert out["now"] and out["timezone"] == "Asia/Dubai"


def test_guardrail_accepts_todays_date_from_the_calendar():
    """'No slot today (Fri 18 Dec); tomorrow Sat 19 Dec 12:00' names today's date, which the calendar returned."""
    reply = "Hi Sam, today is Fri 18 Dec and we are full. Tomorrow, Sat 19 Dec 12:00 is free."
    without = guardrails.check_reply(reply, evidence=[], offered_slots=["Sat 19 Dec 12:00"], urgency="low")
    assert not guardrails.passed(without)
    with_now = guardrails.check_reply(reply, evidence=["Now: Fri 18 Dec 21:30"], offered_slots=["Sat 19 Dec 12:00"],
                                      urgency="low")
    assert guardrails.passed(with_now)
