import json
from dataclasses import replace

import httpx
import pytest

from app.config import Settings
from app.redact import redact
from app.triage import Enquiry, rule_triage, triage
from app.webhooks import parse_payload

S = Settings()


# ---------------------------------------------------------------- redaction
def test_redact_strips_contacts_and_name():
    out = redact("I'm Sara Khan, call +971 50 123 4567 or sara@x.com, see https://x.com/a", ["Sara Khan"])
    assert "+971" not in out and "sara@x.com" not in out and "Sara" not in out and "Khan" not in out
    assert "[phone]" in out and "[email]" in out and "[link]" in out and "[name]" in out


def test_redact_keeps_short_numbers():
    assert redact("I need 2 implants, budget 3000") == "I need 2 implants, budget 3000"


# ---------------------------------------------------------------- rules engine
def test_rules_hot_implant_lead():
    e = Enquiry(name="Sara", phone="+971500000000",
                message="How much are dental implants? I want to book an appointment this week.")
    t = rule_triage(e, S)
    assert t.treatment == "Dental implants" and t.intent_score >= 70 and not t.is_spam


def test_rules_spam():
    e = Enquiry(name="Agency", message="We offer SEO services and backlinks, click here https://a.co https://b.co")
    t = rule_triage(e, S)
    assert t.is_spam and t.reply_draft == "" and t.intent_score <= 10


@pytest.mark.anyio
async def test_emergency_always_escalated_and_name_filled():
    e = Enquiry(name="omar haddad", message="My throat swelling after filler and difficulty breathing")
    t = await triage(e, S)
    assert t.urgency == "emergency" and "998" in t.reply_draft and t.reply_draft.startswith("Hi Omar")
    assert t.engine == "rules"


# ---------------------------------------------------------------- gemini path (mocked)
def _gemini_transport(payload: dict | str, status: int = 200, seen: list | None = None):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append(json.loads(req.content))
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return httpx.Response(status, json={
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 120}})
    return httpx.MockTransport(handler)


GOOD = {"treatment": "Invisalign / aligners", "urgency": "low", "intent_score": 82, "is_spam": False,
        "summary": "Adult asking about aligner price.", "reply_draft": "Hi {first_name}, thanks for asking!",
        "next_action": "Reply within 1 hour", "language": "en"}


@pytest.mark.anyio
async def test_gemini_success_redacts_and_costs():
    seen: list = []
    s = replace(S, gemini_api_key="test-key")
    e = Enquiry(name="Priya Nair", phone="+971 50 111 2222", message="Priya here, Invisalign price? call +971 50 111 2222")
    async with httpx.AsyncClient(transport=_gemini_transport(GOOD, seen=seen)) as c:
        t = await triage(e, s, c)
    sent = seen[0]["contents"][0]["parts"][0]["text"]
    assert "Priya" not in sent and "111 2222" not in sent  # PII never reaches the LLM
    assert t.engine.startswith("gemini") and t.intent_score == 82
    assert t.reply_draft == "Hi Priya, thanks for asking!"
    assert t.cost_usd == pytest.approx(400 / 1e6 * 0.30 + 120 / 1e6 * 2.50)


@pytest.mark.anyio
async def test_gemini_bad_output_falls_back_to_rules():
    s = replace(S, gemini_api_key="test-key")
    bad = {**GOOD, "urgency": "whenever", "intent_score": 900}
    async with httpx.AsyncClient(transport=_gemini_transport(bad)) as c:
        t = await triage(Enquiry(name="A", message="teeth whitening price?"), s, c)
    assert t.engine == "rules (llm fallback)" and t.treatment == "Teeth whitening"


@pytest.mark.anyio
async def test_gemini_truncated_json_is_retried_and_thinking_tokens_billed():
    calls = []

    def handler(req: httpx.Request):
        calls.append(json.loads(req.content))
        if len(calls) == 1:  # first answer cut off mid-JSON (thinking used the token budget)
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"treatment": "Invis'}]},
                                                             "finishReason": "MAX_TOKENS"}]})
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "plan", "thought": True}, {"text": json.dumps(GOOD)}]}}],
            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 120, "thoughtsTokenCount": 80}})

    s = replace(S, gemini_api_key="test-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        t = await triage(Enquiry(name="Priya", message="Invisalign price?"), s, c)
    assert len(calls) == 2 and t.engine.startswith("gemini") and t.intent_score == 82
    assert calls[0]["generationConfig"]["maxOutputTokens"] >= 2048
    assert t.cost_usd == pytest.approx(400 / 1e6 * 0.30 + 200 / 1e6 * 2.50)


@pytest.mark.anyio
async def test_gemini_unknown_treatment_clamped():
    s = replace(S, gemini_api_key="test-key")
    async with httpx.AsyncClient(transport=_gemini_transport({**GOOD, "treatment": "Hair transplant"})) as c:
        t = await triage(Enquiry(name="A", message="hair transplant?"), s, c)
    assert t.treatment == "Other"


# ---------------------------------------------------------------- webhook parsing
def test_parse_typeform():
    p = {"form_response": {
        "definition": {"fields": [{"id": "f1", "title": "What's your name?"}, {"id": "f2", "title": "How can we help?"}]},
        "answers": [
            {"type": "text", "text": "Sara", "field": {"id": "f1"}},
            {"type": "email", "email": "s@x.com", "field": {"id": "f3"}},
            {"type": "text", "text": "Need implants", "field": {"id": "f2"}},
        ]}}
    out = parse_payload(p)
    assert out == {"source": "typeform", "name": "Sara", "email": "s@x.com", "message": "Need implants"}


def test_parse_tally_and_generic():
    t = parse_payload({"data": {"fields": [{"label": "Full name", "value": "Ali"},
                                            {"label": "Your enquiry", "value": "Botox?"},
                                            {"label": "Budget", "value": "500"}]}})
    assert t["name"] == "Ali" and t["message"].startswith("Botox?") and "Budget: 500" in t["message"]
    g = parse_payload({"name": "Z", "message": "hi there", "source": "zapier"})
    assert g == {"source": "zapier", "name": "Z", "message": "hi there"}
    with pytest.raises(ValueError):
        parse_payload({"name": "no message"})


@pytest.fixture
def anyio_backend():
    return "asyncio"
