-- Add revocable, per-member Bearer credentials to the existing App_Video API.
-- The legacy APP_VIDEO_API_TOKEN remains valid for backward compatibility and administration.
-- Store only SHA-256 token hashes; the generated token is returned once at issuance.
CREATE TABLE IF NOT EXISTS app_member_credentials (
  id TEXT PRIMARY KEY,
  member_id TEXT NOT NULL,
  label TEXT,
  scopes_json TEXT NOT NULL DEFAULT '["market_read","remote_control"]',
  token_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  created_by TEXT,
  revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_app_member_credentials_member
  ON app_member_credentials(member_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_app_member_credentials_active_hash
  ON app_member_credentials(token_hash, revoked_at);
