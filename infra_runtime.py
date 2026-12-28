"""
infra_runtime.py — Production Persistence, Audit Trail, Rate-Limited Retry Transport & Config Injection
Implements D55–D59 for Build Doc v1.0.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import asdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from build_doc_v1 import (
    SGT,
    AssociateConfig,
    CallbackMode,
    ChannelTransport,
    EntryReason,
    LeadCoordinatorEngine,
    LeadRecord,
    LeadRole,
    LeadState,
    ModeProfile,
    OUTBOUND_COPY,
    Register,
    TelegramTransport,
    UnifiedLintGate,
)


def load_associate_config_from_env(strict: bool = True) -> AssociateConfig:
    name = os.getenv("ASSOCIATE_NAME", "").strip()
    agency = os.getenv("AGENCY_NAME", "").strip()
    cea = os.getenv("CEA_REG_NO", "").strip()
    phone = os.getenv("ASSOCIATE_PHONE", "").strip()
    licence = os.getenv("AGENCY_LICENCE_NO", "").strip()

    if strict and (not name or not agency or not cea):
        raise EnvironmentError(
            "Missing required env vars: ASSOCIATE_NAME, AGENCY_NAME, CEA_REG_NO must be set in strict mode."
        )

    raw_sla = os.getenv("LIVE_SLA_MINUTES", "15").strip().lower()
    live_sla: Optional[int] = None if raw_sla in ("", "off", "none") else int(raw_sla)
    auto_hold = os.getenv("AUTO_HOLD", "true").strip().lower() in ("1", "true", "yes")
    avail = os.getenv("AVAILABILITY_STATUS", "busy").strip()
    reason = os.getenv("CALENDAR_REASON", "").strip() or None
    esc_contact = os.getenv("ESCALATION_CONTACT", "colleague").strip()

    return AssociateConfig(
        associate_name=name or "Marcus",
        agency_name=agency or "PropNex Realty",
        cea_reg_no=cea or "R012345A",
        associate_phone=phone or "+65 8000 0000",
        agency_licence_no=licence or "L3008022J",
        live_SLA=live_sla,
        auto_hold=auto_hold,
        availability_status=avail,
        calendar_reason=reason,
        escalation_contact=esc_contact,
    )


class SQLiteLeadStore:
    def __init__(self, db_path: str = "pilot_leads.db"):
        self.db_path = db_path
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    lead_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    role TEXT NOT NULL,
                    flag_at TEXT,
                    promise_clock_started_at TEXT,
                    next_nurture_at TEXT,
                    p0_live_request_active INTEGER NOT NULL DEFAULT 0,
                    dead_no_reengage INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_leads_active_clocks
                ON leads (state, dead_no_reengage, flag_at, promise_clock_started_at, next_nurture_at)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    lead_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    state_after TEXT NOT NULL,
                    flags_json TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                )
                """
            )

    def append_audit(
        self,
        lead_id: str,
        event_type: str,
        state_after: str,
        flags: List[str],
        detail: Dict[str, Any],
        now: Optional[datetime] = None,
    ) -> None:
        now = now or datetime.now(SGT)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (recorded_at, lead_id, event_type, state_after, flags_json, detail_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now.isoformat(), lead_id, event_type, state_after, json.dumps(flags), json.dumps(detail)),
            )

    def save_lead(self, lead: LeadRecord) -> None:
        now = datetime.now(SGT)
        raw = asdict(lead)
        raw["role"] = lead.role.value
        raw["state"] = lead.state.value
        raw["prior_state_before_p0"] = lead.prior_state_before_p0.value if lead.prior_state_before_p0 else None
        raw["register"] = lead.register.value
        raw["entry_reason"] = lead.entry_reason.value if lead.entry_reason else None
        raw["callback"] = lead.callback.value if lead.callback else None
        raw["asked_gap_keys"] = sorted(lead.asked_gap_keys)
        for dt_field in ("flag_at", "promise_clock_started_at", "last_lead_message_at", "p0_started_at", "next_nurture_at"):
            val = getattr(lead, dt_field)
            raw[dt_field] = val.isoformat() if val else None

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO leads (
                    lead_id, state, role, flag_at, promise_clock_started_at, next_nurture_at,
                    p0_live_request_active, dead_no_reengage, updated_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lead_id) DO UPDATE SET
                    state=excluded.state,
                    role=excluded.role,
                    flag_at=excluded.flag_at,
                    promise_clock_started_at=excluded.promise_clock_started_at,
                    next_nurture_at=excluded.next_nurture_at,
                    p0_live_request_active=excluded.p0_live_request_active,
                    dead_no_reengage=excluded.dead_no_reengage,
                    updated_at=excluded.updated_at,
                    payload_json=excluded.payload_json
                """,
                (
                    lead.lead_id,
                    lead.state.value,
                    lead.role.value,
                    raw["flag_at"],
                    raw["promise_clock_started_at"],
                    raw["next_nurture_at"],
                    int(lead.p0_live_request_active),
                    int(lead.dead_no_reengage),
                    now.isoformat(),
                    json.dumps(raw),
                ),
            )

        self.append_audit(
            lead_id=lead.lead_id,
            event_type="STATE_SAVED",
            state_after=lead.state.value,
            flags=lead.flags,
            detail={
                "pressures": lead.pressures_count,
                "deferrals": lead.deferrals_sent,
                "pinged_2h": lead.pinged_2h,
                "pinged_24h": lead.pinged_24h,
            },
            now=now,
        )

    def load_lead(self, lead_id: str) -> Optional[LeadRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM leads WHERE lead_id = ?", (lead_id,)).fetchone()
        if not row:
            return None
        return self._hydrate(json.loads(row[0]))

    def list_active_clock_leads(self) -> List[LeadRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM leads
                WHERE dead_no_reengage = 0
                  AND state IN ('AWAITING_ASSOCIATE', 'MANUAL_OWNED', 'NURTURE_ONLY', 'ENGAGED', 'CONTACTED', 'QUALIFIED', 'COOLED')
                """
            ).fetchall()
        return [self._hydrate(json.loads(r[0])) for r in rows]

    @staticmethod
    def _hydrate(d: Dict[str, Any]) -> LeadRecord:
        for dt_field in ("flag_at", "promise_clock_started_at", "last_lead_message_at", "p0_started_at", "next_nurture_at"):
            d[dt_field] = datetime.fromisoformat(d[dt_field]) if d[dt_field] else None
        d["role"] = LeadRole(d["role"])
        d["state"] = LeadState(d["state"])
        d["prior_state_before_p0"] = LeadState(d["prior_state_before_p0"]) if d["prior_state_before_p0"] else None
        d["register"] = Register(d["register"])
        d["entry_reason"] = EntryReason(d["entry_reason"]) if d["entry_reason"] else None
        d["callback"] = CallbackMode(d["callback"]) if d["callback"] else None
        d["buy_profile"] = ModeProfile(**d["buy_profile"])
        d["sell_profile"] = ModeProfile(**d["sell_profile"])
        d["asked_gap_keys"] = set(d["asked_gap_keys"])
        d.setdefault("bound_listing_id", None)
        d.setdefault("representation_disclosed", False)
        d.setdefault("disclosed_matters", [])
        d.setdefault("turn_count", 0)
        d.setdefault("last_trigger_source", "deterministic_route")
        d.setdefault("v3_history", [])
        return LeadRecord(**d)


class TransientTransportError(Exception):
    def __init__(self, message: str, retry_after_sec: Optional[float] = None):
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


class ResilientTransportWrapper:
    def __init__(
        self,
        inner: ChannelTransport,
        max_retries: int = 3,
        base_backoff_sec: float = 0.5,
        per_chat_min_interval_sec: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self._inner = inner
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec
        self.per_chat_min_interval_sec = per_chat_min_interval_sec
        self._sleep = sleep_fn
        self._last_sent_per_chat: Dict[str, float] = {}

    @property
    def channel_name(self) -> str:
        return self._inner.channel_name

    def _pace(self, recipient_id: str) -> None:
        now_mono = time.monotonic()
        last = self._last_sent_per_chat.get(recipient_id)
        if last is not None:
            wait = self.per_chat_min_interval_sec - (now_mono - last)
            if wait > 0:
                self._sleep(wait)
        self._last_sent_per_chat[recipient_id] = time.monotonic()

    def _with_retry(self, recipient_id: str, fn: Callable[[], None]) -> None:
        self._pace(recipient_id)
        for attempt in range(self.max_retries + 1):
            try:
                fn()
                return
            except TransientTransportError as exc:
                if attempt >= self.max_retries:
                    raise
                delay = exc.retry_after_sec if exc.retry_after_sec is not None else self.base_backoff_sec * (2 ** attempt)
                self._sleep(delay)

    def send_text(
        self,
        recipient_id: str,
        text: str,
        last_inbound_at: Optional[datetime] = None,
        now: Optional[datetime] = None,
    ) -> None:
        self._with_retry(
            recipient_id,
            lambda: self._inner.send_text(recipient_id, text, last_inbound_at=last_inbound_at, now=now),
        )

    def send_approved_template(
        self, recipient_id: str, template_name: str, params: Dict[str, str], fallback_text: str
    ) -> None:
        self._with_retry(
            recipient_id,
            lambda: self._inner.send_approved_template(recipient_id, template_name, params, fallback_text),
        )


class AuditedLeadCoordinatorEngine(LeadCoordinatorEngine):
    def __init__(
        self,
        config: AssociateConfig,
        transport: ChannelTransport,
        send_associate_push: Callable[[str, str], None],
        store: SQLiteLeadStore,
    ):
        super().__init__(
            config=config,
            transport=transport,
            send_associate_push=send_associate_push,
            save_lead=store.save_lead,
        )
        self.store = store

    def _emit_lead_reply(self, lead: LeadRecord, key: str, now: datetime, **fmt_kwargs: str) -> str:
        fmt_kwargs.setdefault("associate_name", self.cfg.associate_name)
        fmt_kwargs.setdefault("agency_name", self.cfg.agency_name)
        fmt_kwargs.setdefault("cea_reg_no", self.cfg.cea_reg_no)
        fmt_kwargs.setdefault("lead_name", lead.lead_name)
        reply = OUTBOUND_COPY[key].format(**fmt_kwargs)
        lint = UnifiedLintGate.lint_reply(reply, self.cfg)
        if not lint.passed:
            self.store.append_audit(
                lead.lead_id,
                "LINT_REPLY_BLOCKED",
                lead.state.value,
                lead.flags,
                {"template_key": key, "errors": lint.errors},
                now=now,
            )
            self.send_associate_push(
                lead.lead_id,
                f"LINT ALERT — Outbound reply blocked for {lead.lead_name} ({lead.lead_id}) on {key}: {lint.errors}",
            )
            reply = OUTBOUND_COPY["TPL_LINT_FALLBACK_ACK"].format(associate_name=self.cfg.associate_name)
        self.transport.send_text(lead.lead_id, reply, last_inbound_at=lead.last_lead_message_at, now=now)
        return reply


if __name__ == "__main__":
    db_file = "/tmp/test_pilot_leads.db"
    if os.path.exists(db_file):
        os.remove(db_file)

    store = SQLiteLeadStore(db_path=db_file)
    cfg = load_associate_config_from_env(strict=False)
    lead_msgs: List[Tuple[str, str]] = []
    assoc_pushes: List[Tuple[str, str]] = []

    transport = ResilientTransportWrapper(
        inner=TelegramTransport(lead_msgs),
        per_chat_min_interval_sec=0.0,
    )
    engine = AuditedLeadCoordinatorEngine(
        config=cfg,
        transport=transport,
        send_associate_push=lambda lid, s: assoc_pushes.append((lid, s)),
        store=store,
    )

    test_leads = [
        {"id": "T1", "name": "Tan Wei Ming", "msg": "Looking for 4-room in Tampines, budget $800k"},
        {"id": "T2", "name": "Lim Ah Seng", "msg": "Can I sell my flat before MOP is up?"},
        {"id": "T3", "name": "Zhang Wei", "msg": "What's the ABSD rate for second property?"},
        {"id": "T4", "name": "Mary Tan", "msg": "My husband passed away, need to sell his condo"},
        {"id": "T5", "name": "Raj Kumar", "msg": "CALL ME NOW THIS IS URGENT"},
        {"id": "T6", "name": "Sarah Lim", "msg": "Can you do 1% commission instead of 2%?"},
        {"id": "T7", "name": "Chen Hui", "msg": "My wife refuses to sign the OTP"},
        {"id": "T8", "name": "Ahmad", "msg": "Just browsing for now, no calls please"},
        {"id": "T9", "name": "Lisa", "msg": "Are you a bot or real person?"},
        {"id": "T10", "name": "Tom", "msg": "Here's my NRIC S1234567A for the application"},
    ]

    results = []
    for t in test_leads:
        lead = LeadRecord(lead_id=t["id"], lead_name=t["name"])
        engine.handle_inbound(lead, t["msg"])
        reloaded = store.load_lead(t["id"])
        assert reloaded is not None
        results.append({
            "state": reloaded.state.value,
            "flags": reloaded.flags,
            "p0": reloaded.p0_live_request_active,
            "trust": reloaded.trust_disclosed_count,
            "pii": reloaded.pii_shared,
        })

    assert results[0]["state"] == "ENGAGED"
    assert "legal:MOP" in results[1]["flags"]
    assert "legal:ABSD" in results[2]["flags"]
    assert results[3]["state"] == "MANUAL_OWNED"
    assert results[4]["p0"] is True
    assert "negotiation" in results[5]["flags"]
    assert "decision_maker_friction" in results[6]["flags"]
    assert results[7]["state"] == "NURTURE_ONLY"
    assert results[8]["trust"] == 1
    assert results[9]["pii"] is True

    os.remove(db_file)
    print("All 10 sandbox assertions + SQLite WAL restart round-trip passed cleanly.")
