import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import gdrive_uploader


class TestGdriveUploader(unittest.TestCase):
    def test_resolve_safe_studio_mp4_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            final_dir = Path(tmp) / "final"
            final_dir.mkdir()
            (final_dir / "ok.mp4").write_bytes(b"mp4data")
            (final_dir / "sub").mkdir()
            (final_dir / "sub" / "video.mp4").write_bytes(b"mp4sub")

            name1, p1 = gdrive_uploader.resolve_safe_studio_mp4(final_dir, "ok.mp4")
            self.assertEqual(name1, "ok.mp4")
            self.assertTrue(p1.is_file())

            name2, p2 = gdrive_uploader.resolve_safe_studio_mp4(final_dir, "sub/video.mp4")
            self.assertEqual(name2, "sub/video.mp4")
            self.assertTrue(p2.is_file())

            for bad in ("../secret.mp4", "a\\b.mp4", "__proto__.mp4", "bad.txt"):
                with self.assertRaises(ValueError):
                    gdrive_uploader.resolve_safe_studio_mp4(final_dir, bad)

    def test_resumable_upload_to_drive_chunked_308_then_200(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "demo.mp4"
            mp4.write_bytes(b"A" * 1024)

            init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example/session/1"})
            chunk1_resp = MagicMock(status_code=308, headers={"Range": "bytes=0-511"})
            chunk2_resp = MagicMock(
                status_code=200,
                headers={},
                json=lambda: {"id": "drv-123", "name": "demo.mp4", "size": "1024"},
            )

            sess = MagicMock()
            sess.post.return_value = init_resp
            sess.put.side_effect = [chunk1_resp, chunk2_resp]

            out = gdrive_uploader.resumable_upload_to_drive(
                file_path=mp4,
                access_token="tok-abc",
                folder_id="fld-1",
                chunk_size=512,
                session=sess,
            )
            self.assertEqual(out["id"], "drv-123")
            self.assertEqual(sess.put.call_count, 2)

    def test_upload_studio_video_to_drive_and_delete_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            final_dir = base / "final"
            final_dir.mkdir()
            mp4 = final_dir / "clip.mp4"
            mp4.write_bytes(b"0" * 2048)
            registry_path = base / "published_registry.json"

            tok_resp = MagicMock(
                status_code=200,
                json=lambda: {"accessToken": "tok-xyz", "folderId": "fld-xyz"},
            )
            reg_resp = MagicMock(
                status_code=201,
                json=lambda: {"id": "media-99", "storageKey": "gdrive:u1:drv-99", "originalName": "clip.mp4"},
            )

            with patch.object(gdrive_uploader.requests, "get", return_value=tok_resp), \
                 patch.object(gdrive_uploader.requests, "post", return_value=reg_resp), \
                 patch.object(gdrive_uploader, "resumable_upload_to_drive", return_value={"id": "drv-99"}):
                res = gdrive_uploader.upload_studio_video_to_drive(
                    file_name="clip.mp4",
                    final_dir=final_dir,
                    registry_path=registry_path,
                    api_base="https://api.example/api",
                    auth_headers={"Authorization": "Bearer jwt"},
                    delete_local=True,
                )

            self.assertEqual(res["driveFileId"], "drv-99")
            self.assertTrue(res["deletedLocal"])
            self.assertFalse(mp4.exists())
            saved_reg = json.loads(registry_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_reg["clip.mp4"]["gdriveFileId"], "drv-99")
            self.assertTrue(saved_reg["clip.mp4"]["localDeleted"])


class TestAutopubProxyDriveRoutes(unittest.TestCase):
    def test_local_studio_videos_and_drive_prefs_routes(self):
        import app_ui

        with tempfile.TemporaryDirectory() as tmp:
            final_dir = Path(tmp) / "final"
            final_dir.mkdir()
            (final_dir / "render_1.mp4").write_bytes(b"mp4content")
            (final_dir / "render_1_caption.txt").write_text("🎬 TIÊU ĐỀ: Test Title", encoding="utf-8")

            old_final = app_ui.app.config.get("FINAL_DIR")
            app_ui.app.config["FINAL_DIR"] = str(final_dir)
            try:
                client = app_ui.app.test_client()
                r_prefs = client.post(
                    "/api/autopub/local-drive-prefs",
                    json={"auto_upload": True, "delete_local": False, "token": "jwt-123"},
                )
                self.assertEqual(r_prefs.status_code, 200)
                self.assertTrue(r_prefs.get_json()["auto_upload"])
                self.assertTrue(r_prefs.get_json()["has_token"])

                with patch("autopub_proxy.requests.get", side_effect=Exception("offline")):
                    r_list = client.get("/api/autopub/local-studio-videos")
                self.assertEqual(r_list.status_code, 200)
                items = r_list.get_json()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["fileName"], "render_1.mp4")
                self.assertFalse(items[0]["driveUploaded"])
            finally:
                app_ui.app.config["FINAL_DIR"] = old_final


if __name__ == "__main__":
    unittest.main()
