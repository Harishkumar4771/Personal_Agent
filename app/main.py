"""FastAPI entrypoint serving the Steward API and Command Center UI."""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agents.chief_of_staff import ChiefOfStaff
from app.config import get_settings
from app.core.storage import StewardStore
from app.core.vault import EncryptedVault
from app.schemas.actions import DecisionRequest, VaultSecretCreate

settings = get_settings()
store = StewardStore(settings)
vault = EncryptedVault(settings.vault_master_key)
chief = ChiefOfStaff(settings=settings, store=store, vault=vault)

app = FastAPI(title=settings.app_name, version="0.1.0")

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.on_event("startup")
def on_startup() -> None:
    chief.ensure_seeded()
    if not store.list_intents():
        chief.run_morning_triage()


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def get_status() -> dict:
    return {
        "app_name": settings.app_name,
        "demo_mode": settings.demo_mode,
        "storage_backend": store.backend_label,
        "llm_provider": settings.active_llm_label,
        "llm_enabled": settings.hf_enabled or settings.gemini_enabled,
        "gemini_enabled": settings.gemini_enabled,
        "hf_enabled": settings.hf_enabled,
        "max_single_payment_usd": settings.max_single_payment_usd,
        "daily_spend_limit_usd": settings.daily_spend_limit_usd,
        "anomaly_multiplier": settings.anomaly_multiplier,
    }


@app.get("/api/dashboard")
def get_dashboard() -> dict:
    if chief.latest_brief is None:
        brief, intents, traces = chief.run_morning_triage()
    else:
        brief = chief.latest_brief
        intents = store.list_intents()
        traces = chief.latest_traces
        brief = brief.model_copy(
            update={
                "pending_approvals": sum(1 for i in intents if i.status == "pending"),
                "threats_or_anomalies_blocked": sum(
                    1 for i in intents if i.status == "blocked" or bool(i.risk_reasons)
                ),
            }
        )
    return {
        "brief": brief.model_dump(),
        "intents": [i.model_dump() for i in intents],
        "traces": [t.model_dump() for t in traces],
        "vault": [v.model_dump() for v in vault.list_masked()],
        "audit": [a.model_dump() for a in store.list_audit()],
    }


@app.post("/api/triage/run")
def run_triage() -> dict:
    brief, intents, traces = chief.run_morning_triage()
    return {
        "brief": brief.model_dump(),
        "intents": [i.model_dump() for i in intents],
        "traces": [t.model_dump() for t in traces],
        "vault": [v.model_dump() for v in vault.list_masked()],
        "audit": [a.model_dump() for a in store.list_audit()],
    }


@app.post("/api/demo/reset")
def reset_demo() -> dict:
    chief.seed_demo_environment()
    return run_triage()


@app.post("/api/approvals/{intent_id}/decide")
def decide_intent(intent_id: str, body: DecisionRequest) -> dict:
    try:
        updated = chief.decide_intent(intent_id, body.decision, body.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {
        "intent": updated.model_dump(),
        "audit": [a.model_dump() for a in store.list_audit()],
    }


@app.post("/api/vault")
def upsert_vault_secret(body: VaultSecretCreate) -> dict:
    if not body.key_name.strip() or not body.raw_value.strip():
        raise HTTPException(status_code=400, detail="key_name and raw_value are required.")
    entry = vault.put_secret(body.key_name, body.raw_value)
    store.save_vault_secret(vault, body.key_name)
    return {"entry": entry.model_dump(), "vault": [v.model_dump() for v in vault.list_masked()]}
