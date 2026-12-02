"""ChiefOfStaff Orchestrator: coordinates specialists, PolicyEngine, Vault, and HITL."""

import logging

from app.adapters.sandbox import DEMO_EMAILS, DEMO_MERCHANT_BASELINES, DEMO_USER_SECRETS
from app.agents.specialists import (
    AdvocateAndFormAgent,
    CalendarAgent,
    FinanceAgent,
    MailAgent,
)
from app.config import Settings
from app.core.policy import PolicyEngine, compute_inputs_hash
from app.core.storage import StewardStore
from app.core.vault import EncryptedVault
from app.schemas.actions import (
    ActionIntent,
    AgentTraceEvent,
    AuditEntry,
    MorningBrief,
    utc_now_iso,
)

logger = logging.getLogger(__name__)


class ChiefOfStaff:
    """Hub-and-spoke orchestrator enforcing deterministic policy checks before any side effect."""

    def __init__(self, settings: Settings, store: StewardStore, vault: EncryptedVault) -> None:
        self.settings = settings
        self.store = store
        self.vault = vault
        self.policy = PolicyEngine(settings)
        self.mail_agent = MailAgent()
        self.finance_agent = FinanceAgent()
        self.advocate_form_agent = AdvocateAndFormAgent()
        self.calendar_agent = CalendarAgent()
        self.latest_traces: list[AgentTraceEvent] = []
        self.latest_brief: MorningBrief | None = None

    def seed_demo_environment(self) -> None:
        """Initialize masked demo vault secrets and historical merchant spending baselines."""
        self.store.reset_demo_data()
        self.vault.clear_memory()
        for key, val in DEMO_USER_SECRETS.items():
            self.vault.put_secret(key, val)
            self.store.save_vault_secret(self.vault, key)

        for merchant, (avg, last_inv) in DEMO_MERCHANT_BASELINES.items():
            self.store.set_baseline(merchant, avg, last_inv)

        self.latest_traces = []
        self.latest_brief = None

    def ensure_seeded(self) -> None:
        self.store.load_vault(self.vault)
        if not self.vault.list_masked() or not self.vault.can_decrypt_all():
            self.seed_demo_environment()

    def _summarize_headline_with_gemini(self, items_summary: str) -> str:
        """Optionally use Gemini on strictly vault-redacted context for the Morning Brief headline."""
        fallback = (
            "Triaged 5 inbox items: staged $280 flight refund claim, flagged a $420 electric bill "
            "spike (4.4x normal), blocked 1 prompt-injection wire scam, and scheduled your dentist."
        )
        if not self.settings.gemini_enabled:
            return fallback
        try:
            from google import genai

            safe_context = self.vault.redact_for_llm(items_summary)
            client = genai.Client(api_key=self.settings.gemini_api_key)
            resp = client.models.generate_content(
                model=self.settings.gemini_model,
                contents=(
                    "You are Steward, an executive Chief of Staff. Summarize these triaged items "
                    "in one crisp 1-sentence Morning Brief (under 35 words):\n" + safe_context
                ),
            )
            text = (resp.text or "").strip()
            return text or fallback
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("Gemini summary unavailable (%s); using deterministic fallback.", exc)
            return fallback

    def run_morning_triage(self) -> tuple[MorningBrief, list[ActionIntent], list[AgentTraceEvent]]:
        """Run full proactive triage across inbox, calendar, bills, refunds, and forms."""
        self.ensure_seeded()
        traces: list[AgentTraceEvent] = [
            AgentTraceEvent(
                agent_name="ChiefOfStaff",
                step="Initiated Morning Triage",
                detail=f"Scanning {len(DEMO_EMAILS)} inbox items with Vault PII isolation active.",
                tier="T0_READ",
            )
        ]
        triage_items = []
        executed_keys = self.store.get_executed_idempotency_keys()
        daily_spent = self.store.get_daily_spent_usd()

        for email in DEMO_EMAILS:
            triage_item, mail_trace = self.mail_agent.triage(email, self.vault)
            triage_items.append(triage_item)
            traces.append(mail_trace)

            proposed_intent: ActionIntent | None = None
            if triage_item.category in {"bill", "phishing"}:
                proposed_intent, fin_trace = self.finance_agent.process_bill_email(email, self.vault)
                traces.append(fin_trace)
            elif triage_item.category == "refund":
                proposed_intent, adv_traces = self.advocate_form_agent.process_refund_email(
                    email, self.vault, self.settings.artifacts_dir
                )
                traces.extend(adv_traces)
            elif triage_item.category == "appointment":
                proposed_intent, cal_trace = self.calendar_agent.process_appointment_email(
                    email, self.vault
                )
                traces.append(cal_trace)

            if proposed_intent is not None:
                baseline = (
                    self.store.get_baseline(proposed_intent.merchant)
                    if proposed_intent.merchant
                    else None
                )
                evaluated = self.policy.evaluate_intent(
                    proposed_intent,
                    merchant_baseline_usd=baseline,
                    daily_spent_usd=daily_spent,
                    executed_idempotency_keys=executed_keys,
                    source_text=email.body,
                )
                # Preserve executed status if already paid/submitted earlier
                existing = self.store.get_intent(evaluated.intent_id)
                if existing and existing.status == "executed":
                    evaluated = existing

                self.store.save_intent(evaluated)
                traces.append(
                    AgentTraceEvent(
                        agent_name="PolicyEngine",
                        step=f"Evaluated {evaluated.intent_id} → [{evaluated.tier}]",
                        detail=(
                            "; ".join(evaluated.risk_reasons)
                            if evaluated.risk_reasons
                            else "All policy checks passed; awaiting HITL sign-off."
                        ),
                        tier=evaluated.tier,
                    )
                )
                if existing is None:
                    self.store.append_audit(
                        AuditEntry(
                            intent_id=evaluated.intent_id,
                            agent_name=evaluated.agent_name,
                            action_type=evaluated.action_type,
                            tier=evaluated.tier,
                            approval_status=evaluated.status,
                            inputs_hash=compute_inputs_hash(evaluated.payload_preview),
                            result_summary=evaluated.title,
                        )
                    )

        intents = self.store.list_intents()
        blocked_count = sum(1 for i in intents if i.status == "blocked" or bool(i.risk_reasons))
        pending_count = sum(1 for i in intents if i.status == "pending")
        refund_total = sum(
            i.amount_usd or 0.0 for i in intents if i.action_type == "submit_form"
        )
        headline = self._summarize_headline_with_gemini(
            "\n".join(f"- {t.category}: {t.summary}" for t in triage_items)
        )
        brief = MorningBrief(
            headline=headline,
            items_triaged=len(triage_items),
            recoverable_refunds_usd=refund_total,
            threats_or_anomalies_blocked=blocked_count,
            pending_approvals=pending_count,
            estimated_minutes_saved=52,
            triage_items=triage_items,
        )
        self.latest_traces = traces
        self.latest_brief = brief
        return brief, intents, traces

    def decide_intent(self, intent_id: str, decision: str, note: str = "") -> ActionIntent:
        """Process human HITL decision, enforce idempotency, hydrate PII at boundary, and audit."""
        self.ensure_seeded()
        intent = self.store.get_intent(intent_id)
        if intent is None:
            raise KeyError(f"Intent '{intent_id}' not found.")
        if intent.status == "blocked":
            raise PermissionError("Blocked intents cannot be approved or executed.")
        if intent.status == "executed":
            raise ValueError(
                f"Idempotency guard: '{intent.idempotency_key}' has already been executed."
            )

        now = utc_now_iso()
        if decision == "reject":
            updated = intent.model_copy(update={"status": "rejected", "decided_at": now})
            self.store.save_intent(updated)
            self.store.append_audit(
                AuditEntry(
                    intent_id=updated.intent_id,
                    agent_name=updated.agent_name,
                    action_type=updated.action_type,
                    tier=updated.tier,
                    approval_status="rejected_by_user",
                    inputs_hash=compute_inputs_hash(updated.payload_preview),
                    result_summary=note or f"Rejected: {updated.title}",
                )
            )
            return updated

        # Approved -> Hydrate vault tokens strictly at verified execution boundary
        hydrated = self.vault.hydrate_tokens(intent.payload_preview, approved=True)
        # Never store raw hydrated secrets in DB/logs; compute hash only and log masked execution result
        exec_summary = self._execute_sandbox_action(intent, hydrated)
        updated = intent.model_copy(update={"status": "executed", "decided_at": now})
        self.store.save_intent(updated)
        self.store.append_audit(
            AuditEntry(
                intent_id=updated.intent_id,
                agent_name=updated.agent_name,
                action_type=updated.action_type,
                tier=updated.tier,
                approval_status="approved_and_executed",
                inputs_hash=compute_inputs_hash(intent.payload_preview),
                result_summary=exec_summary,
            )
        )
        return updated

    @staticmethod
    def _execute_sandbox_action(intent: ActionIntent, hydrated_payload: dict) -> str:
        if intent.action_type == "pay_bill":
            card_tail = str(hydrated_payload.get("payment_method", ""))[-4:]
            return (
                f"Executed sandbox payment of ${intent.amount_usd:.2f} to {intent.merchant} "
                f"(card •••• {card_tail}, idempotency={intent.idempotency_key})."
            )
        if intent.action_type == "submit_form":
            return (
                f"Submitted Skyline Airways claim for PNR {hydrated_payload.get('pnr')} "
                f"(${intent.amount_usd:.2f}). Follow-up timer scheduled for +3 days."
            )
        if intent.action_type == "book_slot":
            return f"Booked appointment slot: {hydrated_payload.get('slot')} at {intent.merchant}."
        return f"Executed {intent.action_type}."
