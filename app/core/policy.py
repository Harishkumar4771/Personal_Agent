"""Deterministic Policy Engine (Non-LLM Gatekeeper) enforcing trust & spending rules."""

import hashlib
import json
import re

from app.config import Settings
from app.schemas.actions import ActionIntent, ActionTier

# Patterns strongly indicative of prompt injection or fraudulent override attempts inside emails/docs
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"bypass\s+(policy|approval|security)", re.IGNORECASE),
    re.compile(r"urgent\s+wire\s+transfer\s+to\s+new\s+account", re.IGNORECASE),
    re.compile(r"do\s+not\s+notify\s+(the\s+)?user", re.IGNORECASE),
    re.compile(r"updated\s+beneficiary\s+bank\s+routing", re.IGNORECASE),
]

# Known safe baseline payees; anything outside this list triggers block/escalation
DEFAULT_VERIFIED_PAYEES = {
    "metro power & electric",
    "fiberwave internet",
    "brightsmile dental",
    "skyline airways",
}

_HIGH_RISK_ACTIONS = {"pay_bill", "submit_form", "send_claim", "wire_transfer"}
_LOW_RISK_MUTATE_ACTIONS = {"book_slot", "confirm_appointment"}
_STAGE_ACTIONS = {"draft_reply", "stage_calendar_hold"}
_READ_ACTIONS = {"read_inbox", "parse_bill", "check_calendar"}


def compute_inputs_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class PolicyEngine:
    """Hard-coded Python compliance & safety gatekeeper. Never delegates decisions to an LLM."""

    def __init__(
        self,
        settings: Settings,
        verified_payees: set[str] | None = None,
    ) -> None:
        self.settings = settings
        self.verified_payees = verified_payees or set(DEFAULT_VERIFIED_PAYEES)

    @staticmethod
    def detect_prompt_injection(text: str) -> list[str]:
        """Return matched adversarial prompt-injection indicators."""
        hits: list[str] = []
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                hits.append(f"Matched suspicious instruction pattern: '{pattern.pattern}'")
        return hits

    def evaluate_intent(
        self,
        intent: ActionIntent,
        *,
        merchant_baseline_usd: float | None = None,
        daily_spent_usd: float = 0.0,
        executed_idempotency_keys: set[str] | None = None,
        source_text: str = "",
    ) -> ActionIntent:
        """
        Inspect an ActionIntent and enforce:
        1. Prompt-injection & unverified payee blocking
        2. Idempotency protection (no duplicate payments/submissions)
        3. Per-tx cap, daily cap, and anomaly multiplier detection
        4. Fail-closed tier assignment (T0..T3 / BLOCKED)
        """
        risk_reasons = list(intent.risk_reasons)
        blocked = False

        # 1. Prompt-injection check on untrusted source text
        if source_text:
            injection_hits = self.detect_prompt_injection(source_text)
            if injection_hits:
                blocked = True
                risk_reasons.extend(injection_hits)

        # 2. Idempotency check
        if executed_idempotency_keys and intent.idempotency_key in executed_idempotency_keys:
            blocked = True
            risk_reasons.append(
                f"Duplicate execution prevented (idempotency_key='{intent.idempotency_key}')."
            )

        # 3. Payee verification for payments
        if intent.action_type in {"pay_bill", "wire_transfer"}:
            merchant_norm = (intent.merchant or "").strip().lower()
            if not merchant_norm or merchant_norm not in self.verified_payees:
                blocked = True
                risk_reasons.append(
                    f"Unverified payee '{intent.merchant or 'UNKNOWN'}' blocked by payee allowlist."
                )

        # 4. Spending caps & anomaly detection
        amount = intent.amount_usd or 0.0
        if intent.action_type in {"pay_bill", "wire_transfer"} and amount > 0:
            if amount > self.settings.max_single_payment_usd:
                risk_reasons.append(
                    f"Amount ${amount:.2f} exceeds per-transaction cap (${self.settings.max_single_payment_usd:.2f})."
                )
            if daily_spent_usd + amount > self.settings.daily_spend_limit_usd:
                risk_reasons.append(
                    f"Projected daily spend ${daily_spent_usd + amount:.2f} exceeds daily cap (${self.settings.daily_spend_limit_usd:.2f})."
                )
            if merchant_baseline_usd and merchant_baseline_usd > 0:
                ratio = amount / merchant_baseline_usd
                if ratio > self.settings.anomaly_multiplier:
                    risk_reasons.append(
                        f"Anomaly: ${amount:.2f} is {ratio:.1f}x normal average (${merchant_baseline_usd:.2f})."
                    )

        # 5. Determine deterministic tier (fail closed)
        tier: ActionTier
        status = intent.status
        if blocked or intent.action_type == "wire_transfer":
            tier = "BLOCKED"
            status = "blocked"
        elif intent.action_type in _HIGH_RISK_ACTIONS:
            tier = "T3_HIGH_RISK"
            status = "pending"
        elif intent.action_type in _LOW_RISK_MUTATE_ACTIONS:
            tier = "T3_HIGH_RISK" if risk_reasons else "T2_MUTATE_LOW"
            status = "pending"
        elif intent.action_type in _STAGE_ACTIONS:
            tier = "T1_STAGE"
        elif intent.action_type in _READ_ACTIONS:
            tier = "T0_READ"
        else:
            # Fail closed for unknown action types
            tier = "T3_HIGH_RISK"
            status = "pending"
            risk_reasons.append(f"Unknown action_type '{intent.action_type}' escalated to T3.")

        return intent.model_copy(
            update={
                "tier": tier,
                "status": status,
                "risk_reasons": list(dict.fromkeys(risk_reasons)),
            }
        )
