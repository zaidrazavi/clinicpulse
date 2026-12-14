"""Deterministic triage: the free fallback engine *and* the safety net under every LLM call.

The emergency red flags are grouped by clinical category (airway, vascular occlusion, bleeding,
spreading infection, self-harm, overdose, collapse) so that every escalation can say *why* it fired.
They run on the raw enquiry after any model, and can only raise urgency, never lower it.

Patterns were written from the rubric's emergency definitions and tuned against evals/golden.jsonl.
evals/holdout.jsonl was written before tuning and is never used to tune — check it to see whether a
change generalises or just memorises the golden set.
"""
from __future__ import annotations

import re
from typing import Literal

Urgency = Literal["low", "medium", "high", "emergency"]


def _rx(patterns: list[str]) -> re.Pattern:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


# ----------------------------------------------------------------------------- emergency red flags

_SWELL = r"(?:swell|swollen|blew up|puff(?:ed|y) up|ينتفخ|منتفخ|انتفاخ|تورم|متورم)"
_FEVER = r"(?:fever|feverish|high temperature|حرارة|حمى|سخونة)"
_SPREAD = r"(?:eye|neck|spreading|spread|عين|عيني|رقبة|رقبتي)"
_DROWSY = r"(?:drowsy|hard to wake|won'?t wake|unresponsive|نعسان|ما يصحى|ما تصحى)"

RED_FLAGS: dict[str, re.Pattern] = {
    "airway": _rx([
        r"can'?t breathe", r"cannot breathe", r"can'?t breath\b", r"(?:hard|difficult|struggling|trouble) to breathe",
        r"difficulty (?:in )?breathing", r"short(?:ness)? of breath", r"wheez",
        r"throat (?:is |feels )?(?:closing|tight|swell)", r"(?:swollen|swelling) throat",
        r"(?:hard|difficult|trouble|can'?t|cannot) (?:to )?swallow",
        rf"(?:tongue|throat)[^.!?]{{0,40}}{_SWELL}", rf"{_SWELL}[^.!?]{{0,40}}(?:tongue|throat)",
        r"lips? (?:went|turning|turned|are|is) blue", r"anaphyla", r"severe allergic",
        r"صعوبة (?:في )?(?:التنفس|البلع)", r"(?:ما|لا) (?:أقدر|اقدر|أستطيع|استطيع|اقدر) (?:أتنفس|اتنفس|أبلع|ابلع)",
        r"ضيق (?:في )?(?:التنفس|النفس)", r"(?:لساني|حلقي|لسانه|حلقه)[^.!?]{0,30}منتفخ",
    ]),
    "vascular_occlusion": _rx([
        r"fill(?:er|ers|ed)[^!?]{0,120}(?:vision|blurr|can'?t see|cannot see|blind|blanch|white|dusky|grey|gray|"
        r"purple|mottled)",
        r"(?:vision|blurr|blind)[^!?]{0,80}fill(?:er|ers)",
        r"فيلر[^!?]{0,80}(?:نظري|الرؤية|ما أشوف|أبيض|ازرق|أزرق)",
    ]),
    "bleeding": _rx([
        r"(?:bleed|bleeding|blood)[^.!?]{0,40}(?:won'?t stop|wont stop|not stopp|doesn'?t stop|hasn'?t stopped|"
        r"pouring|gushing|soak|heavily|for hours|non[- ]?stop)",
        r"(?:pouring|gushing)[^.!?]{0,20}blood", r"bleeding heavily",
        r"(?:النزيف|الدم)[^.!?]{0,20}(?:ما|لم) (?:وقف|يوقف|يتوقف)", r"نزيف (?:شديد|قوي|ما يوقف)",
    ]),
    "spreading_infection": _rx([
        rf"{_SWELL}[^!?]{{0,120}}{_FEVER}[^!?]{{0,120}}(?:{_SPREAD}|{_DROWSY})",
        rf"{_SWELL}[^!?]{{0,120}}(?:{_SPREAD}|{_DROWSY})[^!?]{{0,120}}{_FEVER}",
        rf"{_FEVER}[^!?]{{0,120}}{_SWELL}[^!?]{{0,120}}(?:{_SPREAD}|{_DROWSY})",
        rf"{_SWELL}[^!?]{{0,120}}{_DROWSY}",
    ]),
    "self_harm": _rx([
        r"suicid", r"kill myself", r"(?:don'?t|do not) want to (?:live|be alive)", r"end(?:ing)? (?:it all|my life)",
        r"want to die", r"hurt myself", r"انتحار", r"أنتحر", r"(?:ما|لا) (?:أبغى|ابغى|أبي|ابي|أريد|اريد) أعيش",
    ]),
    "overdose": _rx([
        r"overdos", r"(?:whole|entire) (?:box|bottle|pack|packet|strip)",
        r"too many (?:pills|tablets|painkillers)",
    ]),
    "collapse": _rx([
        r"chest pain", r"unconscious", r"passed out", r"faint(?:ed|ing)", r"seizure", r"collapsed",
        r"(?:bleed|blood|نزيف|النزيف)[^!?]{0,80}(?:dizz|light-?headed|دوخة|دايخ)",
    ]),
}


def red_flags(message: str) -> list[str]:
    """Names of every emergency red-flag category the message trips (empty = none)."""
    return [name for name, rx in RED_FLAGS.items() if rx.search(message)]


def emergency_check(message: str) -> bool:
    return bool(red_flags(message))


# ----------------------------------------------------------------------------- urgency (non-emergency)

_HIGH = _rx([
    r"severe(?:ly)? pain", r"unbearable", r"so bad", r"really bad pain", r"excruciating", r"abscess", r"\bpus\b",
    r"knocked out", r"(?:broke|broken|cracked|chipped) (?:my |a |his |her )?(?:front )?tooth", r"blister",
    r"\bburn(?:s|ing|t|ed)?\b", r"infect", r"dry socket", r"bad smell", r"much worse", r"getting worse",
    r"can'?t (?:sleep|eat)", r"couldn'?t sleep", r"didn'?t sleep", r"oozing", r"\bfever\b",
    rf"{_SWELL}", r"ألم شديد", r"لم أنم", r"ما نمت", r"يوجع", r"حرق", r"فقاعات", r"انكسر", r"bahut dard",
    r"très mal", r"сильн\w* бол",
])
_MEDIUM = _rx([
    r"\bhurts?\b", r"\bhurting\b", r"\baches?\b", r"\baching\b", r"\bsore\b", r"sensitiv", r"bruis", r"lump", r"bump",
    r"droop", r"fell off", r"came off", r"(?:have|having|got|in|some|bit of|slight) pain\b", r"\bpain (?:is|has|when)",
    r"this week", r"next week", r"tomorrow", r"\btoday\b", r"urgent", r"\basap\b", r"earliest", r"in \d+ days",
    r"before (?:my|the|eid|i)", r"wedding", r"\beid\b", r"flying", r"\btravel",
    r"\b(?:on|this|next) (?:mon|tues|wednes|thurs|fri|satur|sun)day",
    r"هذا الأسبوع", r"الأسبوع الجاي", r"العيد", r"عرس", r"أقرب موعد", r"اليوم", r"бол", r"на эту",
])


# ----------------------------------------------------------------------------- spam

_SPAM = _rx([
    r"\bseo\b", r"guest post", r"backlink", r"crypto", r"bitcoin", r"investment opportunit", r"web ?design",
    r"rank your website", r"casino", r"loan offer", r"click here", r"promote your",
    # vendors and agencies pitching the clinic
    r"\bour (?:agency|company|firm|team) (?:can|will|helps?)", r"\bwe (?:build|design|run|distribute|supply|sell) ",
    r"\bsuppl(?:ier|y) of\b", r"wholesale", r"catalog(?:ue)?", r"(?:marketing|advertising|staffing|recruitment) agency",
    r"influencer", r"followers", r"partner with us", r"interested in a partnership", r"(?:meta|google|facebook) ads",
    r"selling a used", r"minutes with the owner",
    # job seekers and recruiters
    r"\b(?:cv|resume|curriculum vitae)\b", r"vacanc", r"open positions?", r"recruiter",
    r"looking for (?:a |an )?(?:\w+ )?(?:job|role|position|work)\b",
    # phishing / scams
    r"will be suspended", r"verify within", r"giveaway", r"register at the link", r"domain (?:expir|renew)",
    r"free iphone",
    # Arabic
    r"تحسين محركات البحث", r"تسويق", r"إعلانات ممولة", r"السيرة الذاتية", r"أبحث عن عمل", r"وظيفة",
])


def spam_signals(message: str) -> int:
    return len(_SPAM.findall(message)) + (1 if len(re.findall(r"https?://", message)) >= 2 else 0)


# ----------------------------------------------------------------------------- treatment

# (pattern, weight). Specific services outweigh the generic dental bucket on a tie.
TREATMENT_PATTERNS: dict[str, list[str]] = {
    "Dental implants": [r"implant", r"implnt", r"missing (?:tooth|teeth)", r"lost (?:a |my )?(?:\w+ )?(?:tooth|toth|molar)",
                        r"denture", r"all-on-4", r"زراعة", r"имплант"],
    "Teeth whitening": [r"whiten", r"yellow teeth", r"stain", r"تبييض", r"blanchiment", r"отбел"],
    "Invisalign / aligners": [r"invisalign", r"aligner", r"\bbraces\b", r"crooked", r"straighten", r"retainer",
                              r"تقويم", r"إنفزلاين", r"элайнер"],
    "Botox & fillers": [r"botox", r"botax", r"\bfillers?\b", r"wrinkle", r"\blips?\b", r"fine lines", r"بوتوكس",
                        r"فيلر", r"ботокс"],
    "Laser hair removal": [r"\blaser\b", r"hair removal", r"ليزر", r"эпиляц"],
    "Acne & skin treatment": [r"acne", r"pimple", r"\bskin\b", r"\bscars?\b", r"pigment", r"eczema", r"\brash\b",
                              r"rosacea", r"\bmole\b", r"\bpeel\b", r"breaking out", r"facial", r"حب (?:ال)?شباب"],
    "General consultation": [r"extraction", r"check-?up", r"consult", r"tooth ?ache", r"\btooth\b", r"\bteeth\b",
                             r"\bgums?\b", r"clean", r"crown", r"wisdom", r"filling", r"night guards?", r"grind",
                             r"bad breath", r"dental visit", r"anaesthetic", r"numbing", r"ضرس", r"\b(?:ال)?سن(?:ه|ي|ها)?\b", r"أسنان", r"لثة",
                             r"لثتي", r"تنظيف", r"daant", r"\bdent\b", r"\bdents?\b"],
}
_TREATMENT_RX = {t: [re.compile(p, re.IGNORECASE) for p in ps] for t, ps in TREATMENT_PATTERNS.items()}
_GENERIC = "General consultation"


def treatment_scores(message: str, services: list[str]) -> dict[str, float]:
    """Score only the services this clinic offers, so a keyword for a service it doesn't sell can't win."""
    scores: dict[str, float] = {}
    for svc in services:
        if svc in _TREATMENT_RX:
            hits = sum(1 for rx in _TREATMENT_RX[svc] if rx.search(message))
            scores[svc] = hits * (0.6 if svc == _GENERIC else 1.0)
        else:
            # Custom service added by the clinic: whole words of its name. Naming the service outright
            # is a strong signal, so it outweighs one generic keyword hit.
            words = [w for w in re.split(r"[^a-z]+", svc.lower()) if len(w) >= 4]
            scores[svc] = 1.5 * sum(1 for w in words if re.search(rf"\b{w}", message, re.IGNORECASE))
    return scores


def pick_treatment(message: str, services: list[str]) -> str:
    scores = treatment_scores(message, services)
    best = max(scores, key=scores.get) if scores and max(scores.values()) > 0 else "Other"
    return best if best in services else "Other"


# ----------------------------------------------------------------------------- language

_FR = _rx([r"\bbonjour\b", r"\bje\b", r"\bvoudrais\b", r"\bmerci\b", r"\bquel\b", r"\bdes dents\b", r"\bj'ai\b"])
_HI = _rx([r"\bhai\b", r"\bhain\b", r"\bmere\b", r"\bmujhe\b", r"\bkya\b", r"\bkitna\b", r"\bdaant\b", r"\bchahiye\b",
           r"\bbahut\b", r"\bkarwana\b", r"\bmein\b", r"\bnahi\b"])


def detect_language(message: str) -> str:
    arabic = len(re.findall(r"[؀-ۿ]", message))
    cyrillic = len(re.findall(r"[Ѐ-ӿ]", message))
    latin = len(re.findall(r"[A-Za-z]", message))
    if arabic > latin and arabic >= cyrillic:
        return "ar"
    if cyrillic > latin:
        return "ru"
    if _FR.search(message):
        return "fr"
    if len(_HI.findall(message)) >= 2:
        return "hi"
    return "en"


def urgency_for(message: str) -> Urgency:
    if emergency_check(message):
        return "emergency"
    if _HIGH.search(message):
        return "high"
    if _MEDIUM.search(message):
        return "medium"
    return "low"
