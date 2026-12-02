"""Encrypted PII Vault and deterministic LLM prompt/log sanitizer."""

import re

from cryptography.fernet import Fernet, InvalidToken

from app.schemas.actions import VaultEntryView, utc_now_iso

# Regex patterns to catch common raw PII before it ever reaches an LLM prompt or log
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def mask_value(key_name: str, raw_value: str) -> str:
    """Produce a UI-safe masked preview without exposing raw secrets."""
    val = raw_value.strip()
    if not val:
        return "••••"
    if "EMAIL" in key_name.upper() and "@" in val:
        local, domain = val.split("@", 1)
        return f"{local[:1]}***@{domain}"
    if "CARD" in key_name.upper() or "SSN" in key_name.upper() or "ACCOUNT" in key_name.upper():
        digits = re.sub(r"\D", "", val)
        tail = digits[-4:] if len(digits) >= 4 else val[-2:]
        return f"•••• {tail}"
    if "PHONE" in key_name.upper():
        return f"•••-•••-{val[-4:]}" if len(val) >= 4 else "••••"
    if len(val) <= 4:
        return "•" * len(val)
    return f"{val[:2]}{'•' * min(6, len(val) - 3)}{val[-1:]}"


class EncryptedVault:
    """Application-layer encrypted PII store with token-based LLM isolation."""

    def __init__(self, master_key: str | None = None) -> None:
        if master_key and master_key.strip():
            key_bytes = master_key.strip().encode("utf-8")
        else:
            # Ephemeral local dev key when VAULT_MASTER_KEY is not set
            key_bytes = Fernet.generate_key()
        self._fernet = Fernet(key_bytes)
        self._records: dict[str, dict[str, str]] = {}

    def put_secret(self, key_name: str, raw_value: str) -> VaultEntryView:
        normalized = key_name.strip().upper()
        token = f"{{{{{normalized}}}}}"
        ciphertext = self._fernet.encrypt(raw_value.encode("utf-8")).decode("utf-8")
        masked = mask_value(normalized, raw_value)
        updated_at = utc_now_iso()
        self._records[normalized] = {
            "key_name": normalized,
            "token": token,
            "ciphertext": ciphertext,
            "masked_preview": masked,
            "updated_at": updated_at,
        }
        return VaultEntryView(
            key_name=normalized,
            token=token,
            masked_preview=masked,
            updated_at=updated_at,
        )

    def load_encrypted_record(
        self, key_name: str, token: str, ciphertext: str, masked_preview: str, updated_at: str
    ) -> None:
        self._records[key_name.upper()] = {
            "key_name": key_name.upper(),
            "token": token,
            "ciphertext": ciphertext,
            "masked_preview": masked_preview,
            "updated_at": updated_at,
        }

    def list_masked(self) -> list[VaultEntryView]:
        return [
            VaultEntryView(
                key_name=rec["key_name"],
                token=rec["token"],
                masked_preview=rec["masked_preview"],
                updated_at=rec["updated_at"],
            )
            for rec in self._records.values()
        ]

    def get_ciphertext(self, key_name: str) -> str | None:
        rec = self._records.get(key_name.upper())
        return rec["ciphertext"] if rec else None

    def export_encrypted_record(self, key_name: str) -> dict[str, str] | None:
        rec = self._records.get(key_name.upper())
        return dict(rec) if rec else None

    def clear_memory(self) -> None:
        self._records.clear()

    def can_decrypt_all(self) -> bool:
        try:
            for rec in self._records.values():
                self._fernet.decrypt(rec["ciphertext"].encode("utf-8"))
            return True
        except InvalidToken:
            return False

    def redact_for_llm(self, text: str) -> str:
        """Replace any known secret values or raw PII patterns with safe {{TOKENS}}."""
        sanitized = text
        for rec in self._records.values():
            try:
                raw = self._fernet.decrypt(rec["ciphertext"].encode("utf-8")).decode("utf-8")
            except InvalidToken:
                continue
            if raw and raw in sanitized:
                sanitized = sanitized.replace(raw, rec["token"])
        sanitized = _SSN_RE.sub("{{REDACTED_SSN}}", sanitized)
        sanitized = _CARD_RE.sub("{{REDACTED_CARD}}", sanitized)
        sanitized = _EMAIL_RE.sub("{{REDACTED_EMAIL}}", sanitized)
        return sanitized

    def hydrate_tokens(self, payload: dict, *, approved: bool) -> dict:
        """
        Resolve {{TOKEN}} placeholders ONLY when explicit approval has been verified.
        Never exposes raw secrets to LLM prompts or unapproved previews.
        """
        if not approved:
            raise PermissionError("Cannot decrypt PII vault values without verified approval.")

        token_map: dict[str, str] = {}
        for rec in self._records.values():
            token_map[rec["token"]] = self._fernet.decrypt(
                rec["ciphertext"].encode("utf-8")
            ).decode("utf-8")

        def _resolve(val):
            if isinstance(val, str):
                out = val
                for tok, secret in token_map.items():
                    out = out.replace(tok, secret)
                return out
            if isinstance(val, dict):
                return {k: _resolve(v) for k, v in val.items()}
            if isinstance(val, list):
                return [_resolve(item) for item in val]
            return val

        return _resolve(payload)
