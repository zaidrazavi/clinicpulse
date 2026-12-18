"""LLM providers behind one interface, plus versioned prompts and a price table.

Every provider takes (model, system prompt, user text) and returns a validated LLMTriage plus token
usage. Providers raise LLMError on any failure; the caller decides whether to escalate or fall back.

  gemini:<model>     Google Gemini over REST (JSON mode). Needs GEMINI_API_KEY.
  anthropic:<model>  Claude via the official `anthropic` SDK with structured outputs
                     (messages.parse -> validated Pydantic object). Needs `ant auth login` or
                     ANTHROPIC_API_KEY, and CLAUDE_ENABLED=1 when using the browser sign-in.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx
from pydantic import ValidationError

from .config import Settings

PROMPTS = Path(__file__).resolve().parent / "prompts"

# USD per 1M tokens (input, output). Claude: Anthropic model docs, Dec 2026 (Haiku rate is for
# prompts <=100K tokens, which every triage prompt is). Gemini: overridable with PRICE_IN/OUT_PER_M.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    parsed: object  # LLMTriage (typed loosely to avoid a circular import)
    tokens_in: int
    tokens_out: int


def price_for(model: str, s: Settings) -> tuple[float, float]:
    if model in PRICES:
        return PRICES[model]
    return s.price_in_per_m, s.price_out_per_m  # Gemini (or any unknown model): configured estimate


def cost_usd(model: str, tin: int, tout: int, s: Settings) -> float:
    pin, pout = price_for(model, s)
    return round(tin / 1e6 * pin + tout / 1e6 * pout, 6)


# ----------------------------------------------------------------------------- prompts

@lru_cache(maxsize=8)
def _template(version: str) -> tuple[str, str]:
    text = (PROMPTS / f"{version}.txt").read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode()).hexdigest()[:8]


def prompt_id(version: str) -> str:
    """e.g. 'triage_v2@3f9a1c2b' — the hash changes whenever the prompt file is edited."""
    return f"{version}@{_template(version)[1]}"


def render_prompt(version: str, s: Settings) -> str:
    text, _ = _template(version)
    return text.format(clinic_name=s.clinic.name, clinic_city=s.clinic.city, services="; ".join(s.clinic.services),
                       clinic_tone=s.clinic.tone, booking_link=s.clinic.booking_link)


# ----------------------------------------------------------------------------- gemini

async def gemini(model: str, system: str, user: str, s: Settings, client: httpx.AsyncClient,
                 schema: type) -> LLMResult:
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        # Gemini 3.x "thinks" before answering and thinking tokens count toward maxOutputTokens.
        # A small limit truncates the JSON, so leave headroom and keep thinking light (fast + cheap).
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json",
                             "maxOutputTokens": 4096, "thinkingConfig": {"thinkingLevel": "low"}},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            r = await client.post(url, json=body, timeout=s.gemini_timeout_s,
                                  headers={"x-goog-api-key": s.gemini_api_key})
            if r.status_code in (429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError(f"retryable {r.status_code}", request=r.request, response=r)
            r.raise_for_status()
            data = r.json()
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            usage = data.get("usageMetadata", {})
            parsed = schema.model_validate(json.loads(text))
            # Thinking tokens are billed as output tokens.
            out_tokens = int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))
            return LLMResult(parsed, int(usage.get("promptTokenCount", 0)), out_tokens)
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError) as err:
            last_err = err
            retryable = isinstance(err, httpx.HTTPStatusError) and err.response.status_code >= 429 \
                or isinstance(err, (httpx.TransportError, json.JSONDecodeError, ValidationError))
            if not retryable or attempt == 2:
                break
            await asyncio.sleep(0.6 * (2 ** attempt))
    raise LLMError(f"gemini:{model} failed: {type(last_err).__name__}: {str(last_err)[:200]}")


# ----------------------------------------------------------------------------- anthropic

_claude_clients: dict[int, object] = {}


def _claude_client(s: Settings, http_client=None):
    """One AsyncAnthropic per event loop. Zero-arg construction picks up `ant auth login` or ANTHROPIC_API_KEY."""
    import anthropic  # imported lazily so the app runs without the package when Claude isn't used

    if http_client is not None:  # tests inject an httpx2 client with a mock transport
        return anthropic.AsyncAnthropic(api_key="test", http_client=http_client, max_retries=0)
    key = id(asyncio.get_running_loop())
    if key not in _claude_clients:
        _claude_clients[key] = anthropic.AsyncAnthropic(timeout=s.claude_timeout_s, max_retries=2)
    return _claude_clients[key]


async def claude(model: str, system: str, user: str, s: Settings, schema: type,
                 http_client=None) -> LLMResult:
    import anthropic

    client = _claude_client(s, http_client)
    try:
        # Structured outputs: the API constrains decoding to the schema and the SDK validates the
        # result into the Pydantic model. effort=low keeps thinking short for a classification task.
        resp = await client.messages.parse(
            model=model,
            max_tokens=4096,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": "low"},
        )
    except anthropic.APIStatusError as err:
        raise LLMError(f"anthropic:{model} HTTP {err.status_code}: {str(err.message)[:160]}") from err
    except anthropic.APIConnectionError as err:
        raise LLMError(f"anthropic:{model} connection error") from err
    except (ValidationError, ValueError) as err:
        raise LLMError(f"anthropic:{model} returned invalid output: {str(err)[:160]}") from err
    except anthropic.AnthropicError as err:  # e.g. an expired sign-in: fall back like any other failure
        raise LLMError(f"anthropic:{model} {type(err).__name__}: {str(err)[:160]}") from err
    if resp.stop_reason == "refusal":
        raise LLMError(f"anthropic:{model} refused")
    if resp.parsed_output is None:
        raise LLMError(f"anthropic:{model} returned no parsed output (stop_reason={resp.stop_reason})")
    return LLMResult(resp.parsed_output, resp.usage.input_tokens, resp.usage.output_tokens)


# ----------------------------------------------------------------------------- dispatch

def provider_ready(engine: str, s: Settings) -> bool:
    provider = engine.split(":", 1)[0]
    if provider == "gemini":
        return bool(s.gemini_api_key)
    if provider == "anthropic":
        return s.claude_enabled
    return provider == "rules"


async def call(engine: str, system: str, user: str, s: Settings, client: httpx.AsyncClient, schema: type,
               claude_http=None) -> LLMResult:
    provider, _, model = engine.partition(":")
    if provider == "gemini":
        return await gemini(model or s.gemini_model, system, user, s, client, schema)
    if provider == "anthropic":
        return await claude(model or "claude-haiku-5-5", system, user, s, schema, claude_http)
    raise LLMError(f"unknown engine {engine!r}")
