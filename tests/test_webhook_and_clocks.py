import importlib
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class RecordingTransport:
    def __init__(self):
        self.messages = []

    @property
    def channel_name(self):
        return "telegram"

    def send_text(
        self,
        recipient_id,
        text,
        last_inbound_at=None,
        now=None,
    ):
        self.messages.append((recipient_id, text))

    def send_approved_template(
        self,
        recipient_id,
        template_name,
        params,
        fallback_text,
    ):
        self.messages.append((recipient_id, fallback_text))


@pytest.fixture
def pilot(monkeypatch, tmp_path):
    db_path = tmp_path / "test_pilot.db"
    monkeypatch.setenv("PILOT_DB_PATH", str(db_path))
    monkeypatch.setenv("PILOT_DRY_RUN", "true")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test-secret")
    monkeypatch.setenv("ASSOCIATE_TELEGRAM_CHAT_ID", "100")
    monkeypatch.setenv("ASSOCIATE_NAME", "Marcus")
    monkeypatch.setenv("AGENCY_NAME", "PropNex Realty")
    monkeypatch.setenv("CEA_REG_NO", "R012345A")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    sys.modules.pop("main", None)
    main = importlib.import_module("main")

    transport = RecordingTransport()
    associate_pushes = []

    def record_associate_push(lead_id, summary_text):
        associate_pushes.append((lead_id, summary_text))
        main.store.append_audit(
            lead_id=lead_id,
            event_type="ASSOCIATE_PUSH",
            state_after="PUSHED",
            flags=[],
            detail={"preview": summary_text[:240]},
        )

    main.transport = transport
    main.push_to_associate = record_associate_push
    main.engine = main.AuditedLeadCoordinatorEngine(
        config=main.cfg,
        transport=transport,
        send_associate_push=record_associate_push,
        store=main.store,
    )
    main.engine.interpreter = main.GeminiStructuredInterpreter(
        model_name="gemini-2.5-flash",
    )
    main.worker = main.EscalationAndNurtureWorker(
        config=main.cfg,
        transport=transport,
        send_associate_push=record_associate_push,
        save_lead=main.store.save_lead,
    )

    with TestClient(main.app) as client:
        yield {
            "main": main,
            "client": client,
            "transport": transport,
            "associate_pushes": associate_pushes,
        }


def webhook_payload(update_id, chat_id, text="", **message_fields):
    message = {
        "chat": {"id": chat_id},
        "from": {"first_name": "Test", "last_name": "Lead"},
        "text": text,
    }
    message.update(message_fields)
    return {"update_id": update_id, "message": message}


def secret_headers():
    return {"X-Telegram-Bot-Api-Secret-Token": "test-secret"}


def test_invalid_webhook_secret_returns_401(pilot):
    response = pilot["client"].post(
        "/telegram/webhook",
        json=webhook_payload(1, 200, "hello"),
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid Telegram webhook secret token."


def test_duplicate_update_id_is_suppressed(pilot):
    payload = webhook_payload(2, 201, "I am looking for a 4-room HDB")

    first = pilot["client"].post(
        "/telegram/webhook",
        json=payload,
        headers=secret_headers(),
    )
    sent_after_first = list(pilot["transport"].messages)

    second = pilot["client"].post(
        "/telegram/webhook",
        json=payload,
        headers=secret_headers(),
    )

    assert first.status_code == 200
    assert first.json()["replied"] is True
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert pilot["transport"].messages == sent_after_first


def test_document_attachment_routes_document_block_and_associate_push(pilot):
    main = pilot["main"]
    response = pilot["client"].post(
        "/telegram/webhook",
        json=webhook_payload(3, 202, "Please check this", document={"file_id": "doc-1"}),
        headers=secret_headers(),
    )

    assert response.status_code == 200
    assert response.json()["lead_id"] == "202"
    assert response.json()["state"] == "AWAITING_ASSOCIATE"
    assert "pii_shared" in response.json()["flags"]
    assert pilot["transport"].messages[-1][1].startswith("Please don't send documents here")

    lead = main.store.load_lead("202")
    assert lead.pii_shared is True
    assert pilot["associate_pushes"]
    lead_id, summary = pilot["associate_pushes"][-1]
    assert lead_id == "202"
    assert "HANDOFF" in summary
    assert "Flags:" in summary


@pytest.mark.parametrize(
    ("update_id", "chat_id", "text", "expected_flag", "expected_state"),
    [
        (4, 203, "S 1234567 A", "pii_shared", "AWAITING_ASSOCIATE"),
        (5, 204, "my dad died", "sensitive:bereavement", "MANUAL_OWNED"),
        (6, 205, "minimum-occupation period", "legal:MOP", "AWAITING_ASSOCIATE"),
    ],
)
def test_sensitive_and_legal_routing(
    pilot,
    update_id,
    chat_id,
    text,
    expected_flag,
    expected_state,
):
    main = pilot["main"]
    response = pilot["client"].post(
        "/telegram/webhook",
        json=webhook_payload(update_id, chat_id, text),
        headers=secret_headers(),
    )

    assert response.status_code == 200
    assert expected_flag in response.json()["flags"]
    assert response.json()["state"] == expected_state

    lead = main.store.load_lead(str(chat_id))
    assert lead is not None
    assert expected_flag in lead.flags
    assert lead.state.value == expected_state

    if expected_flag == "pii_shared":
        assert pilot["transport"].messages[-1][1].startswith("Please don't send documents here")
    elif expected_flag == "sensitive:bereavement":
        assert pilot["transport"].messages[-1][1].startswith("I'm very sorry for your loss")
    else:
        assert "MOP" in pilot["transport"].messages[-1][1]


def test_gemini_interpreter_falls_back_when_api_key_unset(pilot, monkeypatch):
    main = pilot["main"]
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    interpreter = main.GeminiStructuredInterpreter()
    lead = main.LeadRecord(lead_id="fallback", lead_name="Fallback")

    assert interpreter.client is None
    plan = interpreter.turn("buying a condo in Tampines", lead)
    expected = main.HardenedHeuristicInterpreter().turn(
        "buying a condo in Tampines",
        lead,
    )
    assert plan == expected


def test_called_command_sets_state_and_stops_clocks(pilot):
    main = pilot["main"]
    now = datetime.now(main.SGT)
    lead = main.LeadRecord(
        lead_id="206",
        lead_name="Called Lead",
        state=main.LeadState.AWAITING_ASSOCIATE,
        p0_live_request_active=True,
        p0_started_at=now,
        flag_at=now,
        promise_clock_started_at=now,
    )
    lead.flags.append("live_request")
    main.store.save_lead(lead)

    response = pilot["client"].post(
        "/telegram/webhook",
        json=webhook_payload(7, 100, "/called 206"),
        headers=secret_headers(),
    )

    assert response.status_code == 200
    assert response.json()["associate_command"] is True

    updated = main.store.load_lead("206")
    assert updated is not None
    assert updated.state == main.LeadState.CALLED
    assert updated.p0_live_request_active is False
    assert updated.lead_id not in {active.lead_id for active in main.store.list_active_clock_leads()}

    events = main.worker.tick(updated, now=now + timedelta(hours=72))
    assert events == []
