"""SQLite store for leads, team users, sessions, lead activity and clinic settings.

WAL mode + one serialized connection: simple, durable, and plenty for a clinic's volume.
Point DB_PATH at a persistent disk in production.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .triage import Enquiry, Triage

STATUSES = ("new", "contacted", "booked", "lost", "spam")
ROLES = ("owner", "admin", "staff")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    name TEXT NOT NULL, email TEXT, phone TEXT, message TEXT NOT NULL, source TEXT NOT NULL,
    treatment TEXT NOT NULL, urgency TEXT NOT NULL, intent_score INTEGER NOT NULL,
    is_spam INTEGER NOT NULL, summary TEXT NOT NULL, reply_draft TEXT NOT NULL,
    next_action TEXT NOT NULL, language TEXT NOT NULL, engine TEXT NOT NULL,
    tokens_in INTEGER NOT NULL, tokens_out INTEGER NOT NULL, cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'new',
    assigned_to INTEGER REFERENCES users(id) ON DELETE SET NULL,
    is_demo INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_leads_created ON leads(created_at DESC);
CREATE TABLE IF NOT EXISTS lead_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    type TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_lead ON lead_events(lead_id, id);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    step TEXT NOT NULL, engine TEXT NOT NULL, prompt TEXT NOT NULL,
    tokens_in INTEGER NOT NULL, tokens_out INTEGER NOT NULL, cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL, ok INTEGER NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_lead ON llm_calls(lead_id);
CREATE TABLE IF NOT EXISTS agent_drafts (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
);
"""

# Columns added after the first release. Existing databases get them via ALTER TABLE on start-up.
_LEAD_MIGRATIONS = {
    "confidence": "INTEGER",
    "red_flags": "TEXT NOT NULL DEFAULT ''",
    "prompt_version": "TEXT NOT NULL DEFAULT ''",
    "route": "TEXT NOT NULL DEFAULT ''",
}

_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I confusion


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_ref() -> str:
    return "CP-" + "".join(secrets.choice(_REF_ALPHABET) for _ in range(6))


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            have = {r[1] for r in self._conn.execute("PRAGMA table_info(leads)")}
            for col, ddl in _LEAD_MIGRATIONS.items():
                if col not in have:
                    self._conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {ddl}")

    # ------------------------------------------------------------------ helpers
    def close(self) -> None:
        self._conn.close()

    def _one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            r = self._conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, args)

    # ------------------------------------------------------------------ settings
    def get_setting(self, key: str, default: Any = None) -> Any:
        r = self._one("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value: Any) -> None:
        self._exec("INSERT INTO settings(key, value) VALUES(?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    # ------------------------------------------------------------------ users
    def user_count(self) -> int:
        return int(self._one("SELECT COUNT(*) n FROM users")["n"])

    def create_user(self, email: str, name: str, role: str, password_hash: str) -> dict:
        if role not in ROLES:
            raise ValueError("bad role")
        cur = self._exec("INSERT INTO users(email, name, role, password_hash, created_at) VALUES(?,?,?,?,?)",
                         (email.strip().lower(), name.strip(), role, password_hash, now_iso()))
        return self.get_user(int(cur.lastrowid))

    def get_user(self, user_id: int) -> dict | None:
        return self._one("SELECT * FROM users WHERE id = ?", (user_id,))

    def get_user_by_email(self, email: str) -> dict | None:
        return self._one("SELECT * FROM users WHERE email = ?", (email.strip().lower(),))

    def list_users(self) -> list[dict]:
        return self._all("SELECT id, email, name, role, active, created_at, last_login_at FROM users ORDER BY id")

    def update_user(self, user_id: int, **fields) -> dict | None:
        allowed = {k: v for k, v in fields.items() if k in {"name", "role", "active", "password_hash", "last_login_at"}}
        if allowed:
            sets = ", ".join(f"{k} = ?" for k in allowed)
            self._exec(f"UPDATE users SET {sets} WHERE id = ?", (*allowed.values(), user_id))
        return self.get_user(user_id)

    # ------------------------------------------------------------------ sessions
    def create_session(self, token_hash: str, user_id: int, expires_at: str) -> None:
        self._exec("INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES(?,?,?,?)",
                   (token_hash, user_id, now_iso(), expires_at))

    def session_user(self, token_hash: str) -> dict | None:
        return self._one(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1", (token_hash, now_iso()))

    def delete_session(self, token_hash: str) -> None:
        self._exec("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, user_id: int) -> None:
        self._exec("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def purge_sessions(self) -> None:
        self._exec("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))

    # ------------------------------------------------------------------ leads
    def add_lead(self, e: Enquiry, t: Triage, *, is_demo: bool = False, created_at: str | None = None) -> dict:
        ts = created_at or now_iso()
        row = {
            "ref": new_ref(), "created_at": ts, "updated_at": ts,
            "name": e.name, "email": e.email, "phone": e.phone, "message": e.message, "source": e.source,
            **t.model_dump(exclude={"trace", "red_flags"}),
            "red_flags": ",".join(t.red_flags),
            "status": "spam" if t.is_spam else "new",
            "is_demo": int(is_demo),
        }
        row["is_spam"] = int(row["is_spam"])
        cols = ", ".join(row)
        marks = ", ".join(f":{k}" for k in row)
        with self._lock:
            for _ in range(5):  # retry on the (very unlikely) ref collision
                try:
                    cur = self._conn.execute(f"INSERT INTO leads ({cols}) VALUES ({marks})", row)
                    break
                except sqlite3.IntegrityError:
                    row["ref"] = new_ref()
            lead_id = int(cur.lastrowid)
            self.add_llm_calls(lead_id, t.trace, ts)
            self.add_event(lead_id, None, "created", f"via {e.source} · triaged by {t.engine}", created_at=ts)
        return self.get_lead(lead_id)

    def add_llm_calls(self, lead_id: int, trace: list[dict], ts: str | None = None) -> None:
        ts = ts or now_iso()
        with self._lock:
            for c in trace:
                self._conn.execute(
                    "INSERT INTO llm_calls (lead_id, created_at, step, engine, prompt, tokens_in, tokens_out, "
                    "cost_usd, latency_ms, ok, error) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (lead_id, ts, c["step"], c["engine"], c["prompt"], c["tokens_in"], c["tokens_out"],
                     c["cost_usd"], c["latency_ms"], int(c["ok"]), c["error"]))

    def save_agent_draft(self, lead_id: int, draft: dict) -> dict:
        ts = now_iso()
        self._exec("INSERT INTO agent_drafts(lead_id, created_at, data) VALUES(?,?,?) "
                   "ON CONFLICT(lead_id) DO UPDATE SET created_at = excluded.created_at, data = excluded.data",
                   (lead_id, ts, json.dumps(draft, ensure_ascii=False)))
        return {**draft, "created_at": ts}

    def get_agent_draft(self, lead_id: int) -> dict | None:
        row = self._one("SELECT created_at, data FROM agent_drafts WHERE lead_id = ?", (lead_id,))
        return {**json.loads(row["data"]), "created_at": row["created_at"]} if row else None

    def llm_calls(self, lead_id: int) -> list[dict]:
        return self._all("SELECT step, engine, prompt, tokens_in, tokens_out, cost_usd, latency_ms, ok, error, "
                         "created_at FROM llm_calls WHERE lead_id = ? ORDER BY id", (lead_id,))

    def llm_usage(self) -> dict:
        """Totals for the AI-ops panel: calls, failures, spend and latency per engine."""
        rows = self._all("SELECT engine, COUNT(*) AS calls, SUM(1 - ok) AS failures, "
                         "ROUND(SUM(cost_usd), 6) AS cost_usd, CAST(AVG(latency_ms) AS INTEGER) AS avg_latency_ms "
                         "FROM llm_calls GROUP BY engine ORDER BY calls DESC")
        routes = self._all("SELECT route, COUNT(*) AS leads FROM leads WHERE route != '' "
                           "GROUP BY route ORDER BY leads DESC LIMIT 12")
        return {"by_engine": rows, "routes": routes}

    _LEAD_SELECT = ("SELECT l.*, u.name AS assigned_name FROM leads l "
                    "LEFT JOIN users u ON u.id = l.assigned_to ")

    def get_lead(self, lead_id: int) -> dict | None:
        r = self._one(self._LEAD_SELECT + "WHERE l.id = ?", (lead_id,))
        return _lead(r) if r else None

    def list_leads(self, limit: int = 200) -> list[dict]:
        return [_lead(r) for r in self._all(self._LEAD_SELECT + "ORDER BY l.created_at DESC, l.id DESC LIMIT ?",
                                            (limit,))]

    def update_lead(self, lead_id: int, *, status: str | None = None,
                    assigned_to: int | None | str = "unset") -> dict | None:
        sets, args = [], []
        if status is not None:
            if status not in STATUSES:
                raise ValueError(f"status must be one of {STATUSES}")
            sets.append("status = ?"); args.append(status)
        if assigned_to != "unset":
            sets.append("assigned_to = ?"); args.append(assigned_to)
        if sets:
            sets.append("updated_at = ?"); args.append(now_iso())
            self._exec(f"UPDATE leads SET {', '.join(sets)} WHERE id = ?", (*args, lead_id))
        return self.get_lead(lead_id)

    def delete_demo_leads(self) -> int:
        return self._exec("DELETE FROM leads WHERE is_demo = 1").rowcount

    def lead_count(self) -> int:
        return int(self._one("SELECT COUNT(*) n FROM leads")["n"])

    # ------------------------------------------------------------------ activity
    def add_event(self, lead_id: int, user_id: int | None, type_: str, body: str = "",
                  created_at: str | None = None) -> dict:
        cur = self._exec("INSERT INTO lead_events(lead_id, user_id, type, body, created_at) VALUES(?,?,?,?,?)",
                         (lead_id, user_id, type_, body, created_at or now_iso()))
        return self._one("SELECT e.*, u.name AS user_name FROM lead_events e LEFT JOIN users u ON u.id = e.user_id "
                         "WHERE e.id = ?", (int(cur.lastrowid),))

    def lead_events(self, lead_id: int) -> list[dict]:
        return self._all("SELECT e.*, u.name AS user_name FROM lead_events e "
                         "LEFT JOIN users u ON u.id = e.user_id WHERE e.lead_id = ? ORDER BY e.id", (lead_id,))

    # ------------------------------------------------------------------ stats
    def stats(self) -> dict:
        s = self._one("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN is_spam = 0 AND intent_score >= 70 THEN 1 ELSE 0 END) AS hot,
               SUM(CASE WHEN is_spam = 0 AND status = 'new' AND urgency IN ('high','emergency') THEN 1 ELSE 0 END) AS urgent,
               SUM(is_spam) AS spam,
               SUM(CASE WHEN status = 'booked' THEN 1 ELSE 0 END) AS booked,
               SUM(CASE WHEN is_spam = 0 AND status = 'new' THEN 1 ELSE 0 END) AS open,
               AVG(latency_ms) AS avg_latency_ms,
               SUM(cost_usd) AS total_cost_usd,
               AVG(CASE WHEN tokens_in > 0 THEN cost_usd END) AS avg_llm_cost_usd
        FROM leads""")
        s = {k: (v or 0) for k, v in s.items()}
        s["avg_latency_ms"] = int(s["avg_latency_ms"])
        s["total_cost_usd"] = round(float(s["total_cost_usd"]), 5)
        s["avg_llm_cost_usd"] = round(float(s["avg_llm_cost_usd"]), 6)
        s["by_treatment"] = self._all("SELECT treatment, COUNT(*) n FROM leads WHERE is_spam = 0 "
                                      "GROUP BY treatment ORDER BY n DESC")
        s["by_source"] = self._all("SELECT source, COUNT(*) n FROM leads GROUP BY source ORDER BY n DESC")
        return s


def _lead(d: dict) -> dict:
    d["is_spam"] = bool(d["is_spam"])
    d["is_demo"] = bool(d["is_demo"])
    return d
