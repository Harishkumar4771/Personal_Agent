"""Unified, PII-isolated LLM client supporting Hugging Face Router and Gemini."""

import json
import logging
import re

import httpx

from app.config import Settings
from app.core.vault import EncryptedVault

logger = logging.getLogger(__name__)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMClient:
    """Enforces Vault PII redaction on every prompt before calling external LLM APIs."""

    def __init__(
        self,
        settings: Settings,
        vault: EncryptedVault,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.vault = vault
        self._http = http_client

    def _provider_order(self) -> list[str]:
        pref = self.settings.llm_provider.strip().lower()
        available: list[str] = []
        if self.settings.hf_enabled:
            available.append("huggingface")
        if self.settings.gemini_enabled:
            available.append("gemini")

        if pref in available:
            return [pref] + [p for p in available if p != pref]
        return available

    def generate_text(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 300) -> str | None:
        """Redact PII via Vault, then query the configured LLM provider with automatic fallback."""
        safe_system = self.vault.redact_for_llm(system_prompt)
        safe_user = self.vault.redact_for_llm(user_prompt)

        for provider in self._provider_order():
            if provider == "huggingface":
                text = self._call_huggingface(safe_system, safe_user, max_tokens=max_tokens)
                if text:
                    return text
            elif provider == "gemini":
                text = self._call_gemini(safe_system, safe_user)
                if text:
                    return text
        return None

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict | None:
        """Request strict JSON output and parse safely, returning None on invalid/failed calls."""
        raw = self.generate_text(
            system_prompt + " Respond ONLY with valid JSON (no markdown commentary).",
            user_prompt,
            max_tokens=350,
        )
        if not raw:
            return None
        cleaned = _FENCE_RE.sub("", raw.strip()).strip()
        try:
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError as exc:
            logger.warning("LLM returned non-JSON output (%s); falling back.", exc)
            return None

    def _call_huggingface(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> str | None:
        url = f"{self.settings.hf_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.hf_token.strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.settings.hf_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        try:
            if self._http is not None:
                resp = self._http.post(url, headers=headers, json=payload, timeout=20.0)
            else:
                with httpx.Client(timeout=20.0) as client:
                    resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return content.strip() if isinstance(content, str) and content.strip() else None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("Hugging Face API unavailable (%s); trying fallback.", exc)
            return None

    def _call_gemini(self, system_prompt: str, user_prompt: str) -> str | None:
        try:
            from google import genai

            client = genai.Client(api_key=self.settings.gemini_api_key.strip())
            resp = client.models.generate_content(
                model=self.settings.gemini_model,
                contents=f"{system_prompt}\n\n{user_prompt}",
            )
            text = (resp.text or "").strip()
            return text or None
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("Gemini API unavailable (%s); trying fallback.", exc)
            return None
