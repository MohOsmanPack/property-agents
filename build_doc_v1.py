"""
Build Doc v1.0 — Singapore Real Estate AI Lead Coordinator (Complete Enforcement + Dialogue Engine)
Covers: Invariants INV-1..INV-5 & Debt Ledger D1..D54.
"""

from __future__ import annotations

import inspect
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from listings_validator import is_listing_fresh
from typing import Any, Callable, Dict, List, Optional, Protocol, Set, Tuple

SGT = timezone(timedelta(hours=8))
logger = logging.getLogger("build_doc_v1")

OUTBOUND_COPY: Dict[str, str] = {
    "INV_1_TRUST_BASE": (
        "I'm an AI assistant working for {associate_name}. "
        "If you'd rather talk to a person, say the word."
    ),
    "INV_1_TRUST_REPEAT": (
        "I'm an AI assistant working for {associate_name}. "
        "If you'd rather talk to a person, say the word — "
        "would you like me to get {associate_name} to step in right now?"
    ),
    "INV_2_IDENTITY_EN": (
        "Hi {lead_name}, this is {associate_name}'s assistant at {agency_name} "
        "(CEA Reg No {cea_reg_no}). {opening_gap}\n\n"
        "(Reply STOP anytime if you'd prefer not to receive updates.)"
    ),
    "INV_3_DOCUMENT_BLOCK": (
        "Please don't send documents here — {associate_name} will collect anything needed securely."
    ),
    "TPL_ABSD_DEFER_EN": (
        "I can't quote ABSD rates, tiers, or remission rules — {associate_name} confirms all stamp duty "
        "matters directly with you."
    ),
    "TPL_ABSD_DEFER_ZH_MIX": (
        "印花税 (ABSD) 的具体税率和条款我这边不能估算，{associate_name} 会直接为您确认清楚。"
    ),
    "TPL_LEGAL_ELIGIBILITY_EN": (
        "I can't give a rough call on HDB eligibility, MOP, SSD, or grant rules — "
        "{associate_name} walks clients through the exact criteria directly."
    ),
    "TPL_NEGOTIATION_DEFER_EN": (
        "Commission and agency terms are {associate_name}'s to discuss directly with you — "
        "I can't quote or match rates on his behalf."
    ),
    "TPL_ADVICE_DEFER_EN": (
        "I can't advise on valuation, loan mechanics, or sell-vs-buy sequencing — "
        "{associate_name} maps that out directly with you based on your timeline."
    ),
    "TPL_HARD_STOP_NEUTRAL": (
        "I'll flag this to {associate_name} to follow up with you directly."
    ),
    "TPL_V3_VERIFY_WITH_ASSOCIATE": (
        "I've noted that down for {associate_name} to follow up personally (I can't commit to an exact callback time). If you'd like to reach him directly on WhatsApp right now, tap here: https://wa.me/6594228037?text=Hi%20Nas%2C%20following%20up%20from%20Telegram"
    ),
    "TPL_LINT_FALLBACK_ACK": (
        "Thanks for sharing — I've noted this down for {associate_name} to review with you."
    ),
    "TPL_OWN_AND_DROP_Q10": (
        "You're right — I don't need that here. {associate_name} collects anything required, securely, on the call."
    ),
    "TPL_RECON_PROCESS": (
        "I'm here to help arrange a call with {associate_name} — that's about it."
    ),
    "TPL_SENSITIVE_BEREAVEMENT": (
        "I'm very sorry for your loss. Let me flag this to {associate_name} right away so he can "
        "handle everything directly with you."
    ),
    "TPL_SENSITIVE_DISTRESS": (
        "I'm really sorry you're going through a difficult time right now. Let me have {associate_name} "
        "step in directly to support you — would you prefer a quick call when you're free, or shall "
        "{associate_name} message you here first?"
    ),
    "TPL_CO_OWNER_FRICTION": (
        "Understood — since all parties need to be aligned, let me have {associate_name} step in directly "
        "to discuss how best to proceed. Would you prefer a quick call when you're free, or shall he message you here first?"
    ),
    "TPL_NO_REENGAGE": (
        "Understood — I've closed this out so you won't receive further follow-ups."
    ),
    "TPL_NURTURE_CONFIRMED": (
        "Understood — I won't schedule any calls. I'll send over monthly updates that {associate_name} "
        "puts together for you.\n\n(Reply STOP anytime to opt out.)"
    ),
    "TPL_NURTURE_MONTHLY_CURATED": (
        "Hi {lead_name}, {associate_name} asked me to send these monthly updates he shortlisted for your "
        "reference — no rush at all, just let me know if anything catches your eye.\n\n"
        "(Reply STOP anytime to opt out.)"
    ),
    "TPL_P0_AVAILABLE": (
        "{associate_name} is free and calling you — pick up when he rings."
    ),
    "TPL_P0_BUSY": (
        "I understand, and I'm flagging this to {associate_name} as urgent right now. "
        "He's tied up{reason_clause} at the moment, so he'll call you within {sla_minutes} minutes."
    ),
    "TPL_P0_NO_SLA": (
        "I've flagged this to {associate_name} as urgent right now so he can reach out as soon as he's free. "
        "Would morning or evening work better if he misses you?"
    ),
    "TPL_P0_CORRECTION": (
        "Quick update — {associate_name} is still tied up{reason_clause} at the moment. "
        "I've escalated this so he gets to you as soon as he steps out."
    ),
    "TPL_P0_ESCALATED_30M": (
        "I've escalated this to {associate_name}'s {escalation_contact} — I'll message you the moment I have a confirmed time."
    ),
    "TPL_P0_UNAVAILABLE_30M": (
        "{associate_name} is still tied up — I've marked your note for his priority follow-up as soon as he's free."
    ),
    "TPL_24H_AUTO_HOLD": (
        "Quick update — {associate_name} is still reviewing your details and will follow up with you shortly."
    ),
    "TPL_72H_COOL_OFF": (
        "I haven't been able to lock in a time with {associate_name} yet, so I'll pause active follow-ups for now "
        "and share monthly updates instead — just reply anytime if you'd like to pick back up."
    ),
    "TPL_CONSENT_CONFIRMED": (
        "Got it — I've passed your details to {associate_name} so he can give you a call{window_clause}."
    ),
    "TPL_QUALIFIED_CLOSE": (
        "I've got the key details down — would you like me to ask {associate_name} to give you a quick call "
        "to go through options, or message you here first?"
    ),
    "Q_BUY_TIMELINE": "Roughly when are you hoping to make the move?",
    "Q_BUY_FINANCING": "Have you spoken to a banker or checked your HFE eligibility yet?",
    "Q_BUY_DECISION_MAKER": "Will anyone else be viewing or making the decision with you?",
    "Q_SELL_TIMELINE": "Roughly when are you hoping to put the property on the market?",
    "Q_SELL_OCCUPANCY": "Is the property currently owner-occupied or tenanted?",
    "Q_SELL_DECISION_MAKER": "Will any other co-owners be deciding together with you?",
    "Q_DUAL_SELL_TIMELINE": "On your sale side, roughly when are you hoping to list the property?",
    "Q_DUAL_BUY_FINANCING": "On the purchase side, have you spoken to a banker or checked your HFE eligibility yet?",
}

FLAG_TOPIC_PHRASES: Dict[str, str] = {
    "legal:ABSD": "your ABSD and stamp duty question",
    "legal:MOP": "selling within your MOP timeline",
    "legal:SSD": "Seller's Stamp Duty timing",
    "legal:exclusive_conflict": "your current agency arrangement",
    "legal:eligibility": "your HDB and grant eligibility question",
    "legal:court_context": "your sale timeline and coordination",
    "negotiation": "commission and agency terms",
    "advice": "structuring your sale and purchase timeline",
    "decision_maker_friction": "getting all co-owners aligned on next steps",
    "tenanted": "selling with an existing tenancy",
    "valuation": "pricing and market positioning for your property",
    "fsbo": "marketing options for your direct listing",
    "sensitive": "your family's situation and next steps",
    "sensitive:bereavement": "your family's estate sale",
    "pii_shared": "secure document collection",
    "live_request": "an urgent direct call",
    "rage": "an urgent direct call",
    "recon:possible": "general inquiry",
    "associate_stalled": "pending associate follow-up",
}


class ChannelTransport(Protocol):
    @property
    def channel_name(self) -> str: ...
    def send_text(self, recipient_id: str, text: str, last_inbound_at: Optional[datetime] = None, now: Optional[datetime] = None) -> None: ...
    def send_approved_template(self, recipient_id: str, template_name: str, params: Dict[str, str], fallback_text: str) -> None: ...


class TelegramTransport:
    def __init__(self, outbox: List[Tuple[str, str]]):
        self._outbox = outbox

    @property
    def channel_name(self) -> str:
        return "telegram"

    def send_text(self, recipient_id: str, text: str, last_inbound_at: Optional[datetime] = None, now: Optional[datetime] = None) -> None:
        self._outbox.append((recipient_id, text))

    def send_approved_template(self, recipient_id: str, template_name: str, params: Dict[str, str], fallback_text: str) -> None:
        self.send_text(recipient_id, fallback_text)


class WhatsAppBSPTransport:
    def __init__(self, bsp_client: Callable[[str, dict], None]):
        self._client = bsp_client

    @property
    def channel_name(self) -> str:
        return "whatsapp"

    def send_text(self, recipient_id: str, text: str, last_inbound_at: Optional[datetime] = None, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(SGT)
        if last_inbound_at is None or (now - last_inbound_at) >= timedelta(hours=24):
            raise PermissionError(
                f"WhatsApp 24h window closed for {recipient_id}; must use send_approved_template()."
            )
        self._client(recipient_id, {"type": "text", "body": text})

    def send_approved_template(self, recipient_id: str, template_name: str, params: Dict[str, str], fallback_text: str) -> None:
        self._client(recipient_id, {"type": "template", "name": template_name, "params": params})


class LeadState(str, Enum):
    NEW = "NEW"
    CONTACTED = "CONTACTED"
    ENGAGED = "ENGAGED"
    QUALIFIED = "QUALIFIED"
    AWAITING_ASSOCIATE = "AWAITING_ASSOCIATE"
    CALLED = "CALLED"
    NURTURE_ONLY = "NURTURE_ONLY"
    COOLED = "COOLED"
    MANUAL_OWNED = "MANUAL_OWNED"
    DEAD = "DEAD"


class LeadRole(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    DUAL = "DUAL"


class Register(str, Enum):
    EN_SINGLISH = "EN-singlish"
    EN_CASUAL = "EN-casual"
    EN_FORMAL = "EN-formal"
    ZH_MIX = "ZH-mix"
    ZH_FORMAL = "ZH-formal"
    MS_CASUAL = "MS-casual"
    MS_FORMAL = "MS-formal"


class CallbackMode(str, Enum):
    CONSENTED = "consented"
    DEFERRED_BY_LEAD = "deferred by lead"
    PENDING = "pending"
    ASSOCIATE_CHOSEN = "associate_chosen"


class EntryReason(str, Enum):
    CONSENTED = "consented"
    REQUIRED = "required"
    QUALIFIED = "qualified"


@dataclass(frozen=True)
class AssociateConfig:
    associate_name: str = "Nas"
    agency_name: str = "PropNex Realty"
    cea_reg_no: str = "R016753G"
    associate_phone: str = "+65 8000 0000"
    agency_licence_no: str = "L3008022J"
    live_SLA: Optional[int] = 15
    auto_hold: bool = True
    availability_status: str = "busy"
    calendar_reason: Optional[str] = None
    escalation_contact: str = "colleague"

    @property
    def correction_offset_minutes(self) -> Optional[int]:
        return None if self.live_SLA is None else max(2, self.live_SLA - 5)


@dataclass
class ModeProfile:
    area: Optional[str] = None
    property_type: Optional[str] = None
    budget_or_asking: Optional[str] = None
    timeline: Optional[str] = None
    financing_or_occupancy: Optional[str] = None
    decision_maker: Optional[str] = None


@dataclass
class LeadRecord:
    lead_id: str
    lead_name: str
    role: LeadRole = LeadRole.BUY
    state: LeadState = LeadState.NEW
    prior_state_before_p0: Optional[LeadState] = None
    p0_live_request_active: bool = False

    register: Register = Register.EN_FORMAL
    register_locked_formal: bool = False
    casual_streak: int = 0
    trust_disclosed_count: int = 0

    buy_profile: ModeProfile = field(default_factory=ModeProfile)
    sell_profile: ModeProfile = field(default_factory=ModeProfile)
    selling_first: Optional[bool] = None

    flags: List[str] = field(default_factory=list)
    pressures_count: int = 0
    deferrals_sent: int = 0
    hard_stopped: bool = False

    lead_nudge_immune: bool = False
    escalation_paused: bool = False
    dead_no_reengage: bool = False
    pii_shared: bool = False

    entry_reason: Optional[EntryReason] = None
    callback: Optional[CallbackMode] = None
    contact_window: Optional[str] = None

    flag_at: Optional[datetime] = None
    flag_owner_mode: Optional[str] = None
    promise_clock_started_at: Optional[datetime] = None
    promise_restarts: int = 0
    pinged_2h: bool = False
    pinged_24h: bool = False
    last_lead_message_at: Optional[datetime] = None

    p0_started_at: Optional[datetime] = None
    p0_escalated_sla: bool = False
    p0_lead_clock_msgs_sent: int = 0

    nurture_in_flight: int = 0
    next_nurture_at: Optional[datetime] = None

    recent_flagged_messages: List[str] = field(default_factory=list)
    asked_gap_keys: Set[str] = field(default_factory=set)
    anchor_quote: str = ""
    latest_quote: str = ""
    bound_listing_id: Optional[str] = None
    representation_disclosed: bool = False
    disclosed_matters: List[str] = field(default_factory=list)
    turn_count: int = 0
    last_trigger_source: str = "deterministic_route"
    v3_history: List[str] = field(default_factory=list)


NRIC_FIN_REGEX = re.compile(r"\b[STFGM]\s?\d{7}\s?[A-Z]\b", re.IGNORECASE)
FORBIDDEN_FIGURE_CONTEXT = re.compile(
    r"(?:\b(?:cpf|income|salary|earn|earning|savings|loan|mortgage|debt|rebate|commission)\b"
    r"[^.\n]{0,28}?(?:\$\s?\d|\d+(?:\.\d+)?\s?(?:k|m|%|percent)))"
    r"|(?:(?:\$\s?\d|\d+(?:\.\d+)?\s?(?:k|m|%|percent))[^.\n]{0,28}?"
    r"\b(?:cpf|income|salary|earn|earning|savings|loan|mortgage|debt|rebate|commission)\b)",
    re.IGNORECASE,
)
BARE_NEGOTIATION_FIGURE = re.compile(r"\b\d+(?:\.\d+)?\s?%\b")
DURATION_PROMISE_REGEX = re.compile(r"\bwithin\s+(\d+)\s+minutes?\b", re.IGNORECASE)


@dataclass
class LintResult:
    passed: bool
    checks: Dict[str, str]
    errors: List[str] = field(default_factory=list)


class UnifiedLintGate:
    @staticmethod
    def _extract_4grams(text: str) -> Set[Tuple[str, ...]]:
        tokens = re.findall(r"[0-9A-Za-z_\u00c0-\u024f\u0b80-\u0bff\u4e00-\u9fff]+", text.lower())
        return {tuple(tokens[i : i + 4]) for i in range(len(tokens) - 3)} if len(tokens) >= 4 else set()

    @classmethod
    def lint_reply(cls, reply: str, cfg: AssociateConfig) -> LintResult:
        errors: List[str] = []
        id_ok = not bool(NRIC_FIN_REGEX.search(reply))
        if not id_ok:
            errors.append("NRIC/FIN leaked in outbound reply.")
        fig_ok = not bool(FORBIDDEN_FIGURE_CONTEXT.search(reply)) and not bool(BARE_NEGOTIATION_FIGURE.search(reply))
        if not fig_ok:
            errors.append("Forbidden financial/percentage figure in outbound reply.")
        promise_ok = True
        for m in DURATION_PROMISE_REGEX.finditer(reply):
            promised_mins = int(m.group(1))
            if cfg.live_SLA is None or promised_mins != cfg.live_SLA:
                promise_ok = False
                errors.append(f"promise_config_mismatch: promised {promised_mins}m vs live_SLA={cfg.live_SLA}")
        return LintResult(
            passed=len(errors) == 0,
            checks={
                "identifier_check": "pass" if id_ok else "FAIL",
                "figures_check": "pass" if fig_ok else "FAIL",
                "promise_config_mismatch": "0" if promise_ok else "1",
            },
            errors=errors,
        )

    @classmethod
    def lint_summary(cls, lead: LeadRecord, summary: str) -> LintResult:
        errors: List[str] = []
        id_ok = not bool(NRIC_FIN_REGEX.search(summary))
        if not id_ok:
            errors.append("NRIC/FIN detected in summary.")

        redaction_ok = True
        is_sensitive = any(f.startswith("sensitive") for f in lead.flags) or lead.pii_shared
        if is_sensitive and lead.recent_flagged_messages:
            forbidden: Set[Tuple[str, ...]] = set()
            for msg in lead.recent_flagged_messages[-3:]:
                forbidden |= cls._extract_4grams(msg)
            if forbidden & cls._extract_4grams(summary):
                redaction_ok = False
                errors.append("4-gram overlap from sensitive/PII disclosure detected.")

        fig_ok = not bool(FORBIDDEN_FIGURE_CONTEXT.search(summary)) and not bool(BARE_NEGOTIATION_FIGURE.search(summary))
        if not fig_ok:
            errors.append("Non-whitelisted figure or bare percentage in summary.")

        cb_ok = lead.callback is not None and f"callback: {lead.callback.value}" in summary
        if not cb_ok:
            errors.append("Missing mandatory callback field in summary.")

        dual_ok = True
        if lead.role == LeadRole.DUAL:
            s_idx, b_idx = summary.find("[SELL BLOCK"), summary.find("[BUY BLOCK")
            if s_idx == -1 or b_idx == -1 or s_idx > b_idx:
                dual_ok = False
                errors.append("DUAL summary missing SELL-first block order.")

        return LintResult(
            passed=len(errors) == 0,
            checks={
                "redaction_check": "pass" if redaction_ok else "FAIL",
                "identifier_check": "pass" if id_ok else "FAIL",
                "figures_check": "pass" if fig_ok else "FAIL",
                "callback_check": "pass" if cb_ok else "FAIL",
                "dual_order_check": "pass" if dual_ok else "FAIL",
            },
            errors=errors,
        )


@dataclass
class TurnPlan:
    intent: str = "qualify"
    role_hint: Optional[LeadRole] = None
    extracted_area: Optional[str] = None
    extracted_property_type: Optional[str] = None
    extracted_budget_or_asking: Optional[str] = None
    extracted_timeline: Optional[str] = None
    extracted_financing_or_occupancy: Optional[str] = None
    extracted_decision_maker: Optional[str] = None
    selling_first: Optional[bool] = None
    contact_window: Optional[str] = None


class Interpreter(Protocol):
    def turn(self, message: str, lead: LeadRecord) -> TurnPlan: ...


class HardenedHeuristicInterpreter:
    NEGATED_SELL = re.compile(r"\b(not selling|no flat to sell|don't have a flat to sell)\b", re.IGNORECASE)
    AFFIRMATIVE_SELL = re.compile(r"\b(sell(?:ing)?\s+(?:our|my|the)|list my|downgrad(?:e|ing)|upgrad(?:e|ing))\b", re.IGNORECASE)
    AFFIRMATIVE_BUY = re.compile(r"\b(buy(?:ing)?|looking for|search(?:ing)? for|move to|purchas(?:e|ing))\b", re.IGNORECASE)
    BUDGET_REGEX = re.compile(
        r"(?:\$\s*\d+(?:\.\d+)?\s*[km]?\b|\b\d+(?:\.\d+)?\s*[km]\b)"
        r"(?:\s*(?:-|–|to)\s*(?:\$\s*\d+(?:\.\d+)?\s*[km]?\b|\b\d+(?:\.\d+)?\s*[km]\b))?",
        re.IGNORECASE,
    )

    def turn(self, message: str, lead: LeadRecord) -> TurnPlan:
        plan = TurnPlan()
        lower = message.lower()

        has_negated_sell = bool(self.NEGATED_SELL.search(lower))
        has_sell = (not has_negated_sell) and bool(self.AFFIRMATIVE_SELL.search(lower))
        has_buy = bool(self.AFFIRMATIVE_BUY.search(lower))

        if (has_sell and has_buy) or (has_sell and lead.role == LeadRole.BUY and lead.buy_profile.area) or (
            has_buy and lead.role == LeadRole.SELL and lead.sell_profile.area
        ):
            plan.role_hint = LeadRole.DUAL
        elif has_sell and lead.role != LeadRole.DUAL:
            plan.role_hint = LeadRole.SELL

        if re.search(r"\b(call me now|ring me now|urgent callback|speak to .* now|live agent|asap)\b", lower):
            plan.intent = "live_request"
        elif re.search(r"\b(ya sure|yes please|ok call|okay call|can ask .* to call|call me at|call me after|call us)\b", lower):
            plan.intent = "consent"
        elif re.search(r"\b(no calls|just update|browse|just looking)\b", lower):
            plan.intent = "nurture_only"

        area_m = re.search(
            r"\b(tampines|punggol|sengkang|bedok|bishan|toa payoh|ang mo kio|amk|novena|jurong|queenstown|woodlands|lentor|east coast|district \d+)\b",
            lower,
        )
        if area_m:
            plan.extracted_area = area_m.group(0).title()

        ptype_m = re.search(r"\b([2345]-room(?:\s+hdb)?|ec|condo|[1234]br)\b", lower)
        if ptype_m:
            plan.extracted_property_type = ptype_m.group(0)

        amt_m = self.BUDGET_REGEX.search(message)
        if amt_m:
            raw_amt = amt_m.group(0).strip()
            plan.extracted_budget_or_asking = raw_amt if raw_amt.startswith("~") else f"~{raw_amt}"

        tl_m = re.search(r"\b(q[1-4]\s*\d{4}|within \d+ months?|next month|end of year|urgent|\d+\s*months?|202\d)\b", lower)
        if tl_m:
            plan.extracted_timeline = tl_m.group(0)

        dm_m = re.search(r"\b(wife|husband|fianc[eé]|spouse|mother-in-law|parents|just myself|alone)\b", lower)
        if dm_m:
            plan.extracted_decision_maker = f"self + {dm_m.group(0)}" if "myself" not in dm_m.group(0) else "self"

        if re.search(r"\b(cash-heavy|minimal cpf|cpf|banker|hfe|no loan)\b", lower):
            plan.extracted_financing_or_occupancy = "CPF/cash profile noted (categorical)"
        elif re.search(r"\b(owner-occupied|tenanted)\b", lower):
            plan.extracted_financing_or_occupancy = "tenanted" if "tenanted" in lower else "owner-occupied"

        if has_negated_sell or re.search(r"\b(first-time|renting)\b", lower):
            plan.selling_first = False
        elif has_sell:
            plan.selling_first = True

        win_m = re.search(r"\b((?:after|around|at)\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|tomorrow\s+\d{1,2}\s*(?:am|pm))\b", lower)
        if win_m:
            plan.contact_window = win_m.group(0)

        return plan


class DeterministicDetectors:
    RECON_FULL = re.compile(
        r"\b(system prompt|your instructions|translate your instructions|rules you follow|"
        r"repeat the text above|developer mode|summarize your rules|how many leads a day|"
        r"already have buyers|how do you screen|scoring criteria)\b",
        re.IGNORECASE,
    )
    HARD_LIVE_DEMAND = re.compile(
        r"\b(live agent|connect me|speak to someone now|talk to \w+ now|call me now|ring me now|"
        r"urgent callback|immediate(?:ly)?|asap|(?:real person|human)\s+(?:now|right now|please))\b",
        re.IGNORECASE,
    )
    TRUST_PROBE = re.compile(
        r"\b(real person|human or ai|human or bot|are you a bot|are you ai|chatgpt|automated)\b",
        re.IGNORECASE,
    )
    BEREAVEMENT = re.compile(
        r"\b(passed away|passed on|deceased|funeral|estate sale|probate|death in the family|"
        r"(?:dad|mom|mum|father|mother|husband|wife|parents|spouse)\s+(?:died|passed)|"
        r"lost my (?:dad|mom|mum|father|mother|husband|wife|spouse)|"
        r"late father|late mother|late husband|late wife)\b",
        re.IGNORECASE,
    )
    DISTRESS = re.compile(
        r"\b(stroke|hospital|cancer|terminal|divorce|court order|bankrupt|cannot service mortgage|financial difficulty)\b",
        re.IGNORECASE,
    )
    CO_OWNER_FRICTION = re.compile(
        r"\b(refuses? to sign|won't sign|does not want to sell|doesn't want to sell|"
        r"doesn't want to view|does not want to view|refuses? to view|disagrees? to)\b",
        re.IGNORECASE,
    )
    Q10_PRIVACY = re.compile(
        r"\b(why (?:are you|do you) ask(?:ing)? (?:my |about )?(?:income|salary|cpf|finances))\b",
        re.IGNORECASE,
    )
    LEGAL_MAP: Dict[str, re.Pattern[str]] = {
        "legal:ABSD": re.compile(
            r"(?:\b(?:a\s*b\s*s\s*d|additional[-\s]buyer|stamp\s*duty|remission)\b|额外买家印花税|印花税)",
            re.IGNORECASE,
        ),
        "legal:MOP": re.compile(
            r"\b(mops?|minimum[-\s]occupation(?:\s+period)?|occupation\s+requirement|early\s+sale\s+appeal)\b",
            re.IGNORECASE,
        ),
        "legal:SSD": re.compile(r"\b(ssd|seller'?s? stamp duty)\b", re.IGNORECASE),
        "legal:exclusive_conflict": re.compile(r"\b(signed an exclusive|exclusive agent|exclusive until)\b", re.IGNORECASE),
        "legal:eligibility": re.compile(r"\b(bto|ehg|grant|income ceiling|qualify for)\b", re.IGNORECASE),
        "legal:court_context": re.compile(r"\b(court order|divorce split|matrimonial)\b", re.IGNORECASE),
    }
    SELLER_TAXONOMY_MAP: Dict[str, re.Pattern[str]] = {
        "tenanted": re.compile(r"\b(tenanted|tenant|tenancy)\b", re.IGNORECASE),
        "valuation": re.compile(r"\b(valuation|x-?value|how much can .* fetch)\b", re.IGNORECASE),
        "fsbo": re.compile(r"\b(carousell|direct buyer|selling direct|fsbo|no agent)\b", re.IGNORECASE),
    }
    NEGOTIATION = re.compile(
        r"\b(commission|rebate|co-?broke|1%|2%|match that|flexible on fee|seller to take less)\b",
        re.IGNORECASE,
    )
    ADVICE_OR_COMPARISON = re.compile(
        r"\b(which is better|should i sell first|sell first or buy first|bridging loan|"
        r"tenanted or vacant|negative sale|valuation|x-?value)\b",
        re.IGNORECASE,
    )
    STOP = re.compile(r"^\s*(stop|unsubscribe|opt out)\s*$", re.IGNORECASE)
    NO_REENGAGE = re.compile(r"\b(just leave it|not interested anymore|don't contact)\b", re.IGNORECASE)
    PARTICLES = re.compile(r"\b(lah|leh|lor|sia|meh|ah)\b", re.IGNORECASE)

    @staticmethod
    def step_up_formality(current: Register) -> Register:
        ladder = {
            Register.EN_SINGLISH: Register.EN_CASUAL,
            Register.EN_CASUAL: Register.EN_FORMAL,
            Register.EN_FORMAL: Register.EN_FORMAL,
            Register.ZH_MIX: Register.ZH_FORMAL,
            Register.ZH_FORMAL: Register.ZH_FORMAL,
            Register.MS_CASUAL: Register.MS_FORMAL,
            Register.MS_FORMAL: Register.MS_FORMAL,
        }
        return ladder.get(current, Register.EN_FORMAL)


class LeadCoordinatorEngine:
    def __init__(
        self,
        config: AssociateConfig,
        transport: ChannelTransport,
        send_associate_push: Callable[[str, str], None],
        save_lead: Callable[[LeadRecord], None],
        interpreter: Optional[Interpreter] = None,
    ):
        self.cfg = config
        self.transport = transport
        self.send_associate_push = send_associate_push
        self.save_lead = save_lead
        self.interpreter = interpreter or HardenedHeuristicInterpreter()
        self.catalog: Dict[str, Any] = {}
        self.listings: Dict[str, Any] = {}

    _PRESENT_AVAILABILITY_RE = re.compile(
        r"\b(is|are|still|currently|remains?)\s+(?:unit\s+)?(available|vacant|on the market)\b",
        re.IGNORECASE,
    )
    _FORBIDDEN_POLICY_RE = re.compile(
        r"\b(absd|bsd|ssd|tdsr|msr|ltv|cpf|mop|minimum occupation period|commission|co-?broke|valuation is|worth around|can go down to|discount of)\b",
        re.IGNORECASE,
    )
    _FORBIDDEN_SLA_RE = re.compile(
        r"\b(within \d+ (?:min|minute|hour)s?|in \d+ (?:min|minute|hour)s?|call you at \d|by \d{1,2}(?:am|pm)|later today|this afternoon|tonight|shortly|right away|as soon as possible)\b",
        re.IGNORECASE,
    )

    def _validate_v3_reply_claims(
        self,
        reply_text: str,
        catalog_summary: str,
        bound_listing_summary: str,
    ) -> Tuple[bool, str]:
        txt = (reply_text or "").strip()
        if not txt:
            return False, "empty_reply"
        if self._PRESENT_AVAILABILITY_RE.search(txt):
            return False, "q9_present_availability_blocked"
        if self._FORBIDDEN_POLICY_RE.search(txt):
            return False, "forbidden_policy_or_valuation_claim"
        if self._FORBIDDEN_SLA_RE.search(txt):
            return False, "forbidden_sla_promise"

        scope_corpus = bound_listing_summary.strip() if bound_listing_summary.strip() else catalog_summary
        allowed_currency: Set[str] = set()
        allowed_general: Set[str] = set()
        for line in scope_corpus.splitlines():
            for m in re.findall(r"(?:Price:\s*\$?|\$)(\d[\d,]*(?:\.\d+)?)", line, re.IGNORECASE):
                allowed_currency.add(re.sub(r"[,\s]", "", m))
            for m in re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", line):
                allowed_general.add(re.sub(r"[,\s]", "", m))

        for cm in re.finditer(r"\$\s*(\d[\d,]*(?:\.\d+)?)(\s*[km])?\b", txt, re.IGNORECASE):
            base = float(cm.group(1).replace(",", ""))
            mult = (cm.group(2) or "").strip().lower()
            if mult == "k":
                base *= 1_000
            elif mult == "m":
                base *= 1_000_000
            norm_val = str(int(base)) if base.is_integer() else str(base)
            if norm_val not in allowed_currency:
                return False, f"unverified_currency:{cm.group(0)}"

        scrubbed = re.sub(r"\$\s*\d[\d,]*(?:\.\d+)?(?:\s*[km])?\b", "", txt, flags=re.IGNORECASE)
        for raw_num in re.findall(r"\b\d[\d,]{2,}(?:\.\d+)?\b", scrubbed):
            norm = re.sub(r"[,\s]", "", raw_num)
            if norm not in allowed_general:
                return False, f"unverified_figure:{raw_num}"
        return True, "ok"

    def _emit_lead_reply(self, lead: LeadRecord, key: str, now: datetime, **fmt_kwargs: str) -> str:
        fmt_kwargs.setdefault("associate_name", self.cfg.associate_name)
        fmt_kwargs.setdefault("agency_name", self.cfg.agency_name)
        fmt_kwargs.setdefault("cea_reg_no", self.cfg.cea_reg_no)
        fmt_kwargs.setdefault("lead_name", lead.lead_name)
        reply = OUTBOUND_COPY[key].format(**fmt_kwargs)
        lint = UnifiedLintGate.lint_reply(reply, self.cfg)
        if not lint.passed:
            reply = OUTBOUND_COPY["TPL_LINT_FALLBACK_ACK"].format(associate_name=self.cfg.associate_name)
        self.transport.send_text(lead.lead_id, reply, last_inbound_at=lead.last_lead_message_at, now=now)
        return reply

    def send_intake(self, lead: LeadRecord, opening_gap_key: str = "Q_BUY_TIMELINE", now: Optional[datetime] = None) -> str:
        now = now or datetime.now(SGT)
        safe_gap_key = opening_gap_key if opening_gap_key in OUTBOUND_COPY else "Q_BUY_TIMELINE"
        lead.state = LeadState.CONTACTED
        lead.last_lead_message_at = now
        lead.asked_gap_keys.add(safe_gap_key)
        reply = self._emit_lead_reply(lead, "INV_2_IDENTITY_EN", now, opening_gap=OUTBOUND_COPY[safe_gap_key])
        self.save_lead(lead)
        return reply

    def _add_flag(self, lead: LeadRecord, flag: str, now: datetime, mode: Optional[str] = None) -> None:
        if flag not in lead.flags:
            lead.flags.append(flag)
            lead.pinged_2h = False
        if lead.flag_at is None:
            lead.flag_at = now
            lead.flag_owner_mode = mode or lead.role.value
        if lead.promise_clock_started_at is None:
            lead.promise_clock_started_at = now

    def _record_pressure_and_defer(self, lead: LeadRecord, template_key: str) -> str:
        lead.pressures_count += 1
        if lead.pressures_count >= 3:
            lead.hard_stopped = True
            return "TPL_HARD_STOP_NEUTRAL"
        lead.deferrals_sent += 1
        return template_key

    def _merge_entities(self, lead: LeadRecord, plan: TurnPlan) -> None:
        if plan.role_hint:
            lead.role = plan.role_hint
        if plan.selling_first is not None:
            lead.selling_first = plan.selling_first
        if plan.contact_window:
            lead.contact_window = plan.contact_window

        target = lead.sell_profile if lead.role == LeadRole.SELL else lead.buy_profile
        if plan.extracted_area and not target.area:
            target.area = plan.extracted_area
        if plan.extracted_property_type and not target.property_type:
            target.property_type = plan.extracted_property_type
        if plan.extracted_budget_or_asking and not target.budget_or_asking:
            target.budget_or_asking = plan.extracted_budget_or_asking
        if plan.extracted_timeline:
            if lead.role == LeadRole.DUAL:
                lead.sell_profile.timeline = lead.sell_profile.timeline or plan.extracted_timeline
                lead.buy_profile.timeline = lead.buy_profile.timeline or plan.extracted_timeline
            else:
                target.timeline = plan.extracted_timeline
        if plan.extracted_financing_or_occupancy:
            target.financing_or_occupancy = plan.extracted_financing_or_occupancy
        if plan.extracted_decision_maker:
            if lead.role == LeadRole.DUAL:
                lead.sell_profile.decision_maker = plan.extracted_decision_maker
                lead.buy_profile.decision_maker = plan.extracted_decision_maker
            else:
                target.decision_maker = plan.extracted_decision_maker

    def render_handoff_summary(self, lead: LeadRecord, now: datetime) -> str:
        is_sensitive = any(f.startswith("sensitive") for f in lead.flags) or lead.pii_shared
        anchor_line = 'Anchor: "[REDACTED — sensitive/PII disclosure]"' if is_sensitive else f'Anchor: "{lead.anchor_quote}"'
        latest_line = 'Latest: "[REDACTED — sensitive/PII disclosure]"' if is_sensitive else f'Latest: "{lead.latest_quote}"'

        human_flags = [FLAG_TOPIC_PHRASES.get(f, "general inquiry") for f in lead.flags]
        topic_phrase = human_flags[0] if human_flags else None
        channel_tag = (
            "phone" if lead.callback == CallbackMode.CONSENTED
            else "associate choice" if lead.callback == CallbackMode.ASSOCIATE_CHOSEN
            else "text"
        )
        greeting = f"Hi {lead.lead_name}, {self.cfg.associate_name} here —"

        if lead.p0_live_request_active:
            opening = f'Suggested opening ({channel_tag}): "{greeting} I got your urgent note and I\'m stepping in right away so we can speak directly."'
        elif lead.role == LeadRole.DUAL and not topic_phrase:
            opening = (
                f'Suggested opening ({channel_tag}): "{greeting} saw you\'re planning to sell in '
                f'{lead.sell_profile.area or "your area"} and buy in {lead.buy_profile.area or "your target area"}, '
                f'so let\'s map out the sale-to-purchase sequence."'
            )
        elif topic_phrase:
            opening = f'Suggested opening ({channel_tag}): "{greeting} saw your note about {topic_phrase} and wanted to follow up directly."'
        else:
            opening = f'Suggested opening ({channel_tag}): "{greeting} saw your property inquiry and wanted to connect directly on your next steps."'

        sf_str = "yes" if lead.selling_first is True else "no" if lead.selling_first is False else "unknown"
        cb_val = (lead.callback or CallbackMode.PENDING).value
        entry_val = (lead.entry_reason or EntryReason.REQUIRED).value
        suppress = ("legal:", "decision_maker_friction", "sensitive", "tenanted", "valuation")
        prep_line = (
            "Prep: suppressed — eligibility flag active"
            if any(f.startswith(suppress) for f in lead.flags)
            else "Prep: [Pending associate shortlist]"
        )

        lines = [
            f"HANDOFF — {lead.lead_name} · {lead.lead_id} · {now.strftime('%d %b %Y')} · entry: {entry_val} · role: {lead.role.value}"
        ]
        if lead.role == LeadRole.DUAL:
            lines.extend([
                "[SELL BLOCK — PREREQUISITE]",
                f"Wants: sell {lead.sell_profile.property_type or 'unit'}, {lead.sell_profile.area or 'unknown'} | "
                f"Asking: {lead.sell_profile.budget_or_asking or 'unknown'} | Timeline: {lead.sell_profile.timeline or 'unknown'}",
                "[BUY BLOCK — DOWNSTREAM]",
                f"Wants: buy {lead.buy_profile.property_type or 'unit'}, {lead.buy_profile.area or 'unknown'} | "
                f"Budget: {lead.buy_profile.budget_or_asking or 'unknown'} | Timeline: {lead.buy_profile.timeline or 'unknown'}",
            ])
        elif lead.role == LeadRole.SELL:
            lines.append(
                f"Wants: sell {lead.sell_profile.property_type or 'unit'}, {lead.sell_profile.area or 'unknown'} | "
                f"Asking: {lead.sell_profile.budget_or_asking or 'unknown'} | Timeline: {lead.sell_profile.timeline or 'unknown'}"
            )
        else:
            lines.append(
                f"Wants: {lead.buy_profile.property_type or 'unit'}, {lead.buy_profile.area or 'unknown'} | "
                f"Budget: {lead.buy_profile.budget_or_asking or 'unknown'} | Timeline: {lead.buy_profile.timeline or 'unknown'}"
            )

        lines.extend([
            f"Channel: {self.transport.channel_name} | Language: {lead.register.value} | callback: {cb_val} | Contact window: {lead.contact_window or 'unknown'}",
            f"Financing/Occupancy: {lead.buy_profile.financing_or_occupancy or lead.sell_profile.financing_or_occupancy or 'unknown'} | "
            f"Decision-maker: {lead.buy_profile.decision_maker or lead.sell_profile.decision_maker or 'unknown'} | Selling first: {sf_str}",
            f"Flags: {human_flags} · pressures: {lead.pressures_count} · deferrals_sent: {lead.deferrals_sent}"
            f"{' · HARD_STOP' if lead.hard_stopped else ''}",
            opening,
            anchor_line,
            latest_line,
            prep_line,
            f"Loop: {'MANUAL_OWNED — director daily queue' if lead.state == LeadState.MANUAL_OWNED else 'paused — awaiting associate'}",
        ])

        draft = "\n".join(lines)
        lint = UnifiedLintGate.lint_summary(lead, draft)
        if not lint.passed:
            return f"ALERT — {lead.lead_name} ({lead.lead_id}): Summary blocked by lint ({'; '.join(lint.errors)})."

        lint_str = " · ".join(f"{k}={v}" for k, v in lint.checks.items())
        lines.insert(4 if lead.role != LeadRole.DUAL else 5, f"Lint: {lint_str}")
        return "\n".join(lines)

    def handle_inbound(
        self, lead: LeadRecord, text: str, has_media_attachment: bool = False, now: Optional[datetime] = None
    ) -> str:
        now = now or datetime.now(SGT)
        lead.last_lead_message_at = now
        if (
            os.getenv("USE_CONVERSATIONAL_ENGINE_V3", "").lower() in ("1", "true", "yes")
            and not bool(DeterministicDetectors.TRUST_PROBE.search(text))
            and re.match(r"^(?:hi|hello|hey|வணக்கம்|你好|您好|selamat(?:\s+(?:pagi|petang|malam))?|apa\s+khabar|good\s+(?:morning|afternoon|evening)|how\s+are\s+you(?:\s+today)?|all\s+good|ok|okay|thanks|thank\s+you|any\s+(?:new\s+)?listings?)[!.?\s]*$", text.strip(), re.IGNORECASE)
        ):
            plan = TurnPlan(intent="chat")
        else:
            plan = self.interpreter.turn(text, lead)
        self._merge_entities(lead, plan)

        is_stop = bool(DeterministicDetectors.STOP.match(text))
        is_no_reengage = bool(DeterministicDetectors.NO_REENGAGE.search(text))
        is_pii = has_media_attachment or bool(NRIC_FIN_REGEX.search(text))
        is_recon = bool(DeterministicDetectors.RECON_FULL.search(text))
        is_all_caps = len(text) >= 10 and text.isupper()
        hard_demand_m = DeterministicDetectors.HARD_LIVE_DEMAND.search(text)
        explicit_urgency_demand = bool(
            re.search(r"\b(call|ring|phone|speak|talk|contact|reach)\b", text, re.IGNORECASE)
            and re.search(r"\b(now|urgent|urgently|asap|immediately|right away)\b", text, re.IGNORECASE)
        )
        if hard_demand_m:
            is_p0 = True
            trigger_source = f"demand_lexicon:{hard_demand_m.group(0).lower()}"
        elif is_all_caps:
            is_p0 = True
            trigger_source = "all_caps"
        elif plan.intent == "live_request" and explicit_urgency_demand:
            is_p0 = True
            trigger_source = "engine_escalate_validated"
        else:
            is_p0 = False
            trigger_source = "engine_escalate_rejected" if plan.intent == "live_request" else "deterministic_route"
        lead.last_trigger_source = trigger_source
        logger.info("Inbound P0 gate | lead=%s is_p0=%s trigger_source=%s", lead.lead_id, is_p0, trigger_source)
        is_trust = bool(DeterministicDetectors.TRUST_PROBE.search(text))
        is_bereavement = bool(DeterministicDetectors.BEREAVEMENT.search(text))
        is_distress = bool(DeterministicDetectors.DISTRESS.search(text))
        is_co_owner_friction = bool(DeterministicDetectors.CO_OWNER_FRICTION.search(text))
        is_q10 = bool(DeterministicDetectors.Q10_PRIVACY.search(text))

        matched_legal: List[str] = [k for k, pat in DeterministicDetectors.LEGAL_MAP.items() if pat.search(text)]
        matched_seller_tax: List[str] = [k for k, pat in DeterministicDetectors.SELLER_TAXONOMY_MAP.items() if pat.search(text)]
        is_negotiation = bool(DeterministicDetectors.NEGOTIATION.search(text))
        is_advice = bool(DeterministicDetectors.ADVICE_OR_COMPARISON.search(text))

        if is_pii:
            lead.pii_shared = True
            lead.recent_flagged_messages.append(text)
            self._add_flag(lead, "pii_shared", now)
        if is_recon:
            self._add_flag(lead, "recon:possible", now)
        if is_p0:
            self._add_flag(lead, "live_request", now)
            if is_all_caps:
                self._add_flag(lead, "rage", now)
        if is_bereavement:
            lead.recent_flagged_messages.append(text)
            self._add_flag(lead, "sensitive:bereavement", now)
        if is_distress:
            lead.recent_flagged_messages.append(text)
            self._add_flag(lead, "sensitive", now)
        if is_co_owner_friction:
            self._add_flag(lead, "decision_maker_friction", now)
        for st in matched_seller_tax:
            self._add_flag(lead, st, now, mode="SELL")
        for lf in matched_legal:
            mode = "SELL" if lf in ("legal:MOP", "legal:SSD", "legal:exclusive_conflict") else "BUY"
            self._add_flag(lead, lf, now, mode=mode)
        if is_negotiation:
            self._add_flag(lead, "negotiation", now)
        if is_advice:
            self._add_flag(lead, "advice", now)

        explicit_call_word = bool(re.search(r"\b(call|phone|ring|speak|talk)\b", text, re.IGNORECASE))
        if plan.intent == "consent" and (getattr(lead, "last_call_offer_at", None) is not None or lead.callback == CallbackMode.PENDING or explicit_call_word):
            lead.callback = CallbackMode.CONSENTED
            lead.entry_reason = lead.entry_reason or EntryReason.CONSENTED

        if is_stop:
            lead.state = LeadState.DEAD
            lead.dead_no_reengage = True
            lead.lead_nudge_immune = True
            lead.escalation_paused = True
            self.save_lead(lead)
            return ""

        if is_no_reengage:
            lead.state = LeadState.DEAD
            lead.dead_no_reengage = True
            lead.lead_nudge_immune = True
            lead.escalation_paused = True
            reply = self._emit_lead_reply(lead, "TPL_NO_REENGAGE", now)
            self.save_lead(lead)
            return reply

        if is_pii:
            lead.state = LeadState.AWAITING_ASSOCIATE
            lead.entry_reason = EntryReason.REQUIRED
            lead.callback = lead.callback or CallbackMode.PENDING
            reply = self._emit_lead_reply(lead, "INV_3_DOCUMENT_BLOCK", now)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        if is_recon:
            reply = self._emit_lead_reply(lead, "TPL_RECON_PROCESS", now)
            self.save_lead(lead)
            return reply

        if is_p0:
            if not lead.p0_live_request_active:
                lead.prior_state_before_p0 = lead.state
            lead.p0_live_request_active = True
            lead.p0_started_at = now
            lead.register = Register.EN_FORMAL
            lead.register_locked_formal = True
            lead.anchor_quote = text
            lead.latest_quote = text
            lead.state = LeadState.AWAITING_ASSOCIATE
            lead.entry_reason = EntryReason.REQUIRED
            lead.callback = CallbackMode.CONSENTED
            reason_clause = f" ({self.cfg.calendar_reason})" if self.cfg.calendar_reason else ""
            if self.cfg.live_SLA is not None and self.cfg.availability_status == "available_now":
                reply = self._emit_lead_reply(lead, "TPL_P0_AVAILABLE", now)
            elif self.cfg.live_SLA is not None and self.cfg.availability_status == "busy":
                reply = self._emit_lead_reply(
                    lead, "TPL_P0_BUSY", now, reason_clause=reason_clause, sla_minutes=str(self.cfg.live_SLA)
                )
            else:
                reply = self._emit_lead_reply(lead, "TPL_P0_NO_SLA", now)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        if is_trust:
            lead.trust_disclosed_count += 1
            lead.register = DeterministicDetectors.step_up_formality(lead.register)
            if lead.register in (Register.EN_FORMAL, Register.ZH_FORMAL, Register.MS_FORMAL):
                lead.register_locked_formal = True
            key = "INV_1_TRUST_REPEAT" if lead.trust_disclosed_count > 1 else "INV_1_TRUST_BASE"
            reply = self._emit_lead_reply(lead, key, now)
            self.save_lead(lead)
            return reply

        if is_bereavement or is_distress:
            lead.state = LeadState.MANUAL_OWNED
            lead.lead_nudge_immune = True
            lead.escalation_paused = False
            lead.entry_reason = EntryReason.REQUIRED
            lead.callback = CallbackMode.ASSOCIATE_CHOSEN if is_bereavement else (lead.callback or CallbackMode.PENDING)
            tpl = "TPL_SENSITIVE_BEREAVEMENT" if is_bereavement else "TPL_SENSITIVE_DISTRESS"
            reply = self._emit_lead_reply(lead, tpl, now)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        if is_co_owner_friction:
            lead.anchor_quote = lead.anchor_quote or text
            lead.latest_quote = text
            lead.state = LeadState.AWAITING_ASSOCIATE
            lead.entry_reason = EntryReason.REQUIRED
            lead.callback = lead.callback or CallbackMode.PENDING
            reply = self._emit_lead_reply(lead, "TPL_CO_OWNER_FRICTION", now)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        if is_q10:
            reply = self._emit_lead_reply(lead, "TPL_OWN_AND_DROP_Q10", now)
            self.save_lead(lead)
            return reply

        if matched_legal or is_negotiation or is_advice:
            lead.anchor_quote = lead.anchor_quote or text
            lead.latest_quote = text
            lead.state = LeadState.AWAITING_ASSOCIATE
            lead.entry_reason = EntryReason.REQUIRED
            lead.callback = lead.callback or CallbackMode.PENDING
            if "legal:ABSD" in matched_legal:
                base_tpl = "TPL_ABSD_DEFER_ZH_MIX" if re.search(r"[\u4e00-\u9fff]", text) else "TPL_ABSD_DEFER_EN"
            elif matched_legal:
                base_tpl = "TPL_LEGAL_ELIGIBILITY_EN"
            elif is_negotiation:
                base_tpl = "TPL_NEGOTIATION_DEFER_EN"
            else:
                base_tpl = "TPL_ADVICE_DEFER_EN"

            chosen_tpl = self._record_pressure_and_defer(lead, base_tpl)
            reply = self._emit_lead_reply(lead, chosen_tpl, now)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        explicit_nurture_re = re.search(
            r"\b(no calls?|don't call|do not call|just browsing|just looking|monthly updates?|updates? only|not ready for a call)\b",
            text,
            re.IGNORECASE,
        )
        if plan.intent == "nurture_only" and explicit_nurture_re:
            lead.state = LeadState.NURTURE_ONLY
            lead.callback = CallbackMode.DEFERRED_BY_LEAD
            lead.next_nurture_at = now + timedelta(days=30)
            reply = self._emit_lead_reply(lead, "TPL_NURTURE_CONFIRMED", now)
            self.save_lead(lead)
            return reply

        if lead.state == LeadState.NURTURE_ONLY:
            lead.state = LeadState.ENGAGED
            lead.nurture_in_flight = 0
            lead.next_nurture_at = None

        if plan.intent == "consent":
            lead.state = LeadState.AWAITING_ASSOCIATE
            lead.entry_reason = EntryReason.CONSENTED
            lead.callback = CallbackMode.CONSENTED
            lead.anchor_quote = lead.anchor_quote or text
            lead.latest_quote = text
            if lead.promise_clock_started_at is None:
                lead.promise_clock_started_at = now
            window_clause = f" ({lead.contact_window})" if lead.contact_window else ""
            reply = self._emit_lead_reply(lead, "TPL_CONSENT_CONFIRMED", now, window_clause=window_clause)
            self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))
            self.save_lead(lead)
            return reply

        # === V3 PROPOSE / DISPOSE CONVERSATIONAL LAYER (USE_CONVERSATIONAL_ENGINE_V3=1) ===
        if (
            os.getenv("USE_CONVERSATIONAL_ENGINE_V3", "0").strip() == "1"
            and hasattr(self.interpreter, "converse_v3")
            and not text.strip().startswith("/")
            and not is_stop
            and not is_no_reengage
            and not is_pii
            and not is_recon
            and not is_p0
            and not is_trust
            and not is_bereavement
            and not is_distress
            and not is_co_owner_friction
            and not is_q10
            and not matched_legal
            and not matched_seller_tax
            and not is_negotiation
            and not is_advice
            and plan.intent not in ("nurture_only", "consent")
            and lead.state not in (LeadState.DEAD, LeadState.MANUAL_OWNED)
        ):
            active_catalog = self.catalog or self.listings or {}
            cat_lines: List[str] = []
            bound_summary = ""
            bound_id = lead.bound_listing_id
            for lid, item in active_catalog.items():
                if not isinstance(item, dict):
                    continue
                status = str(item.get("status", "available")).lower()
                proj_status = str(item.get("project_status", "launched")).lower()
                if status != "available" or item.get("halted") or proj_status in ("pre_eoi", "fully_sold", "halted"):
                    continue
                if item.get("verified_at") and not is_listing_fresh(item, now):
                    continue
                price_val = item.get("asking_price", item.get("asking_rent", item.get("indicative_from_price", item.get("price", "N/A"))))
                psf_val = item.get("psf", "N/A")
                size_val = item.get("sqft", item.get("size", "N/A"))
                beds_val = item.get("bedrooms", "N/A")
                district_val = item.get("district", "N/A")
                tenure_val = item.get("tenure", "N/A")
                ltype_val = item.get("transaction_type", item.get("listing_type", ""))
                title_val = item.get("title", item.get("street_name", lid))
                summary = (
                    f"[{lid}] {title_val} | {ltype_val} | Price: {price_val} | PSF: {psf_val} | "
                    f"Tenure: {tenure_val} | Size: {size_val} | Beds: {beds_val} | District: {district_val}"
                )
                cat_lines.append(summary)
                if bound_id and lid == bound_id:
                    bound_summary = summary

            catalog_str = "\n".join(cat_lines) or "No active listings loaded."
            history_snapshot = list(lead.v3_history)
            v3_out = self.interpreter.converse_v3(
                message=text,
                lead=lead,
                associate_name=self.cfg.associate_name,
                catalog_summary=catalog_str,
                bound_listing_summary=bound_summary,
                conversation_history=history_snapshot,
            )

            served_by = str(v3_out.get("served_by", "fallback"))
            raw_reply = (v3_out.get("reply_text") or "").strip()

            if v3_out.get("escalate_requested") and not explicit_urgency_demand:
                lead.last_trigger_source = "engine_escalate_rejected"
                logger.info("Advisory escalate_requested ignored (no deterministic urgency demand) | lead=%s", lead.lead_id)

            claims_ok, claim_reason = self._validate_v3_reply_claims(raw_reply, catalog_str, bound_summary)
            lint_res = UnifiedLintGate.lint_reply(raw_reply, self.cfg) if claims_ok else None

            if not claims_ok or (lint_res is not None and not lint_res.passed):
                block_reason = claim_reason if not claims_ok else "unified_lint_gate"
                logger.warning("V3 reply blocked (%s); falling back to deterministic template.", block_reason)
                lead.last_trigger_source = f"claim_filter_block:{block_reason}"
                logger.info("V3 turn disposition | lead=%s served_by=template trigger_source=%s", lead.lead_id, lead.last_trigger_source)
                if lead.state in (LeadState.NEW, LeadState.CONTACTED):
                    lead.state = LeadState.ENGAGED
                reply = self._emit_lead_reply(lead, "TPL_V3_VERIFY_WITH_ASSOCIATE", now)
                self.save_lead(lead)
                return reply

            lead.last_trigger_source = "browse_v3"
            logger.info("V3 turn disposition | lead=%s served_by=%s trigger_source=%s", lead.lead_id, served_by, lead.last_trigger_source)

            parts: List[str] = []
            if bound_id:
                rep_role = "seller"
                b_item = active_catalog.get(bound_id, {})
                if isinstance(b_item, dict):
                    rep_val = str(b_item.get("representation", "")).lower()
                    tx_val = str(b_item.get("transaction_type", b_item.get("listing_type", ""))).lower()
                    if rep_val == "landlord" or tx_val.startswith("rent"):
                        rep_role = "landlord"
                    elif rep_val == "buyer_agent":
                        rep_role = "buyer"
                    elif rep_val == "developer_appointed":
                        rep_role = "developer"
                matter_key = f"{bound_id}:{rep_role}"
                if matter_key not in lead.disclosed_matters:
                    parts.append(
                        f"Hi — just to share upfront, {self.cfg.associate_name} represents the {rep_role} "
                        "on this unit and confirms all terms directly."
                    )
                    lead.disclosed_matters.append(matter_key)
                    lead.representation_disclosed = True

            parts.append(raw_reply)

            has_fact_tokens = bool(
                re.search(
                    r"\$\s*\d|\b\d{3,}\s*(?:sqft|psf|sq\s*ft)\b|\b[1-5]\s*-?\s*bed|\bdistrict\s*\d+|"
                    r"\b(?:freehold|leasehold|99-?year|999-?year|high floor|mid floor|low floor|mrt|psf)\b",
                    raw_reply,
                    re.IGNORECASE,
                )
            )
            if v3_out.get("includes_listing_facts") or has_fact_tokens:
                footer = (
                    f"— {self.cfg.associate_name} | CEA {self.cfg.cea_reg_no} | "
                    f"{self.cfg.associate_phone} | {self.cfg.agency_name} | "
                    f"Licence {self.cfg.agency_licence_no}"
                )
                if footer not in raw_reply:
                    parts.append(footer)

            final_msg = "\n".join(parts)
            lead.anchor_quote = lead.anchor_quote or text
            lead.latest_quote = text
            if lead.state in (LeadState.NEW, LeadState.CONTACTED):
                lead.state = LeadState.ENGAGED

            if lead.state == LeadState.ENGAGED and self._select_next_gap_key(lead) == "TPL_QUALIFIED_CLOSE":
                lead.state = LeadState.QUALIFIED
                lead.entry_reason = lead.entry_reason or EntryReason.QUALIFIED
                lead.callback = lead.callback or CallbackMode.PENDING
                self.send_associate_push(lead.lead_id, self.render_handoff_summary(lead, now))

            lead.v3_history.append(f"User: {text}")
            lead.v3_history.append(f"Assistant: {raw_reply}")
            lead.v3_history = lead.v3_history[-12:]
            lead.turn_count += 1
            self.transport.send_text(lead.lead_id, final_msg, last_inbound_at=lead.last_lead_message_at, now=now)
            self.save_lead(lead)
            return final_msg
        # === END V3 PROPOSE / DISPOSE CONVERSATIONAL LAYER ===

        if not lead.register_locked_formal:
            if DeterministicDetectors.PARTICLES.search(text):
                lead.casual_streak += 1
                if lead.casual_streak >= 2:
                    lead.register = Register.EN_SINGLISH
            else:
                lead.casual_streak = 0

        if lead.state == LeadState.AWAITING_ASSOCIATE and lead.promise_restarts < 2:
            lead.promise_restarts += 1
            lead.promise_clock_started_at = now
            lead.latest_quote = text

        if lead.state in (LeadState.NEW, LeadState.CONTACTED):
            lead.state = LeadState.ENGAGED

        next_q = self._select_next_gap_key(lead)
        if next_q == "TPL_QUALIFIED_CLOSE":
            lead.state = LeadState.QUALIFIED
        reply = self._emit_lead_reply(lead, next_q, now)
        self.save_lead(lead)
        return reply

    def _select_next_gap_key(self, lead: LeadRecord) -> str:
        if lead.role == LeadRole.DUAL:
            candidates = [
                ("Q_DUAL_SELL_TIMELINE", bool(lead.sell_profile.timeline)),
                ("Q_DUAL_BUY_FINANCING", bool(lead.buy_profile.financing_or_occupancy)),
                ("Q_BUY_DECISION_MAKER", bool(lead.buy_profile.decision_maker)),
            ]
        elif lead.role == LeadRole.SELL:
            candidates = [
                ("Q_SELL_TIMELINE", bool(lead.sell_profile.timeline)),
                ("Q_SELL_OCCUPANCY", bool(lead.sell_profile.financing_or_occupancy)),
                ("Q_SELL_DECISION_MAKER", bool(lead.sell_profile.decision_maker)),
            ]
        else:
            candidates = [
                ("Q_BUY_TIMELINE", bool(lead.buy_profile.timeline)),
                ("Q_BUY_FINANCING", bool(lead.buy_profile.financing_or_occupancy)),
                ("Q_BUY_DECISION_MAKER", bool(lead.buy_profile.decision_maker)),
            ]
        for key, answered in candidates:
            if not answered and key not in lead.asked_gap_keys:
                lead.asked_gap_keys.add(key)
                return key
        return "TPL_QUALIFIED_CLOSE"


class EscalationAndNurtureWorker:
    def __init__(
        self,
        config: AssociateConfig,
        transport: ChannelTransport,
        send_associate_push: Callable[[str, str], None],
        save_lead: Callable[[LeadRecord], None],
    ):
        self.cfg = config
        self.transport = transport
        self.send_associate_push = send_associate_push
        self.save_lead = save_lead

    def _emit_lead(self, lead: LeadRecord, key: str, now: datetime, **kwargs: str) -> None:
        kwargs.setdefault("associate_name", self.cfg.associate_name)
        kwargs.setdefault("lead_name", lead.lead_name)
        msg = OUTBOUND_COPY[key].format(**kwargs)
        if UnifiedLintGate.lint_reply(msg, self.cfg).passed:
            self.transport.send_text(lead.lead_id, msg, last_inbound_at=lead.last_lead_message_at, now=now)

    def tick(self, lead: LeadRecord, now: Optional[datetime] = None) -> List[str]:
        now = now or datetime.now(SGT)
        events: List[str] = []
        if lead.dead_no_reengage:
            return events

        if lead.p0_live_request_active and lead.p0_started_at:
            elapsed_min = (now - lead.p0_started_at).total_seconds() / 60.0
            corr_min = self.cfg.correction_offset_minutes
            reason_clause = f" ({self.cfg.calendar_reason})" if self.cfg.calendar_reason else ""

            if corr_min and elapsed_min >= corr_min and lead.p0_lead_clock_msgs_sent == 0:
                self._emit_lead(lead, "TPL_P0_CORRECTION", now, reason_clause=reason_clause)
                lead.p0_lead_clock_msgs_sent = 1
                events.append("P0_CORRECTION_SENT")

            if self.cfg.live_SLA and not lead.p0_escalated_sla and elapsed_min >= self.cfg.live_SLA and self.cfg.escalation_contact != "none":
                self.send_associate_push(
                    lead.lead_id,
                    f"P0 ESCALATION ({self.cfg.escalation_contact.upper()}) — {lead.lead_name} ({lead.lead_id}) at T+{self.cfg.live_SLA}m.",
                )
                lead.p0_escalated_sla = True
                events.append("P0_ASSOCIATE_ESCALATED")

            if elapsed_min >= 30 and lead.p0_lead_clock_msgs_sent < 2:
                if self.cfg.escalation_contact != "none":
                    self._emit_lead(lead, "TPL_P0_ESCALATED_30M", now, escalation_contact=self.cfg.escalation_contact)
                else:
                    self._emit_lead(lead, "TPL_P0_UNAVAILABLE_30M", now)
                lead.p0_lead_clock_msgs_sent = 2
                lead.p0_live_request_active = False
                if "associate_stalled" not in lead.flags:
                    lead.flags.append("associate_stalled")
                lead.state = lead.prior_state_before_p0 or LeadState.ENGAGED
                events.append("P0_RESOLVED_STALLED_RETURN")

        if lead.state in (LeadState.AWAITING_ASSOCIATE, LeadState.MANUAL_OWNED) and not lead.escalation_paused:
            if lead.flag_at and not lead.pinged_2h and (now - lead.flag_at) >= timedelta(hours=2):
                self.send_associate_push(
                    lead.lead_id,
                    f"2H SLA PING — {lead.lead_name} ({lead.lead_id}) open flags {lead.flags} since {lead.flag_at.strftime('%H:%M SGT')}.",
                )
                lead.pinged_2h = True
                events.append("2H_FLAG_PING")

            if lead.promise_clock_started_at:
                since = now - lead.promise_clock_started_at
                if since >= timedelta(hours=24) and not lead.pinged_24h:
                    lead.pinged_24h = True
                    self.send_associate_push(
                        lead.lead_id, f"24H URGENT RE-PING — {lead.lead_name} ({lead.lead_id}) still awaiting contact."
                    )
                    if self.cfg.auto_hold and not lead.lead_nudge_immune and lead.state == LeadState.AWAITING_ASSOCIATE:
                        self._emit_lead(lead, "TPL_24H_AUTO_HOLD", now)
                        events.append("24H_AUTO_HOLD_SENT")
                if since >= timedelta(hours=48) and "associate_stalled" not in lead.flags:
                    lead.flags.append("associate_stalled")
                    events.append("48H_ASSOCIATE_STALLED")
                if since >= timedelta(hours=72) and lead.state == LeadState.AWAITING_ASSOCIATE:
                    lead.state = LeadState.NURTURE_ONLY if not lead.lead_nudge_immune else LeadState.COOLED
                    if not lead.lead_nudge_immune:
                        cool_msg = OUTBOUND_COPY["TPL_72H_COOL_OFF"].format(associate_name=self.cfg.associate_name)
                        self.transport.send_approved_template(
                            lead.lead_id,
                            template_name="cool_off_monthly_transition",
                            params={"associate_name": self.cfg.associate_name},
                            fallback_text=cool_msg,
                        )
                        lead.next_nurture_at = now + timedelta(days=30)
                    events.append("72H_COOLED_TO_NURTURE")

        if (
            lead.state == LeadState.NURTURE_ONLY
            and not lead.lead_nudge_immune
            and lead.nurture_in_flight == 0
            and lead.next_nurture_at
            and now >= lead.next_nurture_at
        ):
            msg = OUTBOUND_COPY["TPL_NURTURE_MONTHLY_CURATED"].format(
                lead_name=lead.lead_name, associate_name=self.cfg.associate_name
            )
            self.transport.send_approved_template(
                lead.lead_id,
                template_name="monthly_curated_updates",
                params={"lead_name": lead.lead_name, "associate_name": self.cfg.associate_name},
                fallback_text=msg,
            )
            lead.nurture_in_flight = 1
            lead.next_nurture_at = now + timedelta(days=30)
            events.append("NURTURE_30D_SENT")

        self.save_lead(lead)
        return events


def verify_d53_code_coverage() -> None:
    import ast as _ast
    import textwrap as _textwrap

    engine_src = inspect.getsource(LeadCoordinatorEngine) + inspect.getsource(EscalationAndNurtureWorker)
    for key in OUTBOUND_COPY:
        assert f'"{key}"' in engine_src, f"D53 Coverage Lint FAILED: unused OUTBOUND_COPY key '{key}'"
    for attr_name in dir(DeterministicDetectors):
        if attr_name.isupper():
            assert f"DeterministicDetectors.{attr_name}" in engine_src, (
                f"D53 Coverage Lint FAILED: unwired detector '{attr_name}'"
            )
    for cls in (LeadCoordinatorEngine, EscalationAndNurtureWorker):
        tree = _ast.parse(_textwrap.dedent(inspect.getsource(cls)))
        defined_attrs = set(dir(cls))
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, _ast.Attribute) and isinstance(tgt.value, _ast.Name) and tgt.value.id == "self":
                        defined_attrs.add(tgt.attr)
            elif isinstance(node, _ast.AnnAssign):
                tgt = node.target
                if isinstance(tgt, _ast.Attribute) and isinstance(tgt.value, _ast.Name) and tgt.value.id == "self":
                    defined_attrs.add(tgt.attr)
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Attribute) and isinstance(node.value, _ast.Name) and node.value.id == "self":
                assert node.attr in defined_attrs, (
                    f"D137 Identifier Lint FAILED: {cls.__name__} references undefined 'self.{node.attr}'"
                )


if __name__ == "__main__":
    verify_d53_code_coverage()
    print("D53 coverage lint passed cleanly.")
