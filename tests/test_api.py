from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

CSRF = {"X-Requested-With": "ClinicPulse"}
OWNER = {"name": "Dana Owner", "email": "owner@example.com", "password": "correct-horse-1"}


@pytest.fixture
def make_client(tmp_path):
    def _make(**kw):
        s = replace(Settings(), db_path=tmp_path / "t.db", webhook_secret="s3cret", rate_limit_per_min=5, **kw)
        return TestClient(create_app(s))
    return _make


@pytest.fixture
def client(make_client):
    with make_client() as c:
        yield c


@pytest.fixture
def owner(client):
    r = client.post("/api/auth/setup", json={**OWNER, "demo_data": False}, headers=CSRF)
    assert r.status_code == 200, r.text
    return client


def enquire(c, **kw):
    body = {"name": "Sara Khan", "phone": "+971500000000", "message": "How much is Invisalign? Want to book this week."}
    return c.post("/api/public/enquiries", json={**body, **kw})


# ---------------------------------------------------------------- pages & public
def test_pages_health_and_headers(client):
    for path in ("/", "/login", "/setup", "/app"):
        assert client.get(path).status_code == 200
    assert client.head("/").status_code == 200
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/app"
    assert client.get("/api/health").json() == {"ok": True, "engine": "rules"}
    csp = client.get("/").headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "https://cdn.jsdelivr.net" in csp


def test_public_enquiry_hides_internal_triage(client):
    r = enquire(client)
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"ref", "message", "urgent"} and body["ref"].startswith("CP-") and not body["urgent"]
    emergency = enquire(client, message="My face is swelling after the filler and I can't breathe properly").json()
    assert emergency["urgent"] and "emergency" in emergency["message"].lower()


def test_public_validation_and_rate_limit(client):
    assert enquire(client, name="").status_code == 422
    assert enquire(client, email="not-an-email").status_code == 422
    codes = [enquire(client).status_code for _ in range(6)]
    assert codes[:5] == [201] * 5 and codes[-1] == 429


def test_public_clinic_profile(client):
    c = client.get("/api/public/clinic").json()
    assert c["name"] and "Dental implants" in c["services"] and "tone" not in c


# ---------------------------------------------------------------- auth
def test_team_api_requires_login(client):
    for path in ("/api/leads", "/api/stats", "/api/me", "/api/stream", "/api/team", "/api/settings/clinic"):
        assert client.get(path).status_code == 401, path
    assert client.get("/api/auth/status").json()["setup_required"] is True


def test_setup_once_then_login(client):
    assert client.post("/api/auth/setup", json={**OWNER, "password": "short"}).status_code == 422
    r = client.post("/api/auth/setup", json=OWNER)
    assert r.status_code == 200 and r.json()["role"] == "owner" and "password_hash" not in r.json()
    assert client.get("/api/leads").json()  # demo data was requested
    assert client.post("/api/auth/setup", json=OWNER).status_code == 409
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/auth/login", json={"email": OWNER["email"], "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "OWNER@example.com", "password": OWNER["password"]}).status_code == 200
    assert client.get("/api/me").json()["email"] == OWNER["email"]


def test_setup_token_enforced(make_client):
    with make_client(setup_token="tok-123") as c:
        assert c.get("/api/auth/status").json()["setup_token_required"] is True
        assert c.post("/api/auth/setup", json={**OWNER, "setup_token": "nope"}).status_code == 403
        assert c.post("/api/auth/setup", json={**OWNER, "setup_token": "tok-123"}).status_code == 200


def test_session_cookie_flags(client):
    r = client.post("/api/auth/setup", json=OWNER)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_writes_need_csrf_header(owner):
    enquire(owner)
    lid = owner.get("/api/leads").json()[0]["id"]
    assert owner.patch(f"/api/leads/{lid}", json={"status": "booked"}).status_code == 403
    assert owner.patch(f"/api/leads/{lid}", json={"status": "booked"}, headers=CSRF).status_code == 200


# ---------------------------------------------------------------- lead workflow + live sync
def test_lead_workflow_and_events(owner):
    bus = owner.app.state.bus
    q = bus.subscribe()
    ref = enquire(owner).json()["ref"]
    created = q.get_nowait()
    assert created.startswith("event: lead.created") and ref in created

    lead = owner.get("/api/leads").json()[0]
    assert lead["ref"] == ref and lead["treatment"] == "Invisalign / aligners" and lead["status"] == "new"
    me = owner.get("/api/me").json()

    up = owner.patch(f"/api/leads/{lead['id']}", json={"status": "contacted", "assigned_to": me["id"]}, headers=CSRF).json()
    assert up["status"] == "contacted" and up["assigned_name"] == "Dana Owner"
    assert q.get_nowait().startswith("event: lead.updated")
    assert owner.patch(f"/api/leads/{lead['id']}", json={"status": "nope"}, headers=CSRF).status_code == 422
    assert owner.patch(f"/api/leads/{lead['id']}", json={"assigned_to": 999}, headers=CSRF).status_code == 422

    note = owner.post(f"/api/leads/{lead['id']}/notes", json={"body": "Called, booked for 4pm"}, headers=CSRF)
    assert note.status_code == 201
    owner.post(f"/api/leads/{lead['id']}/activity", json={"type": "reply_copied"}, headers=CSRF)
    events = owner.get(f"/api/leads/{lead['id']}").json()["events"]
    assert [e["type"] for e in events] == ["created", "status", "assigned", "note", "reply_copied"]
    assert events[3]["user_name"] == "Dana Owner"

    owner.patch(f"/api/leads/{lead['id']}", json={"status": "booked"}, headers=CSRF)
    s = owner.get("/api/stats").json()
    assert s["booked"] == 1 and s["total"] == 1
    assert owner.get("/api/leads/9999").status_code == 404
    bus.unsubscribe(q)


def test_webhook_secret(owner):
    body = {"name": "Z", "message": "teeth whitening?", "source": "zapier"}
    assert owner.post("/api/webhook/lead", json=body).status_code == 401
    assert owner.post("/api/webhook/lead", json=body, headers={"X-Webhook-Secret": "wrong"}).status_code == 401
    r = owner.post("/api/webhook/lead", json=body, headers={"X-Webhook-Secret": "s3cret"})
    assert r.status_code == 201 and r.json()["ref"].startswith("CP-")
    assert owner.get("/api/leads").json()[0]["source"] == "zapier"
    assert owner.post("/api/webhook/lead", json={"name": "x"}, headers={"X-Webhook-Secret": "s3cret"}).status_code == 422


# ---------------------------------------------------------------- settings, team, roles
def test_settings_update_public_site_and_triage(owner):
    new = {"name": "Marina Dental", "city": "Abu Dhabi", "tone": "warm", "booking_link": "https://example.com/b",
           "services": ["Hydrafacial", "Dental implants"]}
    assert owner.put("/api/settings/clinic", json=new, headers=CSRF).status_code == 200
    pub = owner.get("/api/public/clinic").json()
    assert pub["name"] == "Marina Dental" and pub["services"] == ["Hydrafacial", "Dental implants"]
    enquire(owner, message="Do you do hydrafacial? price please")
    assert owner.get("/api/leads").json()[0]["treatment"] == "Hydrafacial"


def test_roles_and_member_management(owner, make_client):
    m = owner.post("/api/team", json={"name": "Sam Staff", "email": "staff@example.com", "role": "staff",
                                      "password": "temporary-pass-1"}, headers=CSRF)
    assert m.status_code == 201
    assert owner.post("/api/team", json={"name": "Dup", "email": "STAFF@example.com", "password": "temporary-pass-1"},
                      headers=CSRF).status_code == 409
    me = owner.get("/api/me").json()
    assert owner.patch(f"/api/team/{me['id']}", json={"active": False}, headers=CSRF).status_code == 400

    # a second browser, signed in as staff
    staff = TestClient(owner.app)
    assert staff.post("/api/auth/login", json={"email": "staff@example.com", "password": "temporary-pass-1"}).status_code == 200
    enquire(staff)
    lid = staff.get("/api/leads").json()[0]["id"]
    assert staff.patch(f"/api/leads/{lid}", json={"status": "contacted"}, headers=CSRF).status_code == 200
    assert staff.put("/api/settings/clinic", json={"name": "x", "city": "y", "tone": "z", "booking_link": "b", "services": ["a"]},
                     headers=CSRF).status_code == 403
    assert staff.post("/api/team", json={"name": "x", "email": "x@example.com", "password": "temporary-pass-1"},
                      headers=CSRF).status_code == 403

    # owner deactivates staff -> their session ends immediately
    assert owner.patch(f"/api/team/{m.json()['id']}", json={"active": False}, headers=CSRF).status_code == 200
    assert staff.get("/api/leads").status_code == 401
    assert staff.post("/api/auth/login", json={"email": "staff@example.com", "password": "temporary-pass-1"}).status_code == 401


def test_change_password(owner):
    assert owner.post("/api/me/password", json={"current": "wrong-one", "new": "brand-new-pass-1"}, headers=CSRF).status_code == 400
    assert owner.post("/api/me/password", json={"current": OWNER["password"], "new": "brand-new-pass-1"}, headers=CSRF).status_code == 200
    assert owner.get("/api/me").status_code == 401  # all sessions revoked
    assert owner.post("/api/auth/login", json={"email": OWNER["email"], "password": "brand-new-pass-1"}).status_code == 200


def test_demo_data_add_and_remove(owner):
    enquire(owner)
    assert owner.post("/api/demo/seed", headers=CSRF).json()["added"] == 8
    leads = owner.get("/api/leads").json()
    assert len(leads) == 9 and sum(l["is_demo"] for l in leads) == 8
    assert owner.delete("/api/demo", headers=CSRF).json()["removed"] == 8
    left = owner.get("/api/leads").json()
    assert len(left) == 1 and not left[0]["is_demo"]


def test_agent_draft_endpoint_is_grounded_and_traced(owner):
    enquire(owner)
    lead = owner.get("/api/leads").json()[0]
    assert owner.post(f"/api/leads/{lead['id']}/agent-draft").status_code == 403   # CSRF header required
    r = owner.post(f"/api/leads/{lead['id']}/agent-draft", headers=CSRF)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["engine"] == "template" and all(c["ok"] for c in d["checks"]) and "AED" in d["reply"]
    full = owner.get(f"/api/leads/{lead['id']}").json()
    assert full["agent_draft"]["reply"] == d["reply"] and full["route"] == "rules"
    assert any(e["type"] == "agent_draft" for e in full["events"])
    usage = owner.get("/api/ai/usage").json()
    assert usage["triage_engine"] == "rules" and usage["agent_engine"] == "template"


def test_agent_refuses_spam(owner):
    enquire(owner, message="We offer SEO services and backlinks, reply for a quote")
    lead = owner.get("/api/leads").json()[0]
    assert lead["is_spam"]
    assert owner.post(f"/api/leads/{lead['id']}/agent-draft", headers=CSRF).status_code == 422
