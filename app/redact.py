"""Strip contact details before text is sent to an LLM.

The model only needs the *request*, not who sent it. Names, phones and emails
stay in our database and never leave the server.
"""
from __future__ import annotations

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 7+ digits, allowing spaces, dashes, dots, brackets and a leading +.
_PHONE = re.compile(r"(?<!\w)\+?\(?\d[\d\s().-]{5,}\d(?!\w)")
_URL = re.compile(r"https?://\S+")


def redact(text: str, names: list[str] | None = None) -> str:
    out = _EMAIL.sub("[email]", text)
    out = _URL.sub("[link]", out)
    out = _PHONE.sub(lambda m: "[phone]" if sum(c.isdigit() for c in m.group()) >= 7 else m.group(), out)
    for name in names or []:
        for part in {p for p in name.split() if len(p) >= 3}:
            out = re.sub(rf"\b{re.escape(part)}\b", "[name]", out, flags=re.IGNORECASE)
    return out
