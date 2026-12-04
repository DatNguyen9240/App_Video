import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import excel_config_sync


class TestExcelConfigSync(unittest.TestCase):
    def test_export_parse_and_sync_excel(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xlsx = base / "config" / "autopub_config.xlsx"

            def fake_get(url, **kwargs):
                if url.endswith("/settings/platform-configs"):
                    return MagicMock(
                        status_code=200,
                        json=lambda: [
                            {"platform": "FACEBOOK", "appId": "fb-1", "redirectUri": "https://a/fb", "isActive": True},
                            {"platform": "YOUTUBE", "appId": "yt-1", "redirectUri": "https://a/yt", "isActive": True},
                        ],
                    )
                if url.endswith("/media/gdrive/status"):
                    return MagicMock(status_code=200, json=lambda: {"folderId": "1F5m2t3uPxSlicE8PQW70xjf7FSC6345g"})
                return MagicMock(status_code=404)

            with patch.object(excel_config_sync.requests, "get", side_effect=fake_get):
                exp = excel_config_sync.export_excel_template(
                    xlsx_path=xlsx,
                    api_base="https://api.example/api",
                    auth_headers={"Authorization": "Bearer jwt"},
                )
            self.assertTrue(xlsx.is_file())
            self.assertTrue(exp["fetched_from_server"])

            # Edit Excel with new secret + TikTok + Drive URL
            wb = openpyxl.load_workbook(xlsx)
            ws = wb["OAuth_Platforms"]
            ws["C2"] = "new_fb_secret"
            ws["B5"] = "tt-key-1"
            ws["C5"] = "tt-sec-1"
            wb["Google_Drive"]["B2"] = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz123456?usp=sharing"
            wb.save(xlsx)
            wb.close()

            parsed = excel_config_sync.parse_excel_config(xlsx)
            plats = {p["platform"]: p for p in parsed["platforms"]}
            self.assertEqual(set(plats.keys()), {"FACEBOOK", "YOUTUBE", "TIKTOK"})
            self.assertEqual(plats["FACEBOOK"]["appSecret"], "new_fb_secret")
            self.assertEqual(plats["YOUTUBE"]["appSecret"], "")
            self.assertIn("1AbCdEfGhIjKlMnOpQrStUvWxYz123456", parsed["drive_folder_id"])

            put_calls = []

            def fake_put(url, **kwargs):
                put_calls.append((url, kwargs.get("json")))
                if url.endswith("/media/gdrive/config"):
                    return MagicMock(status_code=200, json=lambda: {"folderId": "1AbCdEfGhIjKlMnOpQrStUvWxYz123456"})
                return MagicMock(status_code=200, json=lambda: {"ok": True})

            with patch.object(excel_config_sync.requests, "put", side_effect=fake_put):
                summary = excel_config_sync.sync_excel_to_server(
                    base_dir=base,
                    xlsx_path=xlsx,
                    api_base="https://api.example/api",
                    auth_headers={"Authorization": "Bearer jwt"},
                    trigger="manual",
                )

            self.assertTrue(summary["ok"])
            self.assertEqual(summary["synced_platforms"], ["FACEBOOK", "YOUTUBE", "TIKTOK"])
            self.assertEqual(summary["synced_drive_folder"], "1AbCdEfGhIjKlMnOpQrStUvWxYz123456")
            # YOUTUBE had blank secret so appSecret must not be sent
            yt_call = [payload for url, payload in put_calls if url.endswith("/YOUTUBE")][0]
            self.assertNotIn("appSecret", yt_call)

    def test_watcher_triggers_only_on_content_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xlsx = base / "config" / "autopub_config.xlsx"
            with patch.object(excel_config_sync.requests, "get", return_value=MagicMock(status_code=404)):
                exp = excel_config_sync.export_excel_template(
                    xlsx_path=xlsx,
                    api_base="https://api.example/api",
                    auth_headers={},
                )
            excel_config_sync.save_excel_state(base, {"last_hash": exp["hash"], "last_sync": None})

            watcher = excel_config_sync.ExcelConfigWatcher(
                base_dir=base,
                api_base_fn=lambda: "https://api.example/api",
                headers_fn=lambda: {"Authorization": "Bearer jwt"},
            )
            # First check primes _last_sig and sees unchanged hash -> None
            self.assertIsNone(watcher.check_once())

            # Modify Excel workbook -> watcher detects change and syncs
            wb = openpyxl.load_workbook(xlsx)
            wb["Google_Drive"]["B2"] = "1F5m2t3uPxSlicE8PQW70xjf7FSC6345g"
            wb.save(xlsx)
            wb.close()

            with patch.object(
                excel_config_sync.requests,
                "put",
                return_value=MagicMock(status_code=200, json=lambda: {"folderId": "1F5m2t3uPxSlicE8PQW70xjf7FSC6345g"}),
            ):
                res = watcher.check_once()
            self.assertIsNotNone(res)
            self.assertTrue(res["ok"])
            self.assertEqual(res["trigger"], "auto_save")
            self.assertEqual(res["synced_drive_folder"], "1F5m2t3uPxSlicE8PQW70xjf7FSC6345g")

            # Subsequent check without edit -> None
            self.assertIsNone(watcher.check_once())


class TestExcelFlaskRoutes(unittest.TestCase):
    def test_status_and_prefs_endpoints(self):
        import app_ui

        client = app_ui.app.test_client()
        r = client.get("/api/autopub/excel-config/status")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertIn("excel_path", data)
        self.assertIn("watch_enabled", data)


if __name__ == "__main__":
    unittest.main()
