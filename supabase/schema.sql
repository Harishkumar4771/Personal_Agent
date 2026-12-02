-- ==============================================================================
-- Steward — Supabase Postgres Schema
-- Paste into Supabase Dashboard -> SQL Editor -> New Query -> Run
-- ==============================================================================

-- 1. Encrypted PII Vault (ciphertext only — encrypted in Python before insert)
create table if not exists vault_secrets (
  id uuid primary key default gen_random_uuid(),
  user_id text not null default 'demo-user',
  key_name text not null,
  ciphertext text not null,
  masked_preview text not null,
  updated_at timestamptz default now(),
  unique(user_id, key_name)
);

-- 2. Approval Queue & Action Intents
create table if not exists action_intents (
  intent_id text primary key,
  user_id text not null default 'demo-user',
  idempotency_key text unique not null,
  agent_name text not null,
  action_type text not null,
  tier text not null,
  status text not null default 'pending',
  title text not null,
  summary text not null default '',
  risk_reasons jsonb default '[]'::jsonb,
  payload_preview jsonb not null default '{}'::jsonb,
  amount_usd numeric(10, 2),
  requires_vault_tokens jsonb default '[]'::jsonb,
  preview_artifact_path text,
  created_at timestamptz default now(),
  decided_at timestamptz
);

-- 3. Historical Merchant Baselines (for bill anomaly detection)
create table if not exists merchant_baselines (
  id uuid primary key default gen_random_uuid(),
  user_id text not null default 'demo-user',
  merchant text not null,
  avg_amount_usd numeric(10, 2) not null,
  last_invoice_id text,
  updated_at timestamptz default now(),
  unique(user_id, merchant)
);

-- 4. Immutable Audit Log
create table if not exists audit_log (
  id bigserial primary key,
  user_id text not null default 'demo-user',
  intent_id text,
  agent_name text not null,
  action_type text not null,
  tier text not null,
  approval_status text not null,
  inputs_hash text not null,
  result_summary text not null,
  created_at timestamptz default now()
);

-- 5. Grant privileges to Supabase API roles
grant usage on schema public to anon, authenticated, service_role;
grant all privileges on all tables in schema public to service_role;
grant all privileges on all sequences in schema public to service_role;
