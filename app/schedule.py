"""Demo calendar. A real deployment swaps this module for Cal.com / Google Calendar / the clinic's PMS.

Opening hours match app/kb/clinic.md (Sat–Thu 9:00–21:00, Fri 14:00–21:00, Dubai time). About half the
hourly slots are "taken", decided by a hash of the slot so the demo is stable across restarts and tests.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

DUBAI = timezone(timedelta(hours=4))
_HOURS = {4: range(14, 21)}  # Friday (weekday 4)
_DEFAULT_HOURS = range(9, 21)
_PART = {"morning": range(9, 12), "afternoon": range(12, 17), "evening": range(17, 21)}


def _taken(slot: datetime) -> bool:
    return hashlib.sha256(slot.strftime("%Y-%m-%d %H").encode()).digest()[0] % 2 == 0


def fmt(slot: datetime) -> str:
    return slot.strftime("%a %d %b %H:%M")


def free_slots(days_ahead: int = 7, part_of_day: str = "any", limit: int = 4,
               now: datetime | None = None) -> list[str]:
    now = (now or datetime.now(DUBAI)).astimezone(DUBAI)
    days_ahead = max(1, min(int(days_ahead), 14))
    out: list[str] = []
    for d in range(days_ahead + 1):
        day = (now + timedelta(days=d)).replace(minute=0, second=0, microsecond=0)
        for h in _HOURS.get(day.weekday(), _DEFAULT_HOURS):
            if part_of_day in _PART and h not in _PART[part_of_day]:
                continue
            slot = day.replace(hour=h)
            if slot <= now + timedelta(hours=2) or _taken(slot):
                continue
            out.append(fmt(slot))
            if len(out) >= limit:
                return out
    return out
