"""Typed inter-agent, approval, brief, and audit contracts."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

ActionTier = Literal["T0_READ", "T1_STAGE", "T2_MUTATE_LOW", "T3_HIGH_RISK", "BLOCKED"]
ActionStatus = Literal["pending", "approved", "rejected", "executed", "blocked"]
TriageCategory = Literal["bill", "refund", "appointment", "form", "phishing", "info"]


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ActionIntent(BaseModel):
    intent_id: str
    idempotency_key: str
    agent_name: str
    action_type: str  # e.g. "pay_bill", "submit_form", "send_claim", "book_slot"
    tier: ActionTier
    status: ActionStatus = "pending"
    title: str
    summary: str = ""
    risk_reasons: list[str] = Field(default_factory=list)
    payload_preview: dict[str, Any] = Field(default_factory=dict)
    amount_usd: float | None = None
    merchant: str | None = None
    requires_vault_tokens: list[str] = Field(default_factory=list)
    preview_artifact_path: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    decided_at: str | None = None


class TriageItem(BaseModel):
    item_id: str
    source: str
    sender: str
    subject: str
    category: TriageCategory
    urgency: Literal["low", "medium", "high", "critical"]
    summary: str
    sanitized_snippet: str


class AgentTraceEvent(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    agent_name: str
    step: str
    detail: str
    llm_context_preview: str | None = None
    tier: ActionTier | None = None


class AuditEntry(BaseModel):
    id: int | None = None
    intent_id: str | None = None
    agent_name: str
    action_type: str
    tier: ActionTier
    approval_status: str
    inputs_hash: str
    result_summary: str
    created_at: str = Field(default_factory=utc_now_iso)


class VaultEntryView(BaseModel):
    key_name: str
    token: str
    masked_preview: str
    updated_at: str


class MorningBrief(BaseModel):
    generated_at: str = Field(default_factory=utc_now_iso)
    headline: str
    items_triaged: int
    recoverable_refunds_usd: float
    threats_or_anomalies_blocked: int
    pending_approvals: int
    estimated_minutes_saved: int
    triage_items: list[TriageItem] = Field(default_factory=list)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = ""


class VaultSecretCreate(BaseModel):
    key_name: str
    raw_value: str
