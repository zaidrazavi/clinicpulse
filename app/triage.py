"""Lead triage: one entry point, several engines.

  rules              deterministic, free, offline (app/rules.py)
  gemini:<model>     one Gemini call
  anthropic:<model>  one Claude call (structured outputs)
  router             cheap model first; escalate to a stronger model on red flags, high urgency or low
                     confidence; obvious spam never reaches an LLM. Every call is recorded in `trace`.

Safety rails that apply no matter which engine runs:
  * contact details are redacted before anything is sent to the LLM;
  * the enquiry is treated as untrusted data (prompt-injection resistant prompt +
    strict schema validation of the model output);
  * a rule-based emergency check always runs and can only *raise* urgency;
  * replies are drafts for a human to send, never auto-sent.
"""
from __future__ import annotations

import logging
import time
from typing import Literal

import httpx
from pydantic import BaseModel, EmailStr, Field, field_validator

from .config import Settings
from . import llm, rules
from .redact import redact
from .rules import emergency_check, red_flags  # noqa: F401  (re-exported)

log = logging.getLogger("clinicpulse.triage")

Urgency = Literal["low", "medium", "high", "emergency"]
URGENCY_ORDER = ["low", "medium", "high", "emergency"]


class Enquiry(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=40)
    message: str = Field(min_length=3, max_length=3000)
    source: str = Field(default="website", max_length=60)

    @field_validator("name", "message", "source")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @property
    def first_name(self) -> str:
        return (self.name.split() or ["there"])[0].title()


class LLMTriage(BaseModel):
    """Exactly what we accept back from the model. Anything else is rejected."""
    treatment: str = Field(max_length=60)
    urgency: Urgency
    intent_score: int = Field(ge=0, le=100)
    is_spam: bool
    summary: str = Field(max_length=300)
    reply_draft: str = Field(max_length=1200)
    next_action: str = Field(max_length=160)
    language: str = Field(default="en", max_length=20)
    confidence: int = Field(default=80, ge=0, le=100)


_INTENT = ["book", "appointment", "available", "availability", "price", "cost", "how much",
           "when can", "slot", "this week", "consultation", "quote", "payment plan", "insurance"]
NEXT_ACTION = {"emergency": "Call the patient now", "high": "Call within 15 minutes",
               "medium": "Reply within 1 hour", "low": "Reply today"}


class Triage(LLMTriage):
    engine: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    red_flags: list[str] = Field(default_factory=list)
    prompt_version: str = ""
    route: str = ""
    trace: list[dict] = Field(default_factory=list)


# --------------------------------------------------------------------------- rules

def rule_triage(e: Enquiry, s: Settings) -> LLMTriage:
    text = e.message
    spam = rules.spam_signals(text) >= 1
    treatment = rules.pick_treatment(text, s.clinic.services)
    urgency: Urgency = rules.urgency_for(text)
    low = text.lower()
    intent = 25 + 12 * sum(1 for w in _INTENT if w in low) + (10 if e.phone else 0) + (5 if e.email else 0)
    intent += 10 if len(text) > 120 else 0
    intent += 10 if urgency in ("high", "emergency") else 0
    intent = 5 if spam else max(0, min(100, intent))

    if spam:
        summary = "Looks like a sales/spam message, not a patient."
        reply = ""
        action = "Ignore / mark as spam"
    else:
        topic = treatment if treatment != "Other" else "your enquiry"
        summary = f"Patient asking about {topic.lower()} ({urgency} urgency)."
        reply = (
            f"Hi {{first_name}}, thank you for contacting {s.clinic.name}. "
            f"We'd be happy to help with {topic.lower()}. "
            f"You can pick a time that suits you here: {s.clinic.booking_link} — "
            "or reply with your preferred day and we'll arrange it for you."
        )
        action = NEXT_ACTION[urgency]
    return LLMTriage(treatment=treatment, urgency=urgency, intent_score=intent, is_spam=spam,
                     summary=summary, reply_draft=reply, next_action=action,
                     language=rules.detect_language(text))


# --------------------------------------------------------------------------- public

def _finalise(t: LLMTriage, e: Enquiry, s: Settings, flags: list[str]) -> LLMTriage:
    data = t.model_dump()
    if data["treatment"] not in s.clinic.services:
        data["treatment"] = "Other"
    # Safety net: rules can raise urgency, never lower what the model said.
    if flags and not data["is_spam"]:
        data["urgency"] = "emergency"
        data["next_action"] = "Call the patient now"
        if "emergency" not in data["reply_draft"].lower():
            data["reply_draft"] = (
                "Hi {first_name}, from what you describe this may need urgent care. "
                "Please call your local emergency services (998 for ambulance in the UAE) or go to the "
                f"nearest emergency department now. Our team at {s.clinic.name} will also call you shortly."
            )
    data["reply_draft"] = data["reply_draft"].replace("{first_name}", e.first_name).replace("[name]", e.first_name)
    return LLMTriage(**data)


def default_engine(s: Settings) -> str:
    if s.triage_engine:
        return s.triage_engine
    return f"gemini:{s.gemini_model}" if s.gemini_api_key else "rules"


async def _llm_step(engine: str, step: str, e: Enquiry, s: Settings, client: httpx.AsyncClient,
                    trace: list[dict], claude_http) -> LLMTriage | None:
    """One model call, recorded in the trace whether it succeeds or not."""
    system = llm.render_prompt(s.prompt_version, s)
    user = f"<enquiry>\n{redact(e.message, [e.name])}\n</enquiry>"
    t0 = time.perf_counter()
    entry = {"step": step, "engine": engine, "prompt": llm.prompt_id(s.prompt_version),
             "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "ok": False, "error": None}
    try:
        res = await llm.call(engine, system, user, s, client, LLMTriage, claude_http)
        model = engine.partition(":")[2] or s.gemini_model
        entry.update(tokens_in=res.tokens_in, tokens_out=res.tokens_out, ok=True,
                     cost_usd=llm.cost_usd(model, res.tokens_in, res.tokens_out, s))
        return res.parsed
    except llm.LLMError as err:
        log.warning("%s", err)
        entry["error"] = str(err)[:240]
        return None
    finally:
        entry["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        trace.append(entry)


async def _route(e: Enquiry, s: Settings, client: httpx.AsyncClient, trace: list[dict], flags: list[str],
                 claude_http) -> tuple[LLMTriage, str, str]:
    msg = e.message
    if not flags and rules.spam_signals(msg) >= 1 and rules.pick_treatment(msg, s.clinic.services) == "Other":
        return rule_triage(e, s), "rules", "spam short-circuit (no LLM call)"

    primary = s.router_primary or (f"gemini:{s.gemini_model}" if s.gemini_api_key else "anthropic:claude-haiku-5-5")
    escalate = s.router_escalate
    ready_escalate = bool(escalate) and escalate != primary and llm.provider_ready(escalate, s)
    if not llm.provider_ready(primary, s):
        if not ready_escalate:
            return rule_triage(e, s), "rules (llm fallback)", "fallback: no model credentials"
        primary, ready_escalate = escalate, False

    first = await _llm_step(primary, "primary", e, s, client, trace, claude_http)
    reasons: list[str] = []
    if first is None:
        reasons.append("primary failed")
    else:
        # Off by default: the Dec 2026 bake-off showed escalating high/emergency leads to Sonnet cost 7x
        # Haiku with no held-out gain, and emergencies get the fixed safety script whichever model ran.
        if s.router_escalate_on_urgency:
            if flags:
                reasons.append("red flag: " + ", ".join(flags))
            if first.urgency in ("high", "emergency"):
                reasons.append(f"urgency {first.urgency}")
        if first.confidence < s.router_min_confidence:
            reasons.append(f"confidence {first.confidence}")
    if reasons and ready_escalate:
        second = await _llm_step(escalate, "escalate", e, s, client, trace, claude_http)
        if second is not None:
            return second, escalate, "escalated: " + "; ".join(reasons)
    if first is not None:
        note = f" (escalation wanted: {'; '.join(reasons)}; not available)" if reasons else ""
        return first, primary, "primary" + note
    return rule_triage(e, s), "rules (llm fallback)", "fallback: every model call failed"


async def triage(e: Enquiry, s: Settings, client: httpx.AsyncClient | None = None,
                 engine: str | None = None, *, claude_http=None) -> Triage:
    start = time.perf_counter()
    spec = engine or default_engine(s)
    flags = red_flags(e.message)
    trace: list[dict] = []
    own = client is None
    client = client or httpx.AsyncClient()
    try:
        if spec == "rules":
            result, used, route = rule_triage(e, s), "rules", "rules"
        elif spec == "router":
            result, used, route = await _route(e, s, client, trace, flags, claude_http)
        else:
            got = await _llm_step(spec, "single", e, s, client, trace, claude_http)
            if got is None:
                result, used, route = rule_triage(e, s), "rules (llm fallback)", "fallback: model call failed"
            else:
                result, used, route = got, spec, "single"
    finally:
        if own:
            await client.aclose()

    result = _finalise(result, e, s, flags)
    return Triage(**result.model_dump(), engine=used,
                  tokens_in=sum(c["tokens_in"] for c in trace), tokens_out=sum(c["tokens_out"] for c in trace),
                  cost_usd=round(sum(c["cost_usd"] for c in trace), 6),
                  latency_ms=int((time.perf_counter() - start) * 1000),
                  red_flags=flags, prompt_version=trace[0]["prompt"] if trace else "", route=route, trace=trace)
