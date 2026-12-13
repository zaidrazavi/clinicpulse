"""Turn incoming webhook payloads (Typeform, Tally, generic JSON) into an Enquiry.

Lets the clinic's existing forms or CRM point straight at /api/webhook/lead.
"""
from __future__ import annotations

from typing import Any

_NAME = ("name", "full name", "your name", "first name", "patient name")
_EMAIL = ("email", "e-mail", "email address")
_PHONE = ("phone", "phone number", "mobile", "whatsapp", "contact number")
_MESSAGE = ("message", "enquiry", "inquiry", "how can we help", "details", "question", "comments", "notes")


def _match(label: str, keys: tuple[str, ...]) -> bool:
    label = label.strip().lower()
    return any(k == label or k in label for k in keys)


def _assign(out: dict, label: str, value: Any) -> None:
    if value in (None, ""):
        return
    value = str(value).strip()
    for field, keys in (("email", _EMAIL), ("phone", _PHONE), ("name", _NAME), ("message", _MESSAGE)):
        if _match(label, keys) and field not in out:
            out[field] = value
            return
    out.setdefault("_extra", []).append(f"{label}: {value}")


def _typeform(p: dict) -> dict:
    fr = p["form_response"]
    titles = {f["id"]: f.get("title", "") for f in fr.get("definition", {}).get("fields", [])}
    out: dict = {"source": "typeform"}
    for a in fr.get("answers", []):
        label = titles.get(a.get("field", {}).get("id"), a.get("field", {}).get("ref", ""))
        t = a.get("type")
        val = (a.get(t) or a.get("text")) if t not in ("choice", "choices") else (
            a.get("choice", {}).get("label") or ", ".join(a.get("choices", {}).get("labels", [])))
        if t == "email":
            out.setdefault("email", val)
        elif t == "phone_number":
            out.setdefault("phone", val)
        else:
            _assign(out, label, val)
    return out


def _tally(p: dict) -> dict:
    out: dict = {"source": "tally"}
    for f in p["data"].get("fields", []):
        _assign(out, f.get("label", ""), f.get("value"))
    return out


def _generic(p: dict) -> dict:
    out: dict = {"source": str(p.get("source", "webhook"))[:60]}
    for k, v in p.items():
        if k != "source" and not isinstance(v, (dict, list)):
            _assign(out, k, v)
    return out


def parse_payload(p: dict) -> dict:
    """Return kwargs for Enquiry. Raises ValueError if no usable message."""
    if isinstance(p.get("form_response"), dict):
        out = _typeform(p)
    elif isinstance(p.get("data"), dict) and "fields" in p["data"]:
        out = _tally(p)
    else:
        out = _generic(p)

    extra = out.pop("_extra", [])
    if "message" not in out and extra:
        out["message"] = "\n".join(extra)
    elif extra:
        out["message"] += "\n\n" + "\n".join(extra)
    if not out.get("message"):
        raise ValueError("payload has no message/enquiry text")
    out.setdefault("name", "Unknown")
    return out
