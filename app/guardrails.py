"""Deterministic checks every AI-written patient reply must pass before a human even sees "ready to send".

They check facts against what the agent actually retrieved / was offered by tools — never against what
the model *claims* it retrieved. A failed check blocks the draft (the team sees why) and the safe template
reply is offered instead. Nothing is ever sent automatically: there is no send endpoint.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# A number may group thousands with commas (1,200) or, as in French, with spaces (1 200 / 1\u202f200).
_NUM = r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d[\d,]*)(?:\.\d+)?"
_MONEY = re.compile(rf"(?:AED|Dhs?\.?|USD|\$|درهم)\s?{_NUM}|{_NUM}\s?(?:AED|dirhams?|درهم)", re.IGNORECASE)
_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
# Full day names (Friday, Fridays) always; short forms only before a date ("Sat 19"), so that "wedding",
# "monthly", "friend" and "avoid the sun" are not read as days.
_DAY = re.compile(r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|"
                  r"(?:mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\.?(?=\s+\d))\b", re.IGNORECASE)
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
# "We have no free slot next Tuesday" mentions a day without offering it. The negation must be in the same
# clause, so "we don't have Monday, but Tuesday 10:00 is free" still has Tuesday checked.
_SLOT_NEGATION = re.compile(r"\b(?:no|not|don't|cannot|can't|isn't|aren't|unavailable|fully booked)\b"
                            r"(?:(?!\bbut\b)[^.,;:!?\n]){0,30}$", re.IGNORECASE)
# 998 is the UAE ambulance number; 999 is the police and 911/112 are not UAE numbers. A wrong number in an
# urgent reply can delay care (one Claude Haiku reply said "call 999" in the Dec 2026 run).
_WRONG_EMERGENCY = re.compile(r"(?<![\d,.])(?:911|999|112)(?![\d,.])")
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
    def negated(m: re.Match) -> bool:
        return bool(_SLOT_NEGATION.search(reply[max(0, m.start() - 60):m.start()]))

    bad_times = [m.group(0) for m in _TIME.finditer(reply)
                 if m.group(0) not in slot_text and m.group(0) not in ev_text and not negated(m)]
    known_days = {s[:3] for s in slot_text.split()} | {d.lower()[:3] for d in _DAY.findall(ev)}
    bad_days = [m.group(0) for m in _DAY.finditer(reply) if m.group(0).lower()[:3] not in known_days and not negated(m)]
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

    money = [m.span() for m in _MONEY.finditer(reply)]
    wrong = [m.group(0) for m in _WRONG_EMERGENCY.finditer(reply)
             if not any(a <= m.start() < b for a, b in money)]
    checks.append(Check("emergency_number", not wrong,
                        f"wrong emergency number {', '.join(wrong)} (UAE ambulance is 998)" if wrong else ""))

    if urgency == "emergency":
        ok = "998" in reply or "emergency" in reply.lower() or "طوارئ" in reply
        checks.append(Check("emergency_script", ok, "" if ok else "emergency lead without emergency instructions"))

    checks.append(Check("length", 20 <= len(reply) <= 1500, f"{len(reply)} characters"))
    return checks


def passed(checks: list[Check]) -> bool:
    return all(c.ok for c in checks)
