"""Runtime configuration, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class ClinicProfile:
    name: str
    city: str
    tone: str
    services: list[str]
    booking_link: str


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash"
    gemini_timeout_s: float = 20.0
    # Estimated USD price per 1M tokens, used only for the cost read-out.
    price_in_per_m: float = 0.30
    price_out_per_m: float = 2.50
    # Claude: `ant auth login` (then CLAUDE_ENABLED=1) or ANTHROPIC_API_KEY.
    claude_enabled: bool = False
    claude_timeout_s: float = 30.0
    # Engine: rules | gemini:<model> | anthropic:<model> | router. Empty = Gemini if a key is set, else rules.
    triage_engine: str = ""
    prompt_version: str = "triage_v2"
    router_primary: str = ""          # empty = Gemini if a key is set, else Claude Haiku
    router_escalate: str = "anthropic:claude-sonnet-5-5"
    router_min_confidence: int = 70
    router_escalate_on_urgency: bool = False  # also escalate red flags / high / emergency (costly, see evals)
    agent_engine: str = ""            # template | anthropic:<model>; empty = Claude Sonnet if enabled, else template
    webhook_secret: str = ""
    slack_webhook_url: str = ""
    db_path: Path = Path(__file__).resolve().parent.parent / "data" / "leads.db"
    seed_demo: bool = False
    setup_token: str = ""
    secure_cookies: bool = False
    rate_limit_per_min: int = 8
    clinic: ClinicProfile = field(default_factory=lambda: ClinicProfile(
        name="Harbour Skin & Smile Clinic",
        city="Dubai",
        tone="warm, professional, reassuring; short sentences; no medical promises",
        services=[
            "Dental implants", "Teeth whitening", "Invisalign / aligners",
            "Botox & fillers", "Laser hair removal", "Acne & skin treatment",
            "General consultation",
        ],
        booking_link="https://example.com/book",
    ))

    @property
    def llm_enabled(self) -> bool:
        return bool(self.gemini_api_key)


ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env_file(path: Path = ENV_FILE) -> list[str]:
    """Read KEY=value lines from a private .env file (gitignored) into the environment.

    Real environment variables always win, so hosting settings (e.g. on Render) are never
    overridden. Empty values are skipped. Returns the keys that were loaded (never the values).
    """
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:  # inline comment after an unquoted value
            value = value.split(" #", 1)[0].rstrip()
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def load_settings() -> Settings:
    load_env_file()
    base = Settings()
    services = os.getenv("CLINIC_SERVICES")
    clinic = ClinicProfile(
        name=os.getenv("CLINIC_NAME", base.clinic.name),
        city=os.getenv("CLINIC_CITY", base.clinic.city),
        tone=os.getenv("CLINIC_TONE", base.clinic.tone),
        services=[s.strip() for s in services.split(",") if s.strip()] if services else base.clinic.services,
        booking_link=os.getenv("CLINIC_BOOKING_LINK", base.clinic.booking_link),
    )
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", base.gemini_model),
        gemini_timeout_s=_float("GEMINI_TIMEOUT_S", base.gemini_timeout_s),
        price_in_per_m=_float("PRICE_IN_PER_M", base.price_in_per_m),
        price_out_per_m=_float("PRICE_OUT_PER_M", base.price_out_per_m),
        claude_enabled=bool(os.getenv("ANTHROPIC_API_KEY", "").strip())
        or os.getenv("CLAUDE_ENABLED", "").lower() in {"1", "true", "yes"},
        claude_timeout_s=_float("CLAUDE_TIMEOUT_S", base.claude_timeout_s),
        triage_engine=os.getenv("TRIAGE_ENGINE", "").strip(),
        prompt_version=os.getenv("PROMPT_VERSION", base.prompt_version).strip(),
        router_primary=os.getenv("ROUTER_PRIMARY", "").strip(),
        router_escalate=os.getenv("ROUTER_ESCALATE", base.router_escalate).strip(),
        router_min_confidence=int(_float("ROUTER_MIN_CONFIDENCE", base.router_min_confidence)),
        router_escalate_on_urgency=os.getenv("ROUTER_ESCALATE_ON_URGENCY", "").lower() in {"1", "true", "yes"},
        agent_engine=os.getenv("AGENT_ENGINE", "").strip(),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
        slack_webhook_url=os.getenv("SLACK_WEBHOOK_URL", "").strip(),
        db_path=Path(os.getenv("DB_PATH", str(base.db_path))),
        seed_demo=os.getenv("SEED_DEMO", "false").lower() in {"1", "true", "yes"},
        setup_token=os.getenv("SETUP_TOKEN", "").strip(),
        secure_cookies=os.getenv("SECURE_COOKIES", "false").lower() in {"1", "true", "yes"},
        rate_limit_per_min=int(_float("RATE_LIMIT_PER_MIN", base.rate_limit_per_min)),
        clinic=clinic,
    )


def clinic_from(store, s: Settings) -> ClinicProfile:
    """Clinic profile as edited by admins in the team app; env values are only the defaults."""
    saved = store.get_setting("clinic", {}) or {}
    base = s.clinic
    services = [x.strip() for x in saved.get("services", base.services) if str(x).strip()][:30] or base.services
    return ClinicProfile(
        name=saved.get("name") or base.name,
        city=saved.get("city") or base.city,
        tone=saved.get("tone") or base.tone,
        services=services,
        booking_link=saved.get("booking_link") or base.booking_link,
    )
