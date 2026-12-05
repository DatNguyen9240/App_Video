"""
Test Case Suite 09: Web Studio Flask API Endpoints (app_ui.py)
=============================================================
Kiểm thử các REST API endpoints của giao diện Web Studio:
  - /api/pipeline_status
  - /api/settings (GET / POST)
  - /api/latest_video
  - /api/trending_topics
  - /api/documentary_media (Streaming & Security check)
  - /api/reset_tracker
"""

import os
import sys
import json
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

import app_ui


class TestAppUiApi(unittest.TestCase):

    def setUp(self):
        app_ui.app.config["TESTING"] = True
        self.client = app_ui.app.test_client()

    def test_api_pipeline_status(self):
        """Endpoint /api/pipeline_status trả về JSON trạng thái hợp lệ."""
        res = self.client.get("/api/pipeline_status")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("steps", data)
        self.assertIn("current_step_id", data)

    def test_api_settings_get_and_post(self):
        """Endpoint /api/settings đọc và cập nhật cài đặt."""
        # GET settings
        res = self.client.get("/api/settings")
        self.assertEqual(res.status_code, 200)
        settings = res.get_json()
        self.assertIsInstance(settings, dict)

        # POST settings update
        new_payload = {"platform": "documentary", "author_voice": "adam"}
        res2 = self.client.post(
            "/api/settings",
            data=json.dumps(new_payload),
            content_type="application/json"
        )
        self.assertEqual(res2.status_code, 200)
        data2 = res2.get_json()
        self.assertTrue(data2.get("success", False))

    def test_api_latest_video(self):
        """Endpoint /api/latest_video không được trả về file tạm hoặc crash ngoài context."""
        res = self.client.get("/api/latest_video")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("exists", data)
        if data.get("exists"):
            self.assertIn("filename", data)
            if data.get("filename"):
                self.assertFalse(data["filename"].startswith("_"))

    def test_api_trending_topics(self):
        """Endpoint /api/trending_topics trả về danh sách các chủ đề thịnh hành."""
        res = self.client.get("/api/trending_topics")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("topics", data)

    def test_api_documentary_media_security(self):
        """Bảo mật: Ngăn chặn triệt để path traversal qua /api/documentary_media."""
        # Thử tấn công path traversal
        res = self.client.get("/api/documentary_media?path=../../../../etc/passwd")
        self.assertIn(res.status_code, [403, 404])

        res2 = self.client.get("/api/documentary_media?path=..\\..\\windows\\system32\\cmd.exe")
        self.assertIn(res2.status_code, [403, 404])

    def test_api_reset_tracker(self):
        """Endpoint /api/reset_tracker đưa pipeline về trạng thái sẵn sàng."""
        res = self.client.post("/api/reset_tracker")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data.get("success", False))

    def test_studio_cors_and_remote_token_auth(self):
        """CORS headers, OPTIONS preflight, and STUDIO_API_TOKEN enforcement for remote origins."""
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            env_file = os.path.join(tmp, ".env")
            with patch.object(app_ui, "ENV_PATH", env_file), \
                 patch.dict(os.environ, {"STUDIO_API_TOKEN": "st_test_secret_123", "STUDIO_CORS_ORIGINS": "*"}):
                # 1. OPTIONS preflight succeeds with CORS headers
                opt = self.client.open(
                    "/api/pipeline_status",
                    method="OPTIONS",
                    headers={"Origin": "https://my-studio.vercel.app"},
                )
                self.assertEqual(opt.status_code, 204)
                self.assertEqual(opt.headers.get("Access-Control-Allow-Origin"), "https://my-studio.vercel.app")
                self.assertIn("X-Studio-Token", opt.headers.get("Access-Control-Allow-Headers", ""))

                # 2. Local loopback without forwarding headers or remote origin works without token
                local_res = self.client.get("/api/pipeline_status")
                self.assertEqual(local_res.status_code, 200)

                # 3. Remote origin / proxied request without token gets 401
                remote_no_tok = self.client.get(
                    "/api/pipeline_status",
                    headers={"Origin": "https://my-studio.vercel.app", "X-Forwarded-For": "203.0.113.5"},
                )
                self.assertEqual(remote_no_tok.status_code, 401)

                # 4. Remote request with valid X-Studio-Token, Bearer, or ?token= succeeds
                remote_hdr = self.client.get(
                    "/api/pipeline_status",
                    headers={
                        "Origin": "https://my-studio.vercel.app",
                        "X-Forwarded-For": "203.0.113.5",
                        "X-Studio-Token": "st_test_secret_123",
                    },
                )
                self.assertEqual(remote_hdr.status_code, 200)
                self.assertEqual(remote_hdr.headers.get("Access-Control-Allow-Origin"), "https://my-studio.vercel.app")

                remote_q = self.client.get(
                    "/api/pipeline_status?token=st_test_secret_123",
                    headers={"Origin": "https://my-studio.vercel.app", "X-Forwarded-For": "203.0.113.5"},
                )
                self.assertEqual(remote_q.status_code, 200)

                # 5. /api/studio/ping reports auth status cleanly
                ping_bad = self.client.get(
                    "/api/studio/ping",
                    headers={"Origin": "https://my-studio.vercel.app", "X-Forwarded-For": "203.0.113.5"},
                )
                self.assertEqual(ping_bad.status_code, 200)
                self.assertTrue(ping_bad.get_json()["auth_enabled"])
                self.assertFalse(ping_bad.get_json()["authenticated"])

                ping_ok = self.client.get(
                    "/api/studio/ping",
                    headers={
                        "Origin": "https://my-studio.vercel.app",
                        "X-Forwarded-For": "203.0.113.5",
                        "X-Studio-Token": "st_test_secret_123",
                    },
                )
                self.assertTrue(ping_ok.get_json()["authenticated"])

    def test_studio_security_endpoint_generates_token_in_temp_env(self):
        """POST /api/studio/security generates and writes STUDIO_API_TOKEN without leaking on GET."""
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            env_file = os.path.join(tmp, ".env")
            with patch.object(app_ui, "ENV_PATH", env_file), \
                 patch.dict(os.environ, {}, clear=False):
                os.environ.pop("STUDIO_API_TOKEN", None)
                os.environ.pop("APP_STUDIO_API_TOKEN", None)
                post_res = self.client.post("/api/studio/security", json={"generate": True})
                self.assertEqual(post_res.status_code, 200)
                pdata = post_res.get_json()
                self.assertTrue(pdata["success"])
                self.assertTrue(pdata["token"].startswith("st_"))

                get_res = self.client.get("/api/studio/security")
                gdata = get_res.get_json()
                self.assertTrue(gdata["has_token"])
                self.assertNotIn(pdata["token"], json.dumps(gdata))
                os.environ.pop("STUDIO_API_TOKEN", None)

    def test_vercel_web_bundle_contains_full_studio_ui(self):
        """Exported web/ bundle includes all tabs and dual-backend bridge scripts."""
        web_dir = os.path.join(ROOT_DIR, "web")
        for fn in ("index.html", "config.js", "studio_bridge.js", "autopub_mixin.js", "dashboard_theme.css", "vercel.json"):
            self.assertTrue(os.path.exists(os.path.join(web_dir, fn)), f"Missing web/{fn}")
        html = open(os.path.join(web_dir, "index.html"), "r", encoding="utf-8").read()
        for token in (
            "/config.js",
            "/studio_bridge.js",
            "/autopub_mixin.js",
            "const { createApp } = Vue;",
            "currentTab === 'dashboard'",
            "currentTab === 'market'",
            "currentTab === 'studio'",
            "currentTab === 'reup'",
            "currentTab === 'autopub'",
            "currentTab === 'accounts'",
            "currentTab === 'system'",
        ):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()
