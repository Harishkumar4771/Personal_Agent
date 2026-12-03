"""Application configuration loaded strictly from environment variables."""

from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Steward — Personal Chief of Staff"
    demo_mode: bool = True

    # Supabase (optional locally; enables cloud persistence when configured)
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    database_url: str = ""

    # LLM settings (supports 'auto', 'huggingface', or 'gemini')
    llm_provider: str = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    hf_token: str = ""
    hf_model: str = "Qwen/Qwen2.5-72B-Instruct"
    hf_base_url: str = "https://router.huggingface.co/v1"

    # Vault encryption key (Fernet key; ephemeral dev key generated if blank)
    vault_master_key: str = ""

    # Deterministic Policy Engine caps
    max_single_payment_usd: float = 250.00
    daily_spend_limit_usd: float = 500.00
    anomaly_multiplier: float = 1.5

    # Local fallback SQLite DB & artifacts directory
    local_db_path: Path = Path("steward_local.db")
    artifacts_dir: Path = Path("app/static/artifacts")

    @property
    def supabase_enabled(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_service_role_key.strip())

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.gemini_api_key.strip())

    @property
    def hf_enabled(self) -> bool:
        return bool(self.hf_token.strip())

    @property
    def active_llm_label(self) -> str:
        pref = self.llm_provider.strip().lower()
        if pref == "huggingface" and self.hf_enabled:
            return f"HuggingFace ({self.hf_model})"
        if pref == "gemini" and self.gemini_enabled:
            return f"Gemini ({self.gemini_model})"
        if self.hf_enabled:
            return f"HuggingFace ({self.hf_model})"
        if self.gemini_enabled:
            return f"Gemini ({self.gemini_model})"
        return "Deterministic Fallback"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    if not settings.vault_master_key.strip():
        dev_key_file = Path(".vault_dev.key")
        if dev_key_file.exists():
            settings.vault_master_key = dev_key_file.read_text(encoding="utf-8").strip()
        else:
            key = Fernet.generate_key().decode("utf-8")
            dev_key_file.write_text(key, encoding="utf-8")
            settings.vault_master_key = key
    return settings
