"""M5: HTTP API, Twilio signature validation, mock-reply flow."""

from __future__ import annotations

import httpx
import pytest

from app.agent.fake import FakeLLM
from app.api.common import get_wf_deps
from app.main import app
from app.sms.twilio import compute_signature, validate_signature
from tests.conftest import T0
from tests.test_workflow import make_deps, smart_responder, world


@pytest.fixture
async def client(session_factory):
    clock = [T0]
    deps = make_deps(
        clock,
        llm=FakeLLM(responder=smart_responder()),
        twilio_auth_token="secret",
        public_base_url="https://shiftfill.example",
    )
    app.dependency_overrides[get_wf_deps] = lambda: deps
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        c.deps = deps  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


async def test_full_flow_over_http(client, session):
    _, _, visit, _ = await world(session)
    r = await client.post("/incidents", json={"text": "cant make mrs rao 9am, fever"})
    assert r.status_code == 201, r.text
    inc = r.json()
    assert inc["status"] == "AWAITING_APPROVAL" and inc["visit"]["id"] == visit.id
    assert inc["needs_attention"] and inc["llm_calls"] >= 3 and inc["tokens_total"] > 0
    assert {e["step"] for e in inc["events"]} >= {"parse", "rank", "draft"}

    listed = (await client.get("/incidents", params={"status": "AWAITING_APPROVAL"})).json()
    assert [i["id"] for i in listed] == [inc["id"]]

    first = inc["offers"][0]
    r = await client.post(
        f"/incidents/{inc['id']}/approve-batch",
        json={"edits": {str(first["id"]): "Custom text, reply YES or NO"}},
    )
    assert r.status_code == 200 and r.json()["status"] == "OFFERING"
    assert (await client.post(f"/incidents/{inc['id']}/approve-batch", json={})).status_code == 409

    # The worker would send these; run the job inline.
    from app.agent import orchestrator as wf

    for args in client.deps.queue.pop("send_offers"):
        await wf.send_offers(session, client.deps, *args)

    r = await client.post(
        "/dev/mock-reply", json={"phone": first["caregiver_phone"], "body": "yes"}
    )
    assert r.json()["accept"] == "ACCEPTED"
    detail = (await client.get(f"/incidents/{inc['id']}")).json()
    assert detail["status"] == "FILLED" and not detail["needs_attention"]
    assert detail["offers"][0]["draft_text"] == "Custom text, reply YES or NO"

    msgs = (await client.get("/messages", params={"phone": first["caregiver_phone"]})).json()
    assert [m["direction"] for m in msgs][-1] == "OUT"
    visits = (await client.get("/visits", params={"date": "2026-01-06"})).json()
    assert visits[0]["status"] == "FILLED"


async def test_confirm_endpoint_409(client, session):
    await world(session)
    r = await client.post("/incidents", json={"text": "cant make mrs rao"})
    r2 = await client.post(f"/incidents/{r.json()['id']}/confirm", json={"visit_id": 1})
    assert r2.status_code == 409


async def test_404(client):
    assert (await client.get("/incidents/999")).status_code == 404


def test_twilio_signature_known_vector():
    # Expected value cross-checked against twilio.request_validator.RequestValidator.
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+12349013030",
        "Digits": "1234",
        "From": "+12349013030",
        "To": "+18005551212",
    }
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    sig = compute_signature("12345", url, params)
    assert sig == "0/KCTR6DLpKmkAf8muzZqo1nDgQ="
    assert validate_signature("12345", url, params, sig)
    assert not validate_signature("12345", url, {**params, "Digits": "9"}, sig)
    assert not validate_signature("12345", url, params, None)


async def test_twilio_webhook_rejects_bad_signature(client):
    r = await client.post(
        "/webhooks/twilio/inbound",
        data={"MessageSid": "SM1", "From": "+1", "Body": "yes"},
        headers={"X-Twilio-Signature": "nope"},
    )
    assert r.status_code == 403


async def test_twilio_webhook_is_idempotent(client, session):
    data = {"MessageSid": "SMabc", "From": "+15550009999", "Body": "yes"}
    sig = compute_signature("secret", "https://shiftfill.example/webhooks/twilio/inbound", data)
    for _ in range(2):  # Twilio retries
        r = await client.post(
            "/webhooks/twilio/inbound", data=data, headers={"X-Twilio-Signature": sig}
        )
        assert r.status_code == 200 and "<Response>" in r.text
    assert len(client.deps.queue.pop("process_inbound")) == 1
