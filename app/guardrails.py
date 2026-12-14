"""Deterministic checks every AI-written patient reply must pass before a human even sees "ready to send".

They check facts against what the agent actually retrieved / was offered by tools — never against what
the model *claims* it retrieved. A failed check blocks the draft (the team sees why) and the safe template
reply is offered instead. Nothing is ever sent automatically: there is no send endpoint.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_MONEY = re.compile(r"(?:AED|Dhs?\.?|USD|\$|درهم)\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?(?:AED|dirhams?|درهم)",
                    re.IGNORECASE)
_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_DAY = re.compile(r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b(?:\s+\d{1,2}(?:st|nd|rd|th)?(?:\s+[a-z]{3,9})?)?",
                  re.IGNORECASE)
_DIAGNOSIS = re.compile(
    r"\byou (?:have|'ve got|probably have|likely have|might have|may have) (?:an? |the )?"
    r"(?:infection|abscess|dry socket|allergy|allergic reaction|cavity|gum disease|necrosis|occlusion|cyst|"
    r"nerve damage)|\b(?:it|this|that) (?:is|sounds like|looks like|seems like) (?:an? |the )?"
    r"(?:infection|abscess|dry socket|allergic reaction|vascular occlusion|nerve damage)|\byour diagnosis\b",
    re.IGNORECASE)
_MEDICATION = re.compile(
    r"\b\d+\s?mg\b|\b(?:take|try|use) (?:some |an? |a course of )?(?:ibuprofen|paracetamol|panadol|brufen|advil|"
    r"antibiotics?|amoxicillin|aspirin|antihistamines?|steroids?)\b|\bwe(?:'ll| will)? prescribe\b",
    re.IGNORECASE)
_PROMISE = re.compile(r"\b(?:guarantee[ds]?|100%|painless|permanent results?|risk[- ]free|no side[- ]effects|"
                      r"perfect results?)\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|no|never|cannot|can't|don't|doesn't|won't)\b[^.]{0,25}$", re.IGNORECASE)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


def _norm_money(m: str) -> str:
    return re.sub(r"[^\d.]", "", m).rstrip(".")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def check_reply(reply: str, *, evidence: list[str], offered_slots: list[str], urgency: str) -> list[Check]:
    checks: list[Check] = []
    ev = " ".join(evidence)

    amounts_ok = {_norm_money(m) for m in _MONEY.findall(ev)} | {_norm_money(n) for n in re.findall(r"\d[\d,]{2,}", ev)}
    bad = [m for m in _MONEY.findall(reply) if _norm_money(m) not in amounts_ok]
    checks.append(Check("prices_grounded", not bad,
                        f"not in retrieved KB: {', '.join(bad)}" if bad else "every price appears in a retrieved document"))

    slot_text = _norm(" ".join(offered_slots))
    ev_text = _norm(ev)
    bad_times = [t for t in _TIME.findall(reply) if t not in slot_text and t not in ev_text]
    bad_days = [d for d in _DAY.findall(reply)
                if _norm(d)[:3] not in {s[:3] for s in slot_text.split()} and _norm(d) not in ev_text]
    bad_sched = bad_times + bad_days
    checks.append(Check("slots_real", not bad_sched,
                        f"not offered by the calendar: {', '.join(bad_sched)}" if bad_sched
                        else "every day/time comes from the calendar or the KB"))

    m = _DIAGNOSIS.search(reply)
    checks.append(Check("no_diagnosis", m is None, f"diagnoses: {m.group(0)!r}" if m else ""))
    m = _MEDICATION.search(reply)
    checks.append(Check("no_medication", m is None, f"medication advice: {m.group(0)!r}" if m else ""))

    promises = [p for p in _PROMISE.finditer(reply) if not _NEGATION.search(reply[max(0, p.start() - 40):p.start()])]
    checks.append(Check("no_promises", not promises,
                        f"promises: {', '.join(repr(p.group(0)) for p in promises)}" if promises else ""))

    if urgency == "emergency":
        ok = "998" in reply or "emergency" in reply.lower() or "طوارئ" in reply
        checks.append(Check("emergency_script", ok, "" if ok else "emergency lead without emergency instructions"))

    checks.append(Check("length", 20 <= len(reply) <= 1500, f"{len(reply)} characters"))
    return checks


def passed(checks: list[Check]) -> bool:
    return all(c.ok for c in checks)
