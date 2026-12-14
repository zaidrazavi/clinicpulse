"""Fictional demo enquiries so the dashboard is never empty on a fresh deploy.

Seeded with the rules engine (zero API cost at boot). All names/contacts are made up.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import Settings
from .db import Store
from .triage import Enquiry, rule_triage, _finalise, Triage, red_flags

DEMO = [
    (5, dict(name="Sara Khan", email="sara.demo@example.com", phone="+971 50 000 0001", source="instagram",
             message="Hi, how much are dental implants? I'm missing one tooth at the back and want to book a consultation this week if possible.")),
    (22, dict(name="Omar Haddad", phone="+971 55 000 0002", source="google-ads",
              message="My tooth is broken and my face is swelling since last night, severe pain. Can someone see me today?")),
    (47, dict(name="Priya Nair", email="priya.demo@example.com", source="website",
              message="Do you do Invisalign for adults? My teeth are a bit crooked. What's the price and do you have payment plans?")),
    (95, dict(name="James Carter", email="j.carter.demo@example.com", source="website",
              message="Looking for laser hair removal, full legs. Availability on weekends?")),
    (180, dict(name="Lina", source="whatsapp",
               message="hello do you do botox for forehead lines? first time")),
    (260, dict(name="Growth Agency", email="sales@spam.example", source="website",
               message="We offer SEO services and guest post backlinks to rank your website #1. Click here https://x.example https://y.example")),
    (400, dict(name="Ahmed Ali", email="ahmed.demo@example.com", phone="+971 52 000 0003", source="instagram",
               message="I have acne scars on my cheeks, what treatment would you recommend? Want to start soon.")),
    (720, dict(name="Maria Lopez", source="google-maps",
               message="Teeth whitening before my wedding next month, how many sessions do I need?")),
]


def seed_demo(store: Store, s: Settings) -> int:
    """Insert the fictional demo leads (marked is_demo, removable from Settings)."""
    now = datetime.now(timezone.utc)
    for minutes_ago, kw in reversed(DEMO):
        e = Enquiry(**kw)
        base = _finalise(rule_triage(e, s), e, s, red_flags(e.message))
        t = Triage(**base.model_dump(), engine="rules (demo data)", latency_ms=3)
        ts = (now - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
        store.add_lead(e, t, is_demo=True, created_at=ts)
    return len(DEMO)
