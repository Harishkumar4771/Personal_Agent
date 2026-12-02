"""Unified persistence layer supporting Supabase (cloud) with SQLite local fallback."""

import json
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

import httpx
from postgrest.exceptions import APIError

from app.config import Settings
from app.core.vault import EncryptedVault
from app.schemas.actions import ActionIntent, AuditEntry, utc_now_iso

logger = logging.getLogger(__name__)


class StewardStore:
    """Stores intents, baselines, encrypted vault secrets, and immutable audit logs."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._supabase = None
        if settings.supabase_enabled:
            try:
                from supabase import create_client

                self._supabase = create_client(
                    settings.supabase_url.strip(),
                    settings.supabase_service_role_key.strip(),
                )
            except (ImportError, OSError, ValueError) as exc:
                logger.warning("Supabase client init failed; using local SQLite fallback: %s", exc)
                self._supabase = None

        self._db_path: Path = settings.local_db_path
        self._init_sqlite()

    @property
    def backend_label(self) -> str:
        return "Supabase (Postgres)" if self._supabase is not None else "Local SQLite"

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _sync_supabase(self, op: Callable[[object], None]) -> None:
        if self._supabase is None:
            return
        try:
            op(self._supabase)
        except (APIError, httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("Supabase sync skipped (%s); local SQLite remains source of truth.", exc)

    def _init_sqlite(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                create table if not exists vault_secrets (
                    key_name text primary key,
                    token text not null,
                    ciphertext text not null,
                    masked_preview text not null,
                    updated_at text not null
                );
                create table if not exists action_intents (
                    intent_id text primary key,
                    idempotency_key text unique not null,
                    agent_name text not null,
                    action_type text not null,
                    tier text not null,
                    status text not null,
                    title text not null,
                    summary text not null,
                    risk_reasons text not null,
                    payload_preview text not null,
                    amount_usd real,
                    merchant text,
                    requires_vault_tokens text not null,
                    preview_artifact_path text,
                    created_at text not null,
                    decided_at text
                );
                create table if not exists merchant_baselines (
                    merchant text primary key,
                    avg_amount_usd real not null,
                    last_invoice_id text,
                    updated_at text not null
                );
                create table if not exists audit_log (
                    id integer primary key autoincrement,
                    intent_id text,
                    agent_name text not null,
                    action_type text not null,
                    tier text not null,
                    approval_status text not null,
                    inputs_hash text not null,
                    result_summary text not null,
                    created_at text not null
                );
                """
            )

    def reset_demo_data(self) -> None:
        with self._conn() as conn:
            conn.execute("delete from action_intents")
            conn.execute("delete from audit_log")
            conn.execute("delete from merchant_baselines")
            conn.execute("delete from vault_secrets")

        def _clear(sb: object) -> None:
            for table in ("action_intents", "audit_log", "merchant_baselines", "vault_secrets"):
                sb.table(table).delete().eq("user_id", "demo-user").execute()  # type: ignore[attr-defined]

        self._sync_supabase(_clear)

    # --- Vault persistence ---
    def save_vault_secret(self, vault: EncryptedVault, key_name: str) -> None:
        rec = vault.export_encrypted_record(key_name)
        if rec is None:
            return
        with self._conn() as conn:
            conn.execute(
                """
                insert into vault_secrets (key_name, token, ciphertext, masked_preview, updated_at)
                values (?, ?, ?, ?, ?)
                on conflict(key_name) do update set
                    ciphertext=excluded.ciphertext,
                    masked_preview=excluded.masked_preview,
                    updated_at=excluded.updated_at
                """,
                (
                    rec["key_name"],
                    rec["token"],
                    rec["ciphertext"],
                    rec["masked_preview"],
                    rec["updated_at"],
                ),
            )
        self._sync_supabase(
            lambda sb: sb.table("vault_secrets")  # type: ignore[attr-defined]
            .upsert(
                {
                    "user_id": "demo-user",
                    "key_name": rec["key_name"],
                    "ciphertext": rec["ciphertext"],
                    "masked_preview": rec["masked_preview"],
                    "updated_at": rec["updated_at"],
                },
                on_conflict="user_id,key_name",
            )
            .execute()
        )

    def load_vault(self, vault: EncryptedVault) -> None:
        with self._conn() as conn:
            rows = conn.execute("select * from vault_secrets").fetchall()
        for row in rows:
            vault.load_encrypted_record(
                key_name=row["key_name"],
                token=row["token"],
                ciphertext=row["ciphertext"],
                masked_preview=row["masked_preview"],
                updated_at=row["updated_at"],
            )

    # --- Baselines ---
    def set_baseline(
        self, merchant: str, avg_amount_usd: float, last_invoice_id: str | None = None
    ) -> None:
        key = merchant.strip().lower()
        now = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                insert into merchant_baselines (merchant, avg_amount_usd, last_invoice_id, updated_at)
                values (?, ?, ?, ?)
                on conflict(merchant) do update set
                    avg_amount_usd=excluded.avg_amount_usd,
                    last_invoice_id=excluded.last_invoice_id,
                    updated_at=excluded.updated_at
                """,
                (key, avg_amount_usd, last_invoice_id, now),
            )
        self._sync_supabase(
            lambda sb: sb.table("merchant_baselines")  # type: ignore[attr-defined]
            .upsert(
                {
                    "user_id": "demo-user",
                    "merchant": key,
                    "avg_amount_usd": avg_amount_usd,
                    "last_invoice_id": last_invoice_id,
                    "updated_at": now,
                },
                on_conflict="user_id,merchant",
            )
            .execute()
        )

    def get_baseline(self, merchant: str) -> float | None:
        key = merchant.strip().lower()
        with self._conn() as conn:
            row = conn.execute(
                "select avg_amount_usd from merchant_baselines where merchant = ?", (key,)
            ).fetchone()
        return float(row["avg_amount_usd"]) if row else None

    # --- Action Intents ---
    def save_intent(self, intent: ActionIntent) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                insert into action_intents (
                    intent_id, idempotency_key, agent_name, action_type, tier, status,
                    title, summary, risk_reasons, payload_preview, amount_usd, merchant,
                    requires_vault_tokens, preview_artifact_path, created_at, decided_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(intent_id) do update set
                    tier=excluded.tier,
                    status=excluded.status,
                    risk_reasons=excluded.risk_reasons,
                    decided_at=excluded.decided_at
                """,
                (
                    intent.intent_id,
                    intent.idempotency_key,
                    intent.agent_name,
                    intent.action_type,
                    intent.tier,
                    intent.status,
                    intent.title,
                    intent.summary,
                    json.dumps(intent.risk_reasons),
                    json.dumps(intent.payload_preview),
                    intent.amount_usd,
                    intent.merchant,
                    json.dumps(intent.requires_vault_tokens),
                    intent.preview_artifact_path,
                    intent.created_at,
                    intent.decided_at,
                ),
            )
        self._sync_supabase(
            lambda sb: sb.table("action_intents")  # type: ignore[attr-defined]
            .upsert(
                {
                    "intent_id": intent.intent_id,
                    "user_id": "demo-user",
                    "idempotency_key": intent.idempotency_key,
                    "agent_name": intent.agent_name,
                    "action_type": intent.action_type,
                    "tier": intent.tier,
                    "status": intent.status,
                    "title": intent.title,
                    "summary": intent.summary,
                    "risk_reasons": intent.risk_reasons,
                    "payload_preview": intent.payload_preview,
                    "amount_usd": intent.amount_usd,
                    "requires_vault_tokens": intent.requires_vault_tokens,
                    "preview_artifact_path": intent.preview_artifact_path,
                    "created_at": intent.created_at,
                    "decided_at": intent.decided_at,
                },
                on_conflict="intent_id",
            )
            .execute()
        )

    def list_intents(self) -> list[ActionIntent]:
        with self._conn() as conn:
            rows = conn.execute("select * from action_intents order by created_at asc").fetchall()
        return [self._row_to_intent(r) for r in rows]

    def get_intent(self, intent_id: str) -> ActionIntent | None:
        with self._conn() as conn:
            row = conn.execute(
                "select * from action_intents where intent_id = ?", (intent_id,)
            ).fetchone()
        return self._row_to_intent(row) if row else None

    def get_executed_idempotency_keys(self) -> set[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "select idempotency_key from action_intents where status = 'executed'"
            ).fetchall()
        return {r["idempotency_key"] for r in rows}

    def get_daily_spent_usd(self) -> float:
        with self._conn() as conn:
            row = conn.execute(
                "select coalesce(sum(amount_usd), 0) as total from action_intents "
                "where status = 'executed' and action_type = 'pay_bill'"
            ).fetchone()
        return float(row["total"]) if row else 0.0

    @staticmethod
    def _row_to_intent(row: sqlite3.Row) -> ActionIntent:
        return ActionIntent(
            intent_id=row["intent_id"],
            idempotency_key=row["idempotency_key"],
            agent_name=row["agent_name"],
            action_type=row["action_type"],
            tier=row["tier"],
            status=row["status"],
            title=row["title"],
            summary=row["summary"],
            risk_reasons=json.loads(row["risk_reasons"]),
            payload_preview=json.loads(row["payload_preview"]),
            amount_usd=row["amount_usd"],
            merchant=row["merchant"],
            requires_vault_tokens=json.loads(row["requires_vault_tokens"]),
            preview_artifact_path=row["preview_artifact_path"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
        )

    # --- Audit Log ---
    def append_audit(self, entry: AuditEntry) -> AuditEntry:
        with self._conn() as conn:
            cur = conn.execute(
                """
                insert into audit_log (
                    intent_id, agent_name, action_type, tier, approval_status,
                    inputs_hash, result_summary, created_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.intent_id,
                    entry.agent_name,
                    entry.action_type,
                    entry.tier,
                    entry.approval_status,
                    entry.inputs_hash,
                    entry.result_summary,
                    entry.created_at,
                ),
            )
            entry_id = cur.lastrowid

        self._sync_supabase(
            lambda sb: sb.table("audit_log")  # type: ignore[attr-defined]
            .insert(
                {
                    "user_id": "demo-user",
                    "intent_id": entry.intent_id,
                    "agent_name": entry.agent_name,
                    "action_type": entry.action_type,
                    "tier": entry.tier,
                    "approval_status": entry.approval_status,
                    "inputs_hash": entry.inputs_hash,
                    "result_summary": entry.result_summary,
                    "created_at": entry.created_at,
                }
            )
            .execute()
        )
        return entry.model_copy(update={"id": entry_id})

    def list_audit(self) -> list[AuditEntry]:
        with self._conn() as conn:
            rows = conn.execute("select * from audit_log order by id desc").fetchall()
        return [
            AuditEntry(
                id=r["id"],
                intent_id=r["intent_id"],
                agent_name=r["agent_name"],
                action_type=r["action_type"],
                tier=r["tier"],
                approval_status=r["approval_status"],
                inputs_hash=r["inputs_hash"],
                result_summary=r["result_summary"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
