"""ClinicPulse — AI front desk for clinics.

Public side:  patient website + enquiry form  ->  AI triage  ->  stored lead (patient gets a reference)
Team side:    login-protected lead desk, live-synced over SSE: assign, notes, status, replies,
              clinic settings (which instantly update the public site) and team management.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field, ValidationError

from . import auth
from .config import Settings, clinic_from, load_settings
from .db import ROLES, STATUSES, Store
from .events import Broadcaster
from .notify import slack_alert
from .seed import seed_demo
from .agent import default_agent_engine, draft_followup
from .triage import Enquiry, default_engine, triage
from .webhooks import parse_payload

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("clinicpulse")
STATIC = Path(__file__).parent / "static"


# ---------------------------------------------------------------------- request bodies
class SetupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    setup_token: str = ""
    demo_data: bool = True


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=10, max_length=200)


class LeadPatch(BaseModel):
    status: Literal["new", "contacted", "booked", "lost", "spam"] | None = None
    assigned_to: int | None = None
    unassign: bool = False


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class ActivityIn(BaseModel):
    type: Literal["reply_copied", "whatsapp_opened", "email_opened", "called"]


class ClinicIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    city: str = Field(min_length=1, max_length=60)
    tone: str = Field(min_length=1, max_length=300)
    services: list[str] = Field(min_length=1, max_length=30)
    booking_link: str = Field(min_length=1, max_length=300)


class MemberIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    role: Literal["admin", "staff"] = "staff"
    password: str = Field(min_length=10, max_length=200)


class MemberPatch(BaseModel):
    role: Literal["admin", "staff"] | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=10, max_length=200)


# ---------------------------------------------------------------------- app
def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.store = Store(s.db_path)
        app.state.http = httpx.AsyncClient()
        app.state.bus = Broadcaster()
        app.state.store.purge_sessions()
        engine = default_engine(s)
        log.info("Triage engine: %s", engine if engine != "rules"
                 else "rules only (set GEMINI_API_KEY in .env, or TRIAGE_ENGINE, to turn on AI)")
        if s.seed_demo and app.state.store.lead_count() == 0:
            seed_demo(app.state.store, s)
        yield
        await app.state.http.aclose()
        app.state.store.close()

    app = FastAPI(title="ClinicPulse", version="2.0.0", lifespan=lifespan,
                  description="AI front desk for clinics: patient enquiries → AI triage → live team lead desk.")
    app.state.settings = s
    hits: dict[str, deque] = defaultdict(deque)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    # ------------------------------------------------------------------ helpers
    def store(request: Request) -> Store:
        return request.app.state.store

    def bus(request: Request) -> Broadcaster:
        return request.app.state.bus

    def client_ip(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for")
        return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")

    def rate_limit(request: Request, bucket: str, per_min: int) -> None:
        now, q = time.monotonic(), hits[f"{bucket}:{client_ip(request)}"]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_min:
            raise HTTPException(429, "Too many requests. Please wait a minute and try again.")
        q.append(now)

    def effective(request: Request) -> Settings:
        return replace(s, clinic=clinic_from(store(request), s))

    async def intake(request: Request, e: Enquiry, bg: BackgroundTasks) -> dict:
        eff = effective(request)
        t = await triage(e, eff, request.app.state.http)
        lead = store(request).add_lead(e, t)
        bus(request).publish("lead.created", lead)
        bg.add_task(slack_alert, lead, eff, str(request.base_url))
        return lead

    # ------------------------------------------------------------------ pages
    def page(name: str):
        async def _p():
            return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})
        return _p

    for path, name in (("/", "index.html"), ("/login", "login.html"), ("/setup", "login.html"), ("/app", "app.html")):
        app.api_route(path, methods=["GET", "HEAD"], include_in_schema=False)(page(name))

    @app.get("/dashboard", include_in_schema=False)
    async def old_dashboard():
        return RedirectResponse("/app", status_code=301)

    # ------------------------------------------------------------------ public API
    @app.get("/api/health")
    async def health(request: Request):
        return {"ok": True, "engine": default_engine(s)}

    @app.get("/api/public/clinic")
    async def public_clinic(request: Request):
        c = clinic_from(store(request), s)
        return {"name": c.name, "city": c.city, "services": c.services, "booking_link": c.booking_link}

    @app.post("/api/public/enquiries", status_code=201)
    async def public_enquiry(e: Enquiry, request: Request, bg: BackgroundTasks):
        rate_limit(request, "enquiry", s.rate_limit_per_min)
        lead = await intake(request, e, bg)
        # The patient only ever sees a reference + a reassuring message — never the internal triage.
        msg = ("Thank you. Our team has your enquiry and will be in touch shortly."
               if lead["urgency"] != "emergency" else
               "If this is a medical emergency, please call your local emergency services now. "
               "Our team has your message and will call you as soon as possible.")
        return {"ref": lead["ref"], "message": msg, "urgent": lead["urgency"] == "emergency"}

    @app.post("/api/webhook/lead", status_code=201)
    async def webhook(request: Request, bg: BackgroundTasks, x_webhook_secret: str | None = Header(default=None)):
        if s.webhook_secret:
            given = x_webhook_secret or request.query_params.get("secret", "")
            if not hmac.compare_digest(given.encode(), s.webhook_secret.encode()):
                raise HTTPException(401, "bad webhook secret")
        rate_limit(request, "webhook", 60)
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            e = Enquiry(**parse_payload(payload))
        except (ValueError, ValidationError) as err:
            raise HTTPException(422, f"could not read enquiry: {str(err)[:300]}")
        lead = await intake(request, e, bg)
        return {"id": lead["id"], "ref": lead["ref"], "urgency": lead["urgency"], "intent_score": lead["intent_score"]}

    # ------------------------------------------------------------------ auth
    @app.get("/api/auth/status")
    async def auth_status(request: Request):
        return {"setup_required": store(request).user_count() == 0, "setup_token_required": bool(s.setup_token)}

    @app.post("/api/auth/setup")
    async def setup(body: SetupIn, request: Request, response: Response):
        rate_limit(request, "login", 10)
        st = store(request)
        if st.user_count() > 0:
            raise HTTPException(409, "This workspace is already set up. Please sign in.")
        if s.setup_token and not hmac.compare_digest(body.setup_token.encode(), s.setup_token.encode()):
            raise HTTPException(403, "Setup token is incorrect.")
        user = st.create_user(body.email, body.name, "owner", auth.hash_password(body.password))
        if body.demo_data and st.lead_count() == 0:
            seed_demo(st, s)
        auth.set_cookie(response, auth.start_session(st, user["id"]), s.secure_cookies)
        return auth.public_user(user)

    @app.post("/api/auth/login")
    async def login(body: LoginIn, request: Request, response: Response):
        rate_limit(request, "login", 10)
        st = store(request)
        user = await asyncio.to_thread(auth.check_login, st, body.email, body.password)
        if not user:
            raise HTTPException(401, "Email or password is incorrect.")
        st.update_user(user["id"], last_login_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        auth.set_cookie(response, auth.start_session(st, user["id"]), s.secure_cookies)
        return auth.public_user(user)

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response):
        token = request.cookies.get(auth.COOKIE)
        if token:
            store(request).delete_session(auth.token_hash(token))
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    async def me(user: dict = Depends(auth.current_user)):
        return auth.public_user(user)

    @app.post("/api/me/password")
    async def change_password(body: PasswordIn, request: Request, user: dict = Depends(auth.current_user)):
        if not auth.verify_password(body.current, user["password_hash"]):
            raise HTTPException(400, "Current password is incorrect.")
        st = store(request)
        st.update_user(user["id"], password_hash=auth.hash_password(body.new))
        st.delete_user_sessions(user["id"])
        return {"ok": True, "detail": "Password changed. Please sign in again."}

    # ------------------------------------------------------------------ team: leads
    @app.get("/api/leads")
    async def list_leads(request: Request, limit: int = 300, user: dict = Depends(auth.current_user)):
        return store(request).list_leads(min(max(limit, 1), 1000))

    @app.get("/api/leads/{lead_id}")
    async def get_lead(lead_id: int, request: Request, user: dict = Depends(auth.current_user)):
        lead = store(request).get_lead(lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found.")
        st = store(request)
        return {**lead, "events": st.lead_events(lead_id), "llm_calls": st.llm_calls(lead_id),
                "agent_draft": st.get_agent_draft(lead_id)}

    @app.post("/api/leads/{lead_id}/agent-draft")
    async def agent_draft(lead_id: int, request: Request, user: dict = Depends(auth.current_user)):
        st = store(request)
        lead = st.get_lead(lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found.")
        if lead["is_spam"]:
            raise HTTPException(422, "Spam leads don't get a follow-up.")
        rate_limit(request, f"agent:{user['id']}", 12)
        d = await draft_followup(lead, effective(request))
        st.add_llm_calls(lead_id, d.trace)
        saved = st.save_agent_draft(lead_id, {k: v for k, v in d.as_dict().items() if k != "trace"})
        n_ok = sum(c["ok"] for c in d.checks)
        ev = st.add_event(lead_id, user["id"], "agent_draft",
                          f"AI follow-up drafted ({d.engine}) · {n_ok}/{len(d.checks)} safety checks passed"
                          + (" · model draft blocked" if d.blocked else ""))
        bus(request).publish("lead.event", ev)
        return {**saved, "llm_calls": st.llm_calls(lead_id)}

    @app.get("/api/ai/usage")
    async def ai_usage(request: Request, user: dict = Depends(auth.current_user)):
        return {**store(request).llm_usage(), "triage_engine": default_engine(s),
                "agent_engine": default_agent_engine(s)}

    @app.patch("/api/leads/{lead_id}")
    async def patch_lead(lead_id: int, body: LeadPatch, request: Request, user: dict = Depends(auth.current_user)):
        st = store(request)
        before = st.get_lead(lead_id)
        if not before:
            raise HTTPException(404, "Lead not found.")
        events = []
        assigned: int | None | str = "unset"
        if body.unassign:
            assigned = None
        elif body.assigned_to is not None:
            member = st.get_user(body.assigned_to)
            if not member or not member["active"]:
                raise HTTPException(422, "That team member doesn't exist.")
            assigned = member["id"]
        lead = st.update_lead(lead_id, status=body.status, assigned_to=assigned)
        if body.status and body.status != before["status"]:
            events.append(st.add_event(lead_id, user["id"], "status", f"{before['status']} → {body.status}"))
        if assigned != "unset" and assigned != before["assigned_to"]:
            events.append(st.add_event(lead_id, user["id"], "assigned",
                                       f"Assigned to {lead['assigned_name']}" if assigned else "Unassigned"))
        bus(request).publish("lead.updated", lead)
        for ev in events:
            bus(request).publish("lead.event", ev)
        return lead

    @app.post("/api/leads/{lead_id}/notes", status_code=201)
    async def add_note(lead_id: int, body: NoteIn, request: Request, user: dict = Depends(auth.current_user)):
        st = store(request)
        if not st.get_lead(lead_id):
            raise HTTPException(404, "Lead not found.")
        ev = st.add_event(lead_id, user["id"], "note", body.body.strip())
        bus(request).publish("lead.event", ev)
        return ev

    @app.post("/api/leads/{lead_id}/activity", status_code=201)
    async def add_activity(lead_id: int, body: ActivityIn, request: Request, user: dict = Depends(auth.current_user)):
        st = store(request)
        if not st.get_lead(lead_id):
            raise HTTPException(404, "Lead not found.")
        label = {"reply_copied": "Copied the drafted reply", "whatsapp_opened": "Opened WhatsApp reply",
                 "email_opened": "Opened email reply", "called": "Called the patient"}[body.type]
        ev = st.add_event(lead_id, user["id"], body.type, label)
        bus(request).publish("lead.event", ev)
        return ev

    @app.get("/api/stats")
    async def stats(request: Request, user: dict = Depends(auth.current_user)):
        return store(request).stats()

    @app.get("/api/stream")
    async def stream(request: Request, user: dict = Depends(auth.current_user)):
        b = bus(request)
        q = b.subscribe()

        async def gen():
            try:
                yield "retry: 3000\n\n"
                yield "event: hello\ndata: {}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        yield await asyncio.wait_for(q.get(), timeout=20)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                b.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ team: settings
    @app.get("/api/settings/clinic")
    async def get_clinic(request: Request, user: dict = Depends(auth.current_user)):
        c = clinic_from(store(request), s)
        return {"name": c.name, "city": c.city, "tone": c.tone, "services": c.services, "booking_link": c.booking_link}

    @app.put("/api/settings/clinic")
    async def put_clinic(body: ClinicIn, request: Request, user: dict = Depends(auth.require_admin)):
        data = body.model_dump()
        data["services"] = [x.strip()[:60] for x in data["services"] if x.strip()]
        if not data["services"]:
            raise HTTPException(422, "Add at least one service.")
        store(request).set_setting("clinic", data)
        bus(request).publish("settings.updated", data)
        return data

    @app.get("/api/integrations")
    async def integrations(request: Request, user: dict = Depends(auth.require_admin)):
        return {"webhook_url": f"{str(request.base_url).rstrip('/')}/api/webhook/lead",
                "webhook_secret": s.webhook_secret or None,
                "engine": default_engine(s),
                "slack": bool(s.slack_webhook_url)}

    @app.post("/api/demo/seed")
    async def demo_seed(request: Request, user: dict = Depends(auth.require_admin)):
        n = seed_demo(store(request), effective(request))
        bus(request).publish("leads.reload", {})
        return {"added": n}

    @app.delete("/api/demo")
    async def demo_clear(request: Request, user: dict = Depends(auth.require_admin)):
        n = store(request).delete_demo_leads()
        bus(request).publish("leads.reload", {})
        return {"removed": n}

    # ------------------------------------------------------------------ team: members
    @app.get("/api/team")
    async def team(request: Request, user: dict = Depends(auth.current_user)):
        return store(request).list_users()

    @app.post("/api/team", status_code=201)
    async def add_member(body: MemberIn, request: Request, user: dict = Depends(auth.require_admin)):
        st = store(request)
        if st.get_user_by_email(body.email):
            raise HTTPException(409, "Someone with that email is already on the team.")
        m = st.create_user(body.email, body.name, body.role, auth.hash_password(body.password))
        bus(request).publish("team.updated", {})
        return auth.public_user(m)

    @app.patch("/api/team/{member_id}")
    async def patch_member(member_id: int, body: MemberPatch, request: Request,
                           user: dict = Depends(auth.require_admin)):
        st = store(request)
        m = st.get_user(member_id)
        if not m:
            raise HTTPException(404, "Team member not found.")
        if m["role"] == "owner" and user["role"] != "owner":
            raise HTTPException(403, "Only the owner can change the owner account.")
        if m["id"] == user["id"] and (body.active is False or (body.role and body.role != user["role"])):
            raise HTTPException(400, "You can't deactivate or demote yourself.")
        fields: dict = {}
        if body.role and m["role"] != "owner":
            fields["role"] = body.role
        if body.active is not None:
            fields["active"] = int(body.active)
        if body.password:
            fields["password_hash"] = auth.hash_password(body.password)
        m = st.update_user(member_id, **fields)
        if body.active is False or body.password:
            st.delete_user_sessions(member_id)
        bus(request).publish("team.updated", {})
        return auth.public_user(m)

    # ------------------------------------------------------------------ errors & static
    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse({"detail": "Something went wrong on our side."}, status_code=500)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
