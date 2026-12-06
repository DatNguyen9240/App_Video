"""
TEST MODULE 33: SUPABASE CLOUD STORAGE & SYNC BRIDGE
===================================================
Kiểm tra:
  - save_supabase_config / get_supabase_config / APP_VIDEO_DISABLE_SUPABASE=1
  - db_store routing sang SupabaseRestClient khi db_path=None (Gemini keys, Proxies, Studio Settings)
  - reup_settings routing sang SupabaseRestClient khi settings_path=None & REUP_SETTINGS_PATH trống
  - reup_studio.job_store mirroring (create_job, update_job, delete_job) khi work_root=None
  - push_local_to_supabase() & pull_supabase_to_local() round-trip với local SQLite/JSON tạm
  - Flask endpoints /api/supabase/status, /api/supabase/schema, /api/supabase/config, /api/supabase/sync & HTML UI
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import db_store
import reup_settings
import supabase_store
from reup_studio import job_store


class FakeSupabaseClient:
    """In-memory PostgREST simulator for SupabaseRestClient."""

    def __init__(self, tables=None):
        self.tables = tables if tables is not None else {}
        self.objects = {}
        self.next_id = 1

    def upload_object(self, bucket: str, object_path: str, data: bytes, *, content_type: str = "application/octet-stream"):
        self.objects[(bucket, object_path.lstrip("/"))] = bytes(data)

    def download_object(self, bucket: str, object_path: str):
        return self.objects.get((bucket, object_path.lstrip("/")))

    def _rows(self, table: str):
        return self.tables.setdefault(table, [])

    @staticmethod
    def _matches(row: dict, filters: dict) -> bool:
        for k, expr in (filters or {}).items():
            if k in ("select", "order", "limit", "offset", "on_conflict"):
                continue
            s_expr = str(expr)
            if s_expr.startswith("eq."):
                target = s_expr[3:]
                val = row.get(k)
                if isinstance(val, bool):
                    if target.lower() == "true" and val is not True:
                        return False
                    if target.lower() == "false" and val is not False:
                        return False
                elif str(val) != target:
                    return False
        return True

    def select(self, table: str, params=None):
        params = params or {}
        matched = [dict(r) for r in self._rows(table) if self._matches(r, params)]
        order = params.get("order")
        if order:
            # support simple comma-separated "col.asc" / "col.desc"
            parts = [p.strip() for p in str(order).split(",") if p.strip()]
            for part in reversed(parts):
                col, _, direction = part.partition(".")
                matched.sort(key=lambda r: (r.get(col) is None, r.get(col) or 0), reverse=(direction == "desc"))
        return matched

    def upsert(self, table: str, rows, *, on_conflict=None, returning="representation"):
        row_list = rows if isinstance(rows, list) else [rows]
        conflict_cols = [c.strip() for c in str(on_conflict or "").split(",") if c.strip()]
        store = self._rows(table)
        out = []
        for item in row_list:
            rec = dict(item)
            existing = None
            if conflict_cols:
                for cur in store:
                    if all(cur.get(c) == rec.get(c) for c in conflict_cols):
                        existing = cur
                        break
            if existing is not None:
                existing.update(rec)
                out.append(dict(existing))
            else:
                if "id" not in rec:
                    rec["id"] = self.next_id
                    self.next_id += 1
                store.append(rec)
                out.append(dict(rec))
        return [] if returning == "minimal" else out

    def patch(self, table: str, filters: dict, payload: dict):
        updated = []
        for cur in self._rows(table):
            if self._matches(cur, filters):
                cur.update(payload)
                updated.append(dict(cur))
        return updated

    def delete(self, table: str, filters: dict):
        store = self._rows(table)
        kept = []
        removed = []
        for cur in store:
            if self._matches(cur, filters):
                removed.append(dict(cur))
            else:
                kept.append(cur)
        self.tables[table] = kept
        return removed

    def count(self, table: str, filters=None) -> int:
        return len(self.select(table, filters))


class _EnvIsolationMixin:
    _ENV_KEYS = (
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_KEY",
        "SUPABASE_ANON_KEY",
        "SUPABASE_WORKSPACE",
        "RAILWAY_BOOTSTRAP_URL",
        "AUTOPUB_API_URL",
        "STUDIO_BOOTSTRAP_PASSWORD",
        "APP_VIDEO_DISABLE_SUPABASE",
        "REUP_SETTINGS_PATH",
        "REUP_STUDIO_WORK_DIR",
    )

    def _save_env(self):
        self._orig_env = {k: os.environ.get(k) for k in self._ENV_KEYS}
        for k in self._ENV_KEYS:
            os.environ.pop(k, None)
        supabase_store.clear_runtime_supabase_config()

    def _restore_env(self):
        supabase_store.clear_runtime_supabase_config()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class TestSupabaseConfig(_EnvIsolationMixin, unittest.TestCase):
    def setUp(self):
        self._save_env()
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.tmp_env = self.tmp_dir / ".env"

    def tearDown(self):
        self._restore_env()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_save_preserves_unrelated_lines_and_respects_disable_flag(self):
        self.tmp_env.write_text("# Keep comment\nGEMINI_API_KEY=keep-me-123\n", encoding="utf-8")
        with patch.object(supabase_store, "ENV_PATH", self.tmp_env), patch.object(
            supabase_store, "_read_env_file", side_effect=lambda p=None: supabase_store._read_env_file.__wrapped__(self.tmp_env) if hasattr(supabase_store._read_env_file, "__wrapped__") else {
                k.strip(): v.strip().strip('"').strip("'")
                for line in self.tmp_env.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#") and "=" in line
                for k, _, v in [line.partition("=")]
            }
        ):
            res = supabase_store.save_supabase_config(
                "https://demo-proj.supabase.co/",
                service_key="sb_secret_abcdef1234567890",
                workspace="team_a",
            )
            self.assertTrue(res["configured"])
            self.assertEqual(res["url"], "https://demo-proj.supabase.co")
            self.assertEqual(res["workspace"], "team_a")
            self.assertIn("...", res["masked_key"])

            written = self.tmp_env.read_text(encoding="utf-8")
            self.assertIn("# Keep comment", written)
            self.assertIn("GEMINI_API_KEY=keep-me-123", written)
            self.assertIn("SUPABASE_URL=https://demo-proj.supabase.co", written)
            self.assertIn("SUPABASE_SERVICE_ROLE_KEY=sb_secret_abcdef1234567890", written)
            self.assertIn("SUPABASE_WORKSPACE=team_a", written)

            cfg = supabase_store.get_supabase_config()
            self.assertEqual(cfg["url"], "https://demo-proj.supabase.co")
            self.assertEqual(cfg["key"], "sb_secret_abcdef1234567890")
            self.assertEqual(cfg["workspace"], "team_a")

            os.environ["APP_VIDEO_DISABLE_SUPABASE"] = "1"
            disabled = supabase_store.get_supabase_config()
            self.assertEqual(disabled, {"url": "", "key": "", "workspace": "default"})

    def test_url_normalization_and_secret_key_headers(self):
        c_secret = supabase_store.SupabaseRestClient(
            "https://demo-proj.supabase.co/rest/v1/",
            "sb_secret_abc123",
        )
        self.assertEqual(c_secret.url, "https://demo-proj.supabase.co")
        hdrs_secret = c_secret._headers()
        self.assertEqual(hdrs_secret["apikey"], "sb_secret_abc123")
        self.assertNotIn("Authorization", hdrs_secret)

        c_jwt = supabase_store.SupabaseRestClient(
            "https://demo-proj.supabase.co",
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test",
        )
        hdrs_jwt = c_jwt._headers()
        self.assertEqual(hdrs_jwt["apikey"], "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test")
        self.assertEqual(hdrs_jwt["Authorization"], "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test")

    def test_unlock_from_railway_keeps_key_in_ram_and_strips_local_supabase_keys(self):
        self.tmp_env.write_text(
            "GEMINI_API_KEY=keep-me\n"
            "SUPABASE_URL=https://old.supabase.co\n"
            "SUPABASE_SERVICE_ROLE_KEY=old_secret\n",
            encoding="utf-8",
        )

        class FakeResp:
            status_code = 200
            text = '{"success":true}'

            @staticmethod
            def json():
                return {
                    "success": True,
                    "url": "https://ram-proj.supabase.co",
                    "service_key": "sb_secret_from_railway_999",
                    "workspace": "ws_ram",
                }

        class FakeSession:
            def __init__(self):
                self.calls = []

            def post(self, url, json=None, headers=None, timeout=None):
                self.calls.append((url, json, headers))
                return FakeResp()

        fake_sess = FakeSession()

        def read_tmp_env(_p=None):
            out = {}
            if self.tmp_env.exists():
                for line in self.tmp_env.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and "=" in s:
                        k, _, v = s.partition("=")
                        out[k.strip()] = v.strip()
            return out

        with patch.object(supabase_store, "ENV_PATH", self.tmp_env), patch.object(
            supabase_store, "_read_env_file", side_effect=read_tmp_env
        ), patch.object(supabase_store, "_get_session", return_value=fake_sess):
            res = supabase_store.unlock_from_railway(
                "https://my-app.up.railway.app/api",
                "pass-123",
                remember_in_env=True,
                strip_local_supabase_keys=True,
            )
            self.assertTrue(res["configured"])
            self.assertEqual(res["source"], "railway_ram")
            self.assertEqual(fake_sess.calls[0][0], "https://my-app.up.railway.app/api/settings/supabase-bootstrap")

            written = self.tmp_env.read_text(encoding="utf-8")
            self.assertIn("RAILWAY_BOOTSTRAP_URL=https://my-app.up.railway.app", written)
            self.assertIn("STUDIO_BOOTSTRAP_PASSWORD=pass-123", written)
            self.assertNotIn("SUPABASE_URL=", written)
            self.assertNotIn("SUPABASE_SERVICE_ROLE_KEY=", written)
            self.assertIn("GEMINI_API_KEY=keep-me", written)

            # Auto-unlock on fresh RAM from remembered Railway URL + password
            supabase_store.clear_runtime_supabase_config()
            cfg = supabase_store.get_supabase_config()
            self.assertEqual(cfg["url"], "https://ram-proj.supabase.co")
            self.assertEqual(cfg["key"], "sb_secret_from_railway_999")
            self.assertEqual(cfg["workspace"], "ws_ram")


class TestSupabaseRouting(_EnvIsolationMixin, unittest.TestCase):
    def setUp(self):
        self._save_env()
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.fake = FakeSupabaseClient()
        self.tmp_db = str(self.tmp_dir / "studio_config.db")
        self.tmp_reup_settings = self.tmp_dir / "reup_settings.json"
        self.tmp_work_dir = self.tmp_dir / "reup_work"

        os.environ["SUPABASE_URL"] = "https://mock.supabase.co"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "sb_secret_mock_key_123456"
        os.environ["SUPABASE_WORKSPACE"] = "default"

    def tearDown(self):
        self._restore_env()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_db_store_routes_to_supabase_when_db_path_none(self):
        with patch.object(db_store, "DB_PATH", self.tmp_db), patch.object(
            db_store, "_read_env_vars", return_value={}
        ), patch.object(supabase_store, "get_client", return_value=self.fake):
            added = db_store.add_gemini_key("AIzaSyCloudKey000011112222", label="CloudKey")
            self.assertEqual(added["label"], "CloudKey")
            self.assertEqual(len(self.fake.tables.get("studio_gemini_keys", [])), 1)

            keys = db_store.list_gemini_keys()
            self.assertEqual(len(keys), 1)
            self.assertEqual(keys[0]["label"], "CloudKey")

            active = db_store.get_active_gemini_keys()
            self.assertEqual(active, ["AIzaSyCloudKey000011112222"])

            px = db_store.add_proxy("http://127.0.0.1:8888", label="LocalProxy")
            self.assertEqual(px["label"], "LocalProxy")
            self.assertEqual(len(self.fake.tables.get("studio_proxies", [])), 1)

            db_store.save_studio_settings({"PLATFORM": "youtube", "BGM_VOLUME": "55"})
            st = db_store.get_studio_settings()
            self.assertEqual(st["PLATFORM"], "youtube")
            self.assertEqual(st["BGM_VOLUME"], "55")
            self.assertTrue(len(self.fake.tables.get("studio_settings", [])) >= 2)
            self.assertFalse(Path(self.tmp_db).exists())

    def test_reup_settings_routes_to_supabase_when_default_path(self):
        with patch.object(reup_settings, "DEFAULT_REUP_SETTINGS_PATH", self.tmp_reup_settings), patch.object(
            supabase_store, "get_client", return_value=self.fake
        ):
            saved = reup_settings.save_reup_settings({"translation_mode": "viral", "bgm_volume": 0.42})
            self.assertEqual(saved["translation_mode"], "viral")
            self.assertEqual(len(self.fake.tables.get("studio_reup_settings", [])), 1)

            # Xóa cache local để chắc chắn load_reup_settings() đang đọc từ Supabase
            if self.tmp_reup_settings.exists():
                self.tmp_reup_settings.unlink()

            loaded = reup_settings.load_reup_settings()
            self.assertEqual(loaded["translation_mode"], "viral")
            self.assertEqual(loaded["bgm_volume"], 0.42)

    def test_job_store_mirrors_create_update_delete_to_supabase(self):
        with patch.object(job_store, "DEFAULT_REUP_WORK_DIR", self.tmp_work_dir), patch.object(
            supabase_store, "get_client", return_value=self.fake
        ):
            job = job_store.create_job("https://www.douyin.com/video/7706406638114082075")
            jid = job["job_id"]
            sb_jobs = self.fake.tables.get("studio_reup_jobs", [])
            self.assertEqual(len(sb_jobs), 1)
            self.assertEqual(sb_jobs[0]["job_id"], jid)
            self.assertEqual(sb_jobs[0]["platform"], "Douyin")

            job_store.update_job(jid, {"status": "done", "progress": 100, "title": "Test Video"})
            self.assertEqual(self.fake.tables["studio_reup_jobs"][0]["status"], "done")
            self.assertEqual(self.fake.tables["studio_reup_jobs"][0]["progress"], 100)
            self.assertEqual(self.fake.tables["studio_reup_jobs"][0]["title"], "Test Video")

            self.assertTrue(job_store.delete_job(jid))
            self.assertEqual(len(self.fake.tables.get("studio_reup_jobs", [])), 0)

    def test_push_local_to_supabase_and_pull_round_trip(self):
        # Tạo local sqlite/json tạm dưới tmp_dir
        cfg_dir = self.tmp_dir / "config"
        data_dir = self.tmp_dir / "data"
        work_dir = self.tmp_dir / "output" / "reup_work"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        local_db = str(cfg_dir / "studio_config.db")
        local_reup_json = data_dir / "reup_settings.json"

        # Seed local sqlite khi Supabase tạm tắt
        os.environ["APP_VIDEO_DISABLE_SUPABASE"] = "1"
        db_store.add_gemini_key("AIzaSyLocalPushKey9999", label="LocalPush", db_path=local_db)
        db_store.add_proxy("http://10.0.0.2:3128", label="ProxyPush", db_path=local_db)
        db_store.save_studio_settings({"PLATFORM": "tiktok", "BGM_VOLUME": "18"}, db_path=local_db)
        reup_settings.save_reup_settings({"translation_mode": "funny"}, settings_path=local_reup_json)
        os.environ.pop("APP_VIDEO_DISABLE_SUPABASE", None)

        with patch.object(supabase_store, "BASE_DIR", self.tmp_dir), patch.object(
            supabase_store, "get_client", return_value=self.fake
        ):
            push_res = supabase_store.push_local_to_supabase()
            self.assertTrue(push_res["success"])
            self.assertEqual(push_res["pushed"]["gemini_keys"], 1)
            self.assertEqual(push_res["pushed"]["proxies"], 1)
            self.assertGreaterEqual(push_res["pushed"]["studio_settings"], 2)
            self.assertEqual(push_res["pushed"]["reup_settings"], 1)

        # Pull về một máy/thư mục local sạch hoàn toàn
        pull_db = str(self.tmp_dir / "fresh_pc" / "studio_config.db")
        pull_reup_json = self.tmp_dir / "fresh_pc" / "reup_settings.json"
        with patch.object(db_store, "DB_PATH", pull_db), patch.object(
            reup_settings, "DEFAULT_REUP_SETTINGS_PATH", pull_reup_json
        ), patch.object(supabase_store, "get_client", return_value=self.fake):
            pull_res = supabase_store.pull_supabase_to_local()
            self.assertTrue(pull_res["success"])
            self.assertEqual(pull_res["pulled"]["gemini_keys"], 1)
            self.assertEqual(pull_res["pulled"]["proxies"], 1)
            self.assertGreaterEqual(pull_res["pulled"]["studio_settings"], 2)
            self.assertEqual(pull_res["pulled"]["reup_settings"], 1)

        os.environ["APP_VIDEO_DISABLE_SUPABASE"] = "1"
        with patch.object(db_store, "_read_env_vars", return_value={}):
            self.assertEqual(db_store.get_active_gemini_keys(db_path=pull_db), ["AIzaSyLocalPushKey9999"])
            self.assertEqual(db_store.get_active_proxies(db_path=pull_db), ["http://10.0.0.2:3128"])
            self.assertEqual(db_store.get_studio_settings(db_path=pull_db)["PLATFORM"], "tiktok")
        self.assertEqual(reup_settings.load_reup_settings(settings_path=pull_reup_json)["translation_mode"], "funny")

    def test_in_memory_creator_and_market_snapshot_sync(self):
        from creator_reup.storage import CreatorReupStore
        from market_intelligence.storage import MarketIntelligenceStore

        supabase_store._SNAPSHOT_HASHES.clear()

        with patch.object(supabase_store, "get_client", return_value=self.fake):
            # 1. Seed snapshot & test normalization of WAL header bytes
            wal_hdr = bytearray(b"SQLite format 3\x00" + b"\x10\x00\x02\x02" + b"\x00" * 80)
            norm = supabase_store._normalize_sqlite_bytes_for_memory(bytes(wal_hdr))
            self.assertEqual(norm[18], 1)
            self.assertEqual(norm[19], 1)

            real_abspath = os.path.abspath
            fake_creator_file = str(self.tmp_dir / "src" / "creator_reup" / "storage.py")
            fake_market_file = str(self.tmp_dir / "src" / "market_intelligence" / "storage.py")

            # 2. Boot CreatorReupStore in :memory:
            with patch("creator_reup.storage.os.path.abspath", side_effect=lambda p: fake_creator_file if str(p).endswith("storage.py") else real_abspath(p)):
                cs = CreatorReupStore()
                self.assertTrue(cs._in_memory)
                self.assertEqual(cs.db_path, ":memory:")
                cs.set_state("hello", "world_ram")
                self.assertFalse((self.tmp_dir / "data" / "creator_reup" / "creator_reup.db").exists())
                self.assertTrue(supabase_store.flush_snapshot("creator_reup", force=True))
                cs.close()

            # Re-open a fresh CreatorReupStore: hydrates "hello" from Supabase Storage snapshot!
            with patch("creator_reup.storage.os.path.abspath", side_effect=lambda p: fake_creator_file if str(p).endswith("storage.py") else real_abspath(p)):
                cs2 = CreatorReupStore()
                self.assertEqual(cs2.get_state("hello"), "world_ram")
                self.assertFalse((self.tmp_dir / "data" / "creator_reup" / "creator_reup.db").exists())
                cs2.close()

            # 3. Boot MarketIntelligenceStore in :memory:
            with patch("market_intelligence.storage.os.path.abspath", side_effect=lambda p: fake_market_file if str(p).endswith("storage.py") else real_abspath(p)):
                ms = MarketIntelligenceStore()
                self.assertTrue(ms._in_memory)
                self.assertEqual(ms.db_path, ":memory:")
                ms.set_state("mkt_key", "mkt_val_ram")
                self.assertFalse((self.tmp_dir / "data" / "market_intelligence" / "market_intel.db").exists())
                self.assertTrue(supabase_store.flush_snapshot("market_intel", force=True))
                ms.close()

            with patch("market_intelligence.storage.os.path.abspath", side_effect=lambda p: fake_market_file if str(p).endswith("storage.py") else real_abspath(p)):
                ms2 = MarketIntelligenceStore()
                self.assertEqual(ms2.get_state("mkt_key"), "mkt_val_ram")
                self.assertFalse((self.tmp_dir / "data" / "market_intelligence" / "market_intel.db").exists())
                ms2.close()

    def test_account_login_migrates_default_and_syncs_vault_and_cookies(self):
        # Clear process SUPABASE_* so login RAM session governs get_supabase_config()
        for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_WORKSPACE"):
            os.environ.pop(k, None)

        # Seed existing 'default' workspace data + snapshot in FakeSupabaseClient
        self.fake.upsert("studio_gemini_keys", [{"workspace": "default", "label": "DefaultKey", "api_key": "AIzaDef123", "is_active": True}], on_conflict="workspace,api_key")
        self.fake.upsert("studio_settings", [{"workspace": "default", "key": "PLATFORM", "value": "youtube"}], on_conflict="workspace,key")
        self.fake.upload_object("studio-snapshots", "default/market_intel.db.gz", b"gz-fake-bytes")

        class FakeHttpResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self):
                return self._payload

        class FakeAuthSession:
            def post(self, url, json=None, headers=None, timeout=None):
                assert url.endswith("/api/auth/login")
                return FakeHttpResp(200, {
                    "accessToken": "jwt.demo.token",
                    "user": {"id": "u42", "email": "dat@example.com", "name": "Dat"},
                })

            def get(self, url, headers=None, timeout=None):
                assert url.endswith("/api/settings/supabase-session")
                assert headers.get("Authorization") == "Bearer jwt.demo.token"
                return FakeHttpResp(200, {
                    "success": True,
                    "url": "https://mock.supabase.co",
                    "service_key": "sb_secret_mock_key_123456",
                    "workspace": "user_u42",
                    "user_id": "u42",
                })

        fake_auth_sess = FakeAuthSession()
        with patch.object(supabase_store, "_get_session", return_value=fake_auth_sess), patch.object(
            supabase_store, "SupabaseRestClient", return_value=self.fake
        ), patch.object(supabase_store, "_read_env_file", return_value={}):
            # Redirect get_client to self.fake once RAM config is set
            with patch.object(supabase_store, "get_client", side_effect=lambda: self.fake if supabase_store.is_configured() else None):
                res = supabase_store.login_with_railway_account(
                    "https://my-app.up.railway.app",
                    "dat@example.com",
                    "secretpw",
                    migrate_default=True,
                )
                self.assertTrue(res["configured"])
                self.assertEqual(res["workspace"], "user_u42")
                self.assertTrue(res["migration"]["migrated"])
                self.assertEqual(res["migration"]["counts"].get("studio_gemini_keys"), 1)
                self.assertEqual(res["migration"]["counts"].get("snapshot_market_intel"), 1)
                self.assertIsNotNone(self.fake.download_object("studio-snapshots", "user_u42/market_intel.db.gz"))

                # Vault: studio_api_token, drive_sync_config, cloudflare keys
                supabase_store.set_vault_item("studio_api_token", "st_cloud_tok_999")
                self.assertEqual(supabase_store.get_runtime_studio_api_token(), "st_cloud_tok_999")

                import drive_sync_orchestrator
                orig_cfg_path = drive_sync_orchestrator.CONFIG_PATH
                try:
                    # CONFIG_PATH equals _DEFAULT_CONFIG_PATH -> routes to Supabase vault without touching local JSON!
                    saved_drive = drive_sync_orchestrator.save_drive_sync_config({"meme_folder_id": "folder_cloud_1"})
                    self.assertEqual(saved_drive["meme_folder_id"], "folder_cloud_1")
                    self.assertEqual(drive_sync_orchestrator.load_drive_sync_config()["meme_folder_id"], "folder_cloud_1")
                finally:
                    drive_sync_orchestrator.CONFIG_PATH = orig_cfg_path

                # Cookies sync to studio_platform_cookies & hydrate to temp path
                import reup_pipeline
                tmp_cookie_path = str(self.tmp_dir / "reup_cookies.txt")
                with patch.object(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", tmp_cookie_path):
                    reup_pipeline.save_manual_cookies(
                        "ttwid=abc123; sessionid=xyz999",
                        target_url="https://www.douyin.com/",
                        platform_source="douyin",
                    )
                    cookie_rows = supabase_store.list_platform_cookies()
                    self.assertEqual(len(cookie_rows), 1)
                    self.assertEqual(cookie_rows[0]["platform"], "douyin")
                    # Remove local cookie files and confirm hydration restores status from Supabase
                    os.remove(tmp_cookie_path)
                    plat_tmp = reup_pipeline._platform_cookie_path("douyin")
                    if os.path.exists(plat_tmp):
                        os.remove(plat_tmp)
                    st = reup_pipeline.get_manual_cookies_status()
                    self.assertTrue(st["has_cookies"])
                    self.assertIn("douyin", st["platforms"])

                # Logout clears RAM session & vault cache cleanly
                supabase_store.logout_account_session()
                self.assertFalse(supabase_store.get_runtime_account_info()["logged_in"])
                self.assertEqual(supabase_store.get_runtime_studio_api_token(), "")


class TestSupabaseFlaskApi(_EnvIsolationMixin, unittest.TestCase):
    def setUp(self):
        self._save_env()
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.tmp_env = self.tmp_dir / ".env"
        import app_ui
        self.app_ui = app_ui
        self.sb_mod = app_ui.load_mod("supabase_store", "supabase_store.py")
        self.client = app_ui.app.test_client()

    def tearDown(self):
        self._restore_env()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_endpoints_and_ui_card(self):
        # 1. HTML contains Supabase Cloud Storage card & Railway unlock UI
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        html = home.get_data(as_text=True)
        self.assertIn("Supabase Cloud Storage", html)
        self.assertIn("Mở khóa qua Railway", html)

        # 2. Schema endpoint
        r_schema = self.client.get("/api/supabase/schema")
        self.assertEqual(r_schema.status_code, 200)
        d_schema = r_schema.get_json()
        self.assertTrue(d_schema["success"])
        self.assertIn("studio_gemini_keys", d_schema["sql"])

        # 3. Status + Config + Sync endpoints with mocked supabase_store methods
        fake_status = {
            "configured": True,
            "connected": True,
            "url": "https://demo.supabase.co",
            "masked_key": "sb_secre...7890",
            "workspace": "default",
            "counts": {"studio_gemini_keys": 2},
            "missing_tables": [],
            "error": "",
        }
        with patch.object(self.sb_mod, "check_connection", return_value=fake_status), patch.object(
            self.sb_mod, "save_supabase_config", return_value={"configured": True}
        ) as m_save, patch.object(
            self.sb_mod, "push_local_to_supabase", return_value={"success": True, "pushed": {"gemini_keys": 2}}
        ), patch.object(
            self.sb_mod, "pull_supabase_to_local", return_value={"success": True, "pulled": {"gemini_keys": 2}}
        ):
            r_status = self.client.get("/api/supabase/status")
            self.assertEqual(r_status.status_code, 200)
            self.assertTrue(r_status.get_json()["connected"])

            r_cfg = self.client.post(
                "/api/supabase/config",
                json={"url": "https://demo.supabase.co", "service_key": "sb_secret_123", "workspace": "ws1"},
            )
            self.assertEqual(r_cfg.status_code, 200)
            self.assertTrue(r_cfg.get_json()["success"])
            m_save.assert_called_once_with(url="https://demo.supabase.co", service_key="sb_secret_123", workspace="ws1")

            r_push = self.client.post("/api/supabase/sync", json={"direction": "push"})
            self.assertEqual(r_push.status_code, 200)
            self.assertEqual(r_push.get_json()["pushed"]["gemini_keys"], 2)

            r_pull = self.client.post("/api/supabase/sync", json={"direction": "pull"})
            self.assertEqual(r_pull.status_code, 200)
            self.assertEqual(r_pull.get_json()["pulled"]["gemini_keys"], 2)

        with patch.object(self.sb_mod, "_read_env_file", return_value={}), patch.object(
            self.sb_mod, "unlock_from_railway", return_value={"configured": True}
        ) as m_unlock, patch.object(
            self.sb_mod, "check_connection", return_value=fake_status
        ):
            r_unlock = self.client.post(
                "/api/supabase/unlock",
                json={"railway_url": "https://demo.up.railway.app", "password": "pw", "remember": True},
            )
            self.assertEqual(r_unlock.status_code, 200)
            self.assertTrue(r_unlock.get_json()["success"])
            m_unlock.assert_called_once_with(
                railway_url="https://demo.up.railway.app",
                password="pw",
                remember_in_env=True,
                strip_local_supabase_keys=True,
            )

        with patch.object(
            self.sb_mod,
            "login_with_railway_account",
            return_value={"configured": True, "accessToken": "jwt123", "auth_user": {"id": "u1", "email": "a@b.com"}, "migration": {"migrated": True}},
        ) as m_login, patch.object(self.sb_mod, "check_connection", return_value=fake_status), patch.object(
            self.sb_mod, "logout_account_session"
        ) as m_logout:
            r_login = self.client.post(
                "/api/supabase/login-account",
                json={"railway_url": "https://demo.up.railway.app", "email": "a@b.com", "password": "pw"},
            )
            self.assertEqual(r_login.status_code, 200)
            self.assertTrue(r_login.get_json()["success"])
            self.assertEqual(r_login.get_json()["accessToken"], "jwt123")
            m_login.assert_called_once()

            r_logout = self.client.post("/api/supabase/logout-account")
            self.assertEqual(r_logout.status_code, 200)
            m_logout.assert_called_once()

        # Invalid URL returns 400
        with patch.object(self.sb_mod, "ENV_PATH", self.tmp_env):
            r_bad = self.client.post("/api/supabase/config", json={"url": "not-a-url", "service_key": "abc"})
            self.assertEqual(r_bad.status_code, 400)
            self.assertFalse(r_bad.get_json()["success"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
