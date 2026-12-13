"""Optional Slack alert for urgent / hot leads. Fails quietly — alerts must never block intake."""
from __future__ import annotations

import logging

import httpx

from .config import Settings

log = logging.getLogger("clinicpulse.notify")

EMOJI = {"emergency": "🚨", "high": "🔴", "medium": "🟠", "low": "🟢"}


def should_alert(lead: dict) -> bool:
    return not lead["is_spam"] and (lead["urgency"] in ("high", "emergency") or lead["intent_score"] >= 70)


async def slack_alert(lead: dict, s: Settings, base_url: str) -> None:
    if not s.slack_webhook_url or not should_alert(lead):
        return
    text = (f"{EMOJI.get(lead['urgency'], '')} *New {lead['urgency']} lead* — {lead['treatment']} "
            f"(intent {lead['intent_score']}/100)\n>{lead['summary']}\n*Next:* {lead['next_action']}  "
            f"<{base_url}app#lead-{lead['id']}|Open lead>")
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(s.slack_webhook_url, json={"text": text})
    except httpx.HTTPError as err:
        log.warning("slack alert failed: %s", err)
