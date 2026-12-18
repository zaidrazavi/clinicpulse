"""Follow-up agent: turns a triaged lead into a grounded reply draft for the team to review.

  template           deterministic, free: retrieves KB facts and calendar slots and fills a reply template
  anthropic:<model>  Claude tool-use loop (search_kb, check_availability) with a structured final answer

Either way, the draft goes through app/guardrails.py. Guardrails check the reply against what the tools
actually returned (not what the model says it used). A blocked model draft is kept for review, and the
deterministic template reply is offered instead. Emergencies never reach the agent: they get the fixed
emergency script. Nothing is sent automatically.
"""
from __future__ import annotations

import json
from datetime import datetime
import re
import time
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from . import guardrails, kb, llm, schedule
from .config import Settings
from .redact import redact

MAX_TURNS = 6
_BOOKING = re.compile(r"\b(book|appointment|slot|available|availability|when can|come in|this week|next week|"
                      r"tomorrow|today|saturday|sunday|monday|tuesday|wednesday|thursday|friday|asap|earliest)\b"
                      r"|موعد|حجز", re.IGNORECASE)


_PRICE_Q = re.compile(r"\b(?:price|prise|pric|cost|how mu?ch|cheap\w*|charges?|package|packages|offer|fee|aed|"
                      r"kitna|kharcha|prix|combien)\b|سعر|بكم|كم|сколько|стоит|цена", re.IGNORECASE)


class AgentAnswer(BaseModel):
    reply: str = Field(max_length=1500)
    citations: list[str] = Field(default_factory=list)
    offered_slots: list[str] = Field(default_factory=list)


@dataclass
class AgentDraft:
    reply: str
    engine: str
    citations: list[str] = field(default_factory=list)
    slots: list[str] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    blocked: bool = False
    blocked_draft: str | None = None
    tool_calls: list[dict] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: int = 0

    def as_dict(self) -> dict:
        return self.__dict__.copy()


TOOLS = [
    {"name": "search_kb",
     "description": "Search the clinic knowledge base (prices, payment plans, insurance, opening hours, location, "
                    "team, aftercare guidance, clinical policies). Returns the top matching sections with ids.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string", "description": "What to look up"}},
                      "required": ["query"], "additionalProperties": False}},
    {"name": "check_availability",
     "description": "Free appointment slots in the clinic calendar (Dubai time).",
     "input_schema": {"type": "object", "properties": {
         "days_ahead": {"type": "integer", "description": "How many days ahead to look, 1-14"},
         "part_of_day": {"type": "string", "enum": ["any", "morning", "afternoon", "evening"]}},
         "required": ["days_ahead", "part_of_day"], "additionalProperties": False}},
]


def _first_name(name: str) -> str:
    return (name.split() or ["there"])[0].title()


def emergency_reply(lead: dict, s: Settings) -> str:
    return (f"Hi {_first_name(lead['name'])}, from what you describe this may need urgent care. Please call 998 "
            "(ambulance) or go to the nearest emergency department now. Our team at "
            f"{s.clinic.name} will also call you shortly.")


class _Tools:
    """Runs tool calls and remembers exactly what they returned — the guardrails' source of truth."""

    def __init__(self):
        self.evidence: dict[str, str] = {}
        self.slots: list[str] = []
        self.calls: list[dict] = []
        self.used: list[str] = []  # chunk ids the template reply actually quotes
        self.now: str | None = None  # the "now" the calendar tool returned, e.g. "Fri 18 Dec 21:30"

    def facts(self) -> list[str]:
        """Everything the tools returned that a reply may state: KB sections and the calendar's current date."""
        return list(self.evidence.values()) + ([f"Now: {self.now}"] if self.now else [])

    def run(self, name: str, args: dict) -> str:
        if name == "search_kb":
            hits = kb.search(str(args.get("query", ""))[:300], k=3)
            for h in hits:
                self.evidence[h.chunk.id] = f"{h.chunk.title}. {h.chunk.text}"
            out = [{"id": h.chunk.id, "title": h.chunk.title, "text": h.chunk.text} for h in hits]
            self.calls.append({"tool": name, "input": args, "result_ids": [h.chunk.id for h in hits]})
            return json.dumps(out or [{"note": "no matching section"}], ensure_ascii=False)
        if name == "check_availability":
            days = args.get("days_ahead", 7)
            slots = schedule.free_slots(days if isinstance(days, int) else 7, str(args.get("part_of_day", "any")))
            self.slots.extend(x for x in slots if x not in self.slots)
            self.now = schedule.fmt(datetime.now(schedule.DUBAI))
            self.calls.append({"tool": name, "input": args, "result": slots, "now": self.now})
            return json.dumps({"timezone": "Asia/Dubai", "now": self.now, "free_slots": slots})
        self.calls.append({"tool": name, "input": args, "error": "unknown tool"})
        return json.dumps({"error": f"unknown tool {name}"})


def _price_chunk(treatment: str) -> str | None:
    hits = kb.search(f"{treatment} price", k=1) if treatment and treatment != "Other" else []
    return hits[0].chunk.id if hits and hits[0].chunk.id.startswith("prices#") else None


def _template(lead: dict, s: Settings, tools: _Tools) -> str:
    msg, treatment = lead["message"], lead.get("treatment") or ""
    tools.run("search_kb", {"query": msg})
    if treatment and treatment != "Other":
        tools.run("search_kb", {"query": f"{treatment} price"})
    wants_slot = bool(_BOOKING.search(msg)) or int(lead.get("intent_score") or 0) >= 60
    if wants_slot:
        tools.run("check_availability", {"days_ahead": 7, "part_of_day": "any"})

    lines = [f"Hi {_first_name(lead['name'])}, thank you for contacting {s.clinic.name}."]
    asks_price = bool(_PRICE_Q.search(msg))
    own_price = _price_chunk(treatment)
    retrieved = list(tools.evidence)
    prices = [c for c in retrieved if c.startswith("prices#")]
    # At most one price section: the patient's own treatment, else the best price hit. Then other facts.
    order = ([own_price] if own_price in prices else prices[:1]) if asks_price else []
    order += [c for c in retrieved if not c.startswith("prices#")]
    facts = []
    for cid in order:
        chunk = kb.get(cid)
        if chunk:
            first = re.split(r"(?<=[.!?])\s", chunk.text)[0]
            if first not in facts and len(facts) < 2:
                facts.append(first)
                tools.used.append(cid)
    lines += facts
    if tools.slots:
        lines.append("We currently have these times free: " + "; ".join(tools.slots[:3]) + ".")
    lines.append(f"You can book here: {s.clinic.booking_link} — or just reply and we'll arrange it for you.")
    return " ".join(lines)


_SLOT_REF = re.compile(r"\b(?:slots?|times?|appointments?|availability)\b[^.\n]{0,40}\b(?:below|listed|following)\b"
                       r"|ci-dessous|أدناه|التالية|नीचे", re.IGNORECASE)


def _ensure_slots(reply: str, offered: list[str], tools: _Tools) -> str:
    """If the agent checked the calendar but the reply names none of the free times, add them.

    Haiku sometimes put slots only in the structured `offered_slots` field and wrote "the free slots are
    listed below" with nothing below (3 urgent dental-pain replies in the Dec 2026 run). Only slots the
    calendar really returned are added: the model's picks if they are real, else the first three.
    Only when the reply was meant to carry slots: the model put real ones in `offered_slots`, or the reply
    says they are "below"/"listed". An aftercare answer that merely checked the calendar is left alone
    (run 3 appended slots to "is sensitivity after whitening normal?").
    """
    if not tools.slots or any(s.split()[-1] in reply for s in tools.slots):
        return reply
    real = [x for x in offered if x in tools.slots]
    if not real and not _SLOT_REF.search(reply):
        return reply
    return reply.rstrip() + "\nFree times: " + "; ".join((real or tools.slots[:3])[:3]) + "."


async def _claude_loop(lead: dict, s: Settings, model: str, tools: _Tools, http_client=None) -> tuple[AgentAnswer, dict]:
    import anthropic

    client = llm._claude_client(s, http_client)
    system = llm.render_prompt("agent_v2", s)
    user = (f"Triage: treatment={lead.get('treatment')}, urgency={lead.get('urgency')}, "
            f"language={lead.get('language')}.\n<enquiry>\n{redact(lead['message'], [lead['name']])}\n</enquiry>")
    messages: list[dict] = [{"role": "user", "content": user}]
    usage = {"tokens_in": 0, "tokens_out": 0}
    schema = {"type": "object", "additionalProperties": False, "required": ["reply", "citations", "offered_slots"],
              "properties": {"reply": {"type": "string"}, "citations": {"type": "array", "items": {"type": "string"}},
                             "offered_slots": {"type": "array", "items": {"type": "string"}}}}
    for turn in range(MAX_TURNS):
        # Last turn: tools off, so the model must answer from what it has already retrieved instead of
        # searching again. (The Dec 2026 sample hit the turn limit on 5/20 leads before this.)
        extra = {"tool_choice": {"type": "none"}} if turn == MAX_TURNS - 1 else {}
        try:
            resp = await client.messages.create(
                model=model, max_tokens=4096, system=system, tools=TOOLS, messages=messages,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}}, **extra)
        except anthropic.APIStatusError as err:
            raise llm.LLMError(f"anthropic:{model} HTTP {err.status_code}: {str(err.message)[:160]}") from err
        except anthropic.APIConnectionError as err:
            raise llm.LLMError(f"anthropic:{model} connection error") from err
        except anthropic.AnthropicError as err:  # e.g. an expired sign-in: fall back to the template
            raise llm.LLMError(f"anthropic:{model} {type(err).__name__}: {str(err)[:160]}") from err
        usage["tokens_in"] += resp.usage.input_tokens
        usage["tokens_out"] += resp.usage.output_tokens
        if resp.stop_reason == "refusal":
            raise llm.LLMError(f"anthropic:{model} refused")
        if resp.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": resp.content})
            results = [{"type": "tool_result", "tool_use_id": b.id, "content": tools.run(b.name, dict(b.input))}
                       for b in resp.content if b.type == "tool_use"]
            messages.append({"role": "user", "content": results})
            continue
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return AgentAnswer.model_validate_json(text), usage
        except ValueError as err:
            raise llm.LLMError(f"anthropic:{model} final answer invalid: {str(err)[:120]}") from err
    raise llm.LLMError(f"anthropic:{model} did not finish within {MAX_TURNS} turns")


def default_agent_engine(s: Settings) -> str:
    if s.agent_engine:
        return s.agent_engine
    # Haiku 5.5: 147/148 golden leads pass the guardrails at ~$0.63 per 1k drafts (Dec 2026). Sonnet costs ~34x
    # more and was only smoke-tested on 13 leads. Set AGENT_ENGINE to override.
    return "anthropic:claude-haiku-5-5" if s.claude_enabled else "template"


async def draft_followup(lead: dict, s: Settings, engine: str | None = None, *, claude_http=None) -> AgentDraft:
    start = time.perf_counter()
    if lead.get("is_spam"):
        raise ValueError("spam leads get no follow-up")
    spec = engine or default_agent_engine(s)
    if lead.get("urgency") == "emergency":
        reply = emergency_reply(lead, s)
        checks = guardrails.check_reply(reply, evidence=[], offered_slots=[], urgency="emergency")
        return AgentDraft(reply=reply, engine="policy: emergency script", checks=[c.as_dict() for c in checks],
                          latency_ms=int((time.perf_counter() - start) * 1000))

    tools = _Tools()
    trace: list[dict] = []
    model_draft: AgentAnswer | None = None
    used = "template"
    if spec.startswith("anthropic:"):
        model = spec.partition(":")[2]
        t0 = time.perf_counter()
        entry = {"step": "agent", "engine": spec, "prompt": llm.prompt_id("agent_v2"), "tokens_in": 0,
                 "tokens_out": 0, "cost_usd": 0.0, "ok": False, "error": None}
        try:
            model_draft, usage = await _claude_loop(lead, s, model, tools, claude_http)
            entry.update(ok=True, **usage, cost_usd=llm.cost_usd(model, usage["tokens_in"], usage["tokens_out"], s))
            used = spec
        except llm.LLMError as err:
            entry["error"] = str(err)[:240]
        entry["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        trace.append(entry)

    first = _first_name(lead["name"])
    blocked_draft = None
    if model_draft is not None:
        reply = _ensure_slots(model_draft.reply.replace("{first_name}", first), model_draft.offered_slots, tools)
        checks = guardrails.check_reply(reply, evidence=tools.facts(), offered_slots=tools.slots,
                                        urgency=lead.get("urgency", "low"))
        if not guardrails.passed(checks):
            blocked_draft, model_checks = reply, checks
            reply = _template(lead, s, tools)
            checks = model_checks  # show why the model draft was blocked
        citations = [c for c in model_draft.citations if c in tools.evidence]
    else:
        reply = _template(lead, s, tools)
        checks = guardrails.check_reply(reply, evidence=tools.facts(), offered_slots=tools.slots,
                                        urgency=lead.get("urgency", "low"))
        citations = tools.used
    return AgentDraft(reply=reply, engine=used if blocked_draft is None else f"template (blocked {used} draft)",
                      citations=citations, slots=tools.slots[:3], checks=[c.as_dict() for c in checks],
                      blocked=blocked_draft is not None, blocked_draft=blocked_draft, tool_calls=tools.calls,
                      trace=trace, cost_usd=round(sum(t["cost_usd"] for t in trace), 6),
                      latency_ms=int((time.perf_counter() - start) * 1000))
