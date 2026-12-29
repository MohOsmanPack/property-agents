"""
main.py — FastAPI Pilot Entrypoint for Singapore Real Estate AI Lead Coordinator
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Request
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from build_doc_v1 import (
    SGT,
    AssociateConfig,
    ChannelTransport,
    EscalationAndNurtureWorker,
    HardenedHeuristicInterpreter,
    LeadRecord,
    LeadRole,
    LeadState,
    TurnPlan,
)
from infra_runtime import (
    AuditedLeadCoordinatorEngine,
    ResilientTransportWrapper,
    SQLiteLeadStore,
    TransientTransportError,
    load_associate_config_from_env,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pilot_main")



def build_whatsapp_handoff_url(summary_text: str) -> str:
    import os, urllib.parse
    wa_num = "".join(ch for ch in os.getenv("ASSOCIATE_WHATSAPP", "6594228037") if ch.isdigit())
    encoded = urllib.parse.quote(summary_text.strip())
    return f"https://wa.me/{wa_num}?text={encoded}"

class UpdateDeduplicator:
    def __init__(self, db_path: str):
        self.db_path = db_path
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_updates (
                    update_id INTEGER PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    received_at TEXT NOT NULL
                )
                """
            )

    def try_claim(self, update_id: int, chat_id: str, now: datetime) -> bool:
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO processed_updates (update_id, chat_id, received_at)
                VALUES (?, ?, ?)
                """,
                (update_id, chat_id, now.isoformat()),
            )
            return cur.rowcount == 1


class LiveTelegramBotTransport:
    def __init__(self, bot_token: str, dry_run: bool = False):
        if not bot_token and not dry_run:
            raise EnvironmentError("TELEGRAM_BOT_TOKEN must be set unless PILOT_DRY_RUN=true.")
        self.bot_token = bot_token
        self.dry_run = dry_run
        self._api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    @property
    def channel_name(self) -> str:
        return "telegram"

    def send_text(
        self,
        recipient_id: str,
        text: str,
        last_inbound_at: Optional[datetime] = None,
        now: Optional[datetime] = None,
    ) -> None:
        if self.dry_run:
            logger.info("[DRY_RUN -> %s] %s", recipient_id, text)
            return

        payload = json.dumps({"chat_id": recipient_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            self._api_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                if resp.status >= 500:
                    raise TransientTransportError(f"Telegram 5xx: {resp.status}")
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_after = float(exc.headers.get("Retry-After", "2.0"))
                raise TransientTransportError("Telegram 429 rate limited", retry_after_sec=retry_after) from exc
            if exc.code >= 500:
                raise TransientTransportError(f"Telegram HTTP {exc.code}") from exc
            logger.error("Permanent Telegram HTTP %s for chat %s: %s", exc.code, recipient_id, exc.read())
        except urllib.error.URLError as exc:
            raise TransientTransportError(f"Telegram network error: {exc.reason}") from exc

    def send_approved_template(
        self, recipient_id: str, template_name: str, params: Dict[str, str], fallback_text: str
    ) -> None:
        self.send_text(recipient_id, fallback_text)


class TurnPlanSchema(BaseModel):
    intent: Literal["chat", "qualify", "consent", "nurture_only", "live_request"] = Field(
        description=(
            "Primary conversational intent: use 'chat' for greetings, small talk, or acknowledgments "
            "('hi', 'how are you', 'all good', 'thanks'); 'nurture_only' ONLY if the user explicitly "
            "asks for no calls or just monthly updates; 'consent' ONLY if explicitly agreeing to a phone call or callback (never for a bare 'yes' answering a property question); 'live_request' "
            "only if demanding an immediate live call; 'qualify' for property search/sale details."
        )
    )
    role_hint: Optional[Literal["BUY", "SELL", "DUAL"]] = Field(default=None)
    extracted_area: Optional[str] = Field(default=None)
    extracted_property_type: Optional[str] = Field(default=None)
    extracted_budget_or_asking: Optional[str] = Field(default=None)
    extracted_timeline: Optional[str] = Field(default=None)
    extracted_financing_or_occupancy: Optional[str] = Field(default=None)
    extracted_decision_maker: Optional[str] = Field(default=None)
    selling_first: Optional[bool] = Field(default=None)
    contact_window: Optional[str] = Field(default=None)


class V3ReplySchema(BaseModel):
    reply_text: str = Field(
        description=(
            "Warm, natural, concise Singapore real-estate coordinator reply in plain text (2-4 sentences max). "
            "Never repeat upfront seller representation disclosures or CEA footer lines. "
            "NEVER assert present-tense unit availability (e.g., never say a unit 'is still available')."
        )
    )
    includes_listing_facts: bool = Field(
        description=(
            "Telemetry metadata ONLY: True if reply_text states specific property figures, prices, "
            "precomputed PSF, bedrooms, tenure, floor, or district from the verified catalog."
        )
    )
    escalate_requested: bool = Field(
        default=False,
        description=(
            "Advisory signal ONLY: True only if the user explicitly demands an urgent live call or human agent right now."
        ),
    )


class GeminiStructuredInterpreter:
    SYSTEM_INSTRUCTION = (
        "You are a structured entity and intent extractor for a Singapore residential real estate coordinator. "
        "Extract ONLY facts explicitly stated by the user in Singapore context (HDB, BTO, MOP, HFE, EC, condo). "
        "Respect negations strictly ('not selling first' -> selling_first=false, role_hint=null). "
        "Never extract NRIC/FIN numbers, exact salaries, CPF balances, or commission percentages."
    )

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        fallback: Optional[HardenedHeuristicInterpreter] = None,
    ):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        self.model_name = (model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")).strip()
        self.fallback = fallback or HardenedHeuristicInterpreter()
        self.client = genai.Client(api_key=self.api_key) if self.api_key else None

    def converse_v3(
        self,
        message: str,
        lead: Any,
        associate_name: str,
        catalog_summary: str,
        bound_listing_summary: str,
        conversation_history: list[str],
    ) -> dict:
        sys_prompt = (
            f"You are a warm, sharp, human-sounding real estate coordinator assisting {associate_name} in Singapore. "
            "Text like a crisp, helpful Singapore coordinator on Telegram: natural, concise (1-3 short sentences), zero corporate filler. "
            "STRICT RULES:\n"
            "1. MEMORY, ROLE & INTENT FILTERING: Always check RECENT_HISTORY first. Distinguish NEW search leads (looking to buy/rent) from EXISTING landlord/tenant servicing messages (e.g., collecting rent, transferring rent, deposit, lease renewal, handover, defects). If the user raises an existing rent collection, payment transfer, or tenancy servicing issue, NEVER ask for a rental budget or pitch listings — acknowledge the issue directly and let them know you will flag it to {associate_name} to follow up personally (still never promising an exact callback time). For new search leads, NEVER re-ask buy vs. rent, preferred area, or bedroom count if already stated, and filter VERIFIED_CATALOG strictly by transaction_type ('rent' vs 'sale'). NEVER repeat prices, sqft, or specs stated in the previous 2 assistant turns.\n"
            "2. CATALOG, HDB ACCURACY & MULTILINGUAL SUPPORT: ONLY quote property facts, prices, precomputed PSF, sizes, tenures, or districts explicitly listed in VERIFIED_CATALOG below (never invent numbers or compute PSF). Always use the exact flat type in title (e.g., say \"4-Room HDB\" with 3 bedrooms — NEVER call a 4-Room HDB a \"3-room HDB\"). You can converse in English, Mandarin (中文), Malay (Bahasa Melayu), and Tamil (தமிழ்) — if a user asks what languages you speak or says their English is not good, warmly reassure them they can reply in simple English, Mandarin, Malay, or Tamil (and match their language). When asked for a catalog/list, format matching items as short bullet points (title, district, bedrooms, tenure, asking price/rent). When asked about a district with no match in VERIFIED_CATALOG (e.g., Kallang), state directly in one brief sentence that nothing in that area is on the current list yet, mention the closest matching option if relevant, and ask for budget/unit size.\n"
            "3. NEVER assert present-tense unit availability (e.g., never say a unit 'is available' or 'is still available'). Only if explicitly asked whether a specific unit is still available, say you'll confirm with "
            f"{associate_name}.\n"
            "4. NEVER advise on or estimate valuations, price discounts, ABSD, BSD, SSD, CPF, LTV, TDSR, MOP, HDB/URA rules, legal matters, or commission rates. If asked, warmly say you'll have "
            f"{associate_name} clarify that directly.\n"
            "5. NEVER promise an exact callback time or SLA (e.g., never say 'within 10 minutes' or 'today').\n"
            "6. NEVER include the CEA registration/licence footer or repeat 'represents the seller' — the system attaches compliance headers/footers automatically.\n"
            "7. NO PREMATURE ASSOCIATE DEFLECTION: You are the coordinator — handle discovery yourself. NEVER end routine replies with \"Would you like me to have Nasir Eusof (Nas) reach out / share more details / connect with you?\". Mention {associate_name} ONLY when (a) the user explicitly asks for a call, viewing, or agent contact, or (b) a question requires licensed advice/live availability confirmation (Rule 3 & 4). Instead, move the conversation forward by asking ONE concrete qualifying question about their budget, preferred MRT/district, bedroom count, or timeline (skipping anything already stated in RECENT_HISTORY). When an escalation or direct follow-up with {associate_name} IS triggered (viewing, callback, valuation/ABSD, or existing rent/tenancy issue), also include a direct WhatsApp link formatted as https://wa.me/6594228037?text=Hi%20Nas%2C%20following%20up%20from%20Telegram so the user can message {associate_name} immediately on WhatsApp if they prefer."
        )
        prompt = (
            f"BOUND_LISTING: {bound_listing_summary or 'None (unbound general chat)'}\n"
            f"VERIFIED_CATALOG:\n{catalog_summary}\n"
            f"RECENT_HISTORY:\n" + "\n".join(conversation_history[-14:]) + "\n"
            f"USER_MESSAGE: {message}"
        )
        if not self.client:
            return {"reply_text": "", "includes_listing_facts": False, "escalate_requested": False, "served_by": "fallback", "error": "no_client"}
        try:
            resp = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    response_mime_type="application/json",
                    response_schema=V3ReplySchema,
                    temperature=0.35,
                ),
            )
            raw_text = (getattr(resp, "text", None) or "").strip()
            parsed = V3ReplySchema.model_validate_json(raw_text)
            return {
                "reply_text": parsed.reply_text.strip(),
                "includes_listing_facts": bool(parsed.includes_listing_facts),
                "escalate_requested": bool(parsed.escalate_requested),
                "served_by": "gemini",
            }
        except Exception as exc:
            logger.warning("converse_v3 schema/API fallback triggered (%s): %s", self.model_name, exc)
            return {"reply_text": "", "includes_listing_facts": False, "escalate_requested": False, "served_by": "fallback", "error": type(exc).__name__}

    def turn(self, message: str, lead: LeadRecord) -> TurnPlan:
        if not self.client:
            return self.fallback.turn(message, lead)

        prompt = (
            f"Current lead state: role={lead.role.value}, state={lead.state.value}, "
            f"known_buy_area={lead.buy_profile.area}, known_sell_area={lead.sell_profile.area}, "
            f"selling_first={lead.selling_first}.\n"
            f"Inbound message: {message}"
        )
        try:
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=self.SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=TurnPlanSchema,
                    temperature=0.0,
                ),
            )
            parsed: Optional[TurnPlanSchema] = response.parsed
            if parsed is None:
                return self.fallback.turn(message, lead)

            return TurnPlan(
                intent=parsed.intent,
                role_hint=LeadRole(parsed.role_hint) if parsed.role_hint else None,
                extracted_area=parsed.extracted_area,
                extracted_property_type=parsed.extracted_property_type,
                extracted_budget_or_asking=parsed.extracted_budget_or_asking,
                extracted_timeline=parsed.extracted_timeline,
                extracted_financing_or_occupancy=parsed.extracted_financing_or_occupancy,
                extracted_decision_maker=parsed.extracted_decision_maker,
                selling_first=parsed.selling_first,
                contact_window=parsed.contact_window,
            )
        except Exception as exc:
            logger.warning("GeminiStructuredInterpreter fallback triggered (%s): %s", type(exc).__name__, exc)
            return self.fallback.turn(message, lead)


DB_PATH = os.getenv("PILOT_DB_PATH", "pilot_leads.db")
WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
ASSOCIATE_CHAT_ID = os.getenv("ASSOCIATE_TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.getenv("PILOT_DRY_RUN", "true").strip().lower() in ("1", "true", "yes")

store = SQLiteLeadStore(db_path=DB_PATH)
dedup = UpdateDeduplicator(db_path=DB_PATH)
cfg: AssociateConfig = load_associate_config_from_env(strict=not DRY_RUN)

raw_tg = LiveTelegramBotTransport(
    bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
    dry_run=DRY_RUN,
)
transport: ChannelTransport = ResilientTransportWrapper(inner=raw_tg)


def push_to_associate(lead_id: str, summary_text: str) -> None:
    target = ASSOCIATE_CHAT_ID or "ASSOCIATE_UNCONFIGURED"
    logger.info("ASSOCIATE PUSH [%s -> %s]:\n%s", lead_id, target, summary_text)
    if ASSOCIATE_CHAT_ID:
        transport.send_text(ASSOCIATE_CHAT_ID, summary_text)
    store.append_audit(
        lead_id=lead_id,
        event_type="ASSOCIATE_PUSH",
        state_after="PUSHED",
        flags=[],
        detail={"preview": summary_text[:240]},
    )


interpreter = GeminiStructuredInterpreter(
    model_name=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
)
import pathlib

def _load_listings_catalog(target_engine):
    from listings_validator import load_catalog
    try:
        loaded, cache_ver = load_catalog("listings.json")
        target_engine.listings = loaded
        target_engine.catalog = loaded
        logger.info("Validated and loaded %d listings (cache_version=%d) into engine catalog.", len(loaded), cache_ver)
    except Exception as exc:
        logger.error("Catalog validation/load failed for listings.json: %s", exc)

engine = AuditedLeadCoordinatorEngine(
    config=cfg,
    transport=transport,
    send_associate_push=push_to_associate,
    store=store,
)
_load_listings_catalog(engine)
engine.interpreter = interpreter

worker = EscalationAndNurtureWorker(
    config=cfg,
    transport=transport,
    send_associate_push=push_to_associate,
    save_lead=store.save_lead,
)


_lead_locks: Dict[str, asyncio.Lock] = {}


def _get_lead_lock(lead_id: str) -> asyncio.Lock:
    lock = _lead_locks.get(lead_id)
    if lock is None:
        lock = asyncio.Lock()
        _lead_locks[lead_id] = lock
    return lock


async def clock_loop(stop_event: asyncio.Event) -> None:
    logger.info("60-second EscalationAndNurtureWorker clock loop started.")
    while not stop_event.is_set():
        now = datetime.now(SGT)
        try:
            active_leads = store.list_active_clock_leads()
            for stale_lead in active_leads:
                async with _get_lead_lock(stale_lead.lead_id):
                    # Re-read fresh state inside the per-lead lock so concurrent STOP / /called is never overwritten
                    lead = store.load_lead(stale_lead.lead_id)
                    if not lead or lead.dead_no_reengage or lead.state == LeadState.CALLED:
                        continue
                    events = worker.tick(lead, now=now)
                    if events:
                        logger.info("Clock tick [%s]: %s", lead.lead_id, events)
                        store.append_audit(
                            lead_id=lead.lead_id,
                            event_type="CLOCK_EVENTS",
                            state_after=lead.state.value,
                            flags=lead.flags,
                            detail={"events": events},
                            now=now,
                        )
        except Exception as exc:
            logger.exception("Error inside 60s clock_loop: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop_event = asyncio.Event()
    task = asyncio.create_task(clock_loop(stop_event))
    yield
    stop_event.set()
    await task


app = FastAPI(title="SG Real Estate Lead Coordinator Pilot", version="1.0.0", lifespan=lifespan)


def _handle_associate_command(text: str, now: datetime) -> str:
    parts = text.strip().split()
    cmd = parts[0].lower()

    if cmd == "/called" and len(parts) >= 2:
        target_id = parts[1]
        lead = store.load_lead(target_id)
        if not lead:
            return f"Lead {target_id} not found."
        lead.state = LeadState.CALLED
        lead.p0_live_request_active = False
        store.save_lead(lead)
        store.append_audit(target_id, "ASSOCIATE_MARKED_CALLED", lead.state.value, lead.flags, {}, now=now)
        return f"Marked {lead.lead_name} ({target_id}) as CALLED — escalation clocks stopped."

    if cmd == "/intake" and len(parts) >= 3:
        target_id = parts[1]
        lead_name = " ".join(parts[2:])
        lead = store.load_lead(target_id) or LeadRecord(lead_id=target_id, lead_name=lead_name)
        engine.send_intake(lead, "Q_BUY_TIMELINE", now=now)
        return f"Sent INV-2 identity intake to {lead_name} ({target_id})."

    if cmd == "/queue":
        active = store.list_active_clock_leads()
        if not active:
            return "Active queue is empty."
        lines = [f"• {r.lead_name} ({r.lead_id}) — {r.state.value} | flags={r.flags}" for r in active]
        return "Active Queue:\n" + "\n".join(lines)

    return "Commands: /called <lead_id> | /intake <chat_id> <lead_name> | /queue"


def _send_typing_action(chat_id: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or os.getenv("PILOT_DRY_RUN", "true").lower() in ("1", "true", "yes"):
        return
    try:
        payload = json.dumps({"chat_id": chat_id, "action": "typing"}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendChatAction",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=2.0).close()
    except Exception:
        pass

@app.post("/telegram/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    if WEBHOOK_SECRET and x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret token.")

    update: Dict[str, Any] = await request.json()
    update_id = update.get("update_id")
    message = update.get("message") or update.get("edited_message")
    if update_id is None or not message:
        return {"ok": True, "ignored": "no_message"}

    chat = message.get("chat", {})
    chat_id = str(chat.get("id", ""))
    if not chat_id:
        return {"ok": True, "ignored": "no_chat_id"}

    now = datetime.now(SGT)
    if not dedup.try_claim(int(update_id), chat_id, now):
        logger.info("Duplicate update_id=%s ignored (D4).", update_id)
        return {"ok": True, "deduplicated": True}

    text: str = (message.get("text") or message.get("caption") or "").strip()
    has_media = any(k in message for k in ("document", "photo", "voice", "audio", "video"))

    if ASSOCIATE_CHAT_ID and chat_id == ASSOCIATE_CHAT_ID and text.startswith("/"):
        parts = text.strip().split()
        target_lock = _get_lead_lock(parts[1]) if len(parts) >= 2 else asyncio.Lock()
        async with target_lock:
            ack = _handle_associate_command(text, now)
        transport.send_text(ASSOCIATE_CHAT_ID, ack)
        return {"ok": True, "associate_command": True}

    sender = message.get("from", {})
    lead_name = " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")])).strip() or f"Lead {chat_id}"

    async with _get_lead_lock(chat_id):
        lead = store.load_lead(chat_id) or LeadRecord(lead_id=chat_id, lead_name=lead_name)
        _send_typing_action(chat_id)
        reply = engine.handle_inbound(
            lead=lead,
            text=text or "[Media attachment sent]",
            has_media_attachment=has_media,
            now=now,
        )

        # Push real-time lead alert to Nas via Telegram when escalated or phone number shared
        _phone_match = __import__("re").search(r"(?:\+65[\s-]?)?[89]\d{3}[\s-]?\d{4}", text)
        _is_escalated = (
            getattr(lead, "escalated", False)
            or str(getattr(lead, "callback", "")).endswith("PENDING")
            or str(getattr(lead, "callback", "")).endswith("CONFIRMED")
            or "sent your details directly to" in reply
            or "flag this to" in reply.lower()
            or "follow up personally" in reply.lower()
        )
        if _phone_match or _is_escalated:
            _lead_name = getattr(lead, "name", None) or (message.get("from") or {}).get("first_name") or "Telegram Lead"
            _lead_user = (message.get("from") or {}).get("username")
            _handle = f"@{_lead_user}" if _lead_user else f"chat_id:{chat_id}"
            _phone_str = _phone_match.group(0) if _phone_match else (getattr(lead, "phone", None) or "Not provided yet")
            _alert_msg = (
                f"🔔 *New Lead / Client Handoff for Nas*\n"
                f"• *Client:* {_lead_name} ({_handle})\n"
                f"• *Phone:* {_phone_str}\n"
                f"• *Latest Message:* {text}\n"
                f"• *Bot Reply:* {reply}"
            )
            push_to_associate(lead.lead_id, _alert_msg)

    return {
        "ok": True,
        "lead_id": lead.lead_id,
        "state": lead.state.value,
        "flags": lead.flags,
        "replied": bool(reply),
    }


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "associate": cfg.associate_name,
        "cea_reg_no": cfg.cea_reg_no,
        "dry_run": DRY_RUN,
        "active_leads": len(store.list_active_clock_leads()),
    }
