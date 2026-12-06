-- ============================================================================
-- App_Video Studio -> Supabase Cloud Schema
-- Paste and run this script once in Supabase Dashboard -> SQL Editor.
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.studio_gemini_keys (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  label TEXT NOT NULL DEFAULT '',
  api_key TEXT NOT NULL,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  error_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  last_used_at TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_gemini_keys_ws_key UNIQUE (workspace, api_key)
);

CREATE TABLE IF NOT EXISTS public.studio_proxies (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  label TEXT NOT NULL DEFAULT '',
  proxy_url TEXT NOT NULL,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  error_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  last_used_at TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_proxies_ws_url UNIQUE (workspace, proxy_url)
);

CREATE TABLE IF NOT EXISTS public.studio_settings (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_settings_ws_key UNIQUE (workspace, key)
);

CREATE TABLE IF NOT EXISTS public.studio_reup_settings (
  workspace TEXT PRIMARY KEY,
  settings JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.studio_reup_jobs (
  job_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  source_url TEXT NOT NULL DEFAULT '',
  platform TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',
  step TEXT NOT NULL DEFAULT 'queued',
  progress INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT '',
  output_filename TEXT NOT NULL DEFAULT '',
  video_path TEXT NOT NULL DEFAULT '',
  caption TEXT NOT NULL DEFAULT '',
  duration_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
  segments JSONB NOT NULL DEFAULT '[]'::jsonb,
  settings_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
  error TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_studio_reup_jobs_ws_updated
  ON public.studio_reup_jobs (workspace, updated_at DESC);

CREATE TABLE IF NOT EXISTS public.studio_creator_profiles (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  platform TEXT NOT NULL,
  creator_id TEXT NOT NULL,
  creator_name TEXT NOT NULL DEFAULT '',
  profile_url TEXT NOT NULL DEFAULT '',
  avatar_url TEXT NOT NULL DEFAULT '',
  follower_count BIGINT NOT NULL DEFAULT 0,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_creator_profiles UNIQUE (workspace, platform, creator_id)
);

CREATE TABLE IF NOT EXISTS public.studio_creator_videos (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  video_key TEXT NOT NULL,
  platform TEXT NOT NULL,
  creator_id TEXT NOT NULL DEFAULT '',
  video_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  video_url TEXT NOT NULL DEFAULT '',
  duration_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
  likes BIGINT NOT NULL DEFAULT 0,
  views BIGINT NOT NULL DEFAULT 0,
  comments_count BIGINT NOT NULL DEFAULT 0,
  shares BIGINT NOT NULL DEFAULT 0,
  publish_ts BIGINT NOT NULL DEFAULT 0,
  rights_status TEXT NOT NULL DEFAULT '',
  filter_status TEXT NOT NULL DEFAULT '',
  reup_status TEXT NOT NULL DEFAULT '',
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_creator_videos UNIQUE (workspace, video_key)
);

CREATE INDEX IF NOT EXISTS idx_studio_creator_videos_ws_plat
  ON public.studio_creator_videos (workspace, platform, updated_at DESC);

CREATE TABLE IF NOT EXISTS public.studio_creator_reup_jobs (
  job_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  video_key TEXT NOT NULL DEFAULT '',
  source_url TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL DEFAULT '',
  output_filename TEXT NOT NULL DEFAULT '',
  output_path TEXT NOT NULL DEFAULT '',
  caption TEXT NOT NULL DEFAULT '',
  error_message TEXT NOT NULL DEFAULT '',
  config JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS public.studio_market_items (
  id BIGSERIAL PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  item_key TEXT NOT NULL,
  platform TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  views BIGINT NOT NULL DEFAULT 0,
  likes BIGINT NOT NULL DEFAULT 0,
  comments_count BIGINT NOT NULL DEFAULT 0,
  shares BIGINT NOT NULL DEFAULT 0,
  published_at TEXT NOT NULL DEFAULT '',
  score DOUBLE PRECISION NOT NULL DEFAULT 0,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_studio_market_items UNIQUE (workspace, item_key)
);

CREATE TABLE IF NOT EXISTS public.studio_market_reports (
  report_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT 'default',
  run_key TEXT NOT NULL DEFAULT '',
  platform TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS public.studio_platform_cookies (
  workspace TEXT NOT NULL DEFAULT 'default',
  platform TEXT NOT NULL,
  netscape_text TEXT NOT NULL DEFAULT '',
  cookie_count INTEGER NOT NULL DEFAULT 0,
  domains_json JSONB NOT NULL DEFAULT '[]'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace, platform)
);

CREATE TABLE IF NOT EXISTS public.studio_account_vault (
  workspace TEXT NOT NULL DEFAULT 'default',
  key_name TEXT NOT NULL,
  value_text TEXT NOT NULL DEFAULT '',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace, key_name)
);
