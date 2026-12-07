from pathlib import Path
from unittest.mock import MagicMock, patch

import app_ui
import drive_sync_orchestrator
from market_intelligence import market_media_cache


def test_drive_sync_overview_and_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_sync_orchestrator, "CONFIG_PATH", tmp_path / "drive_sync_config.json")
    monkeypatch.setattr(drive_sync_orchestrator, "BG_MANIFEST_PATH", tmp_path / "bg_drive_manifest.json")

    client = app_ui.app.test_client()
    r_post = client.post(
        "/api/drive/sync-config",
        json={"meme_folder_id": "meme-folder-123", "bg_folder_id": "bg-folder-456", "auto_sync_on_auth": True},
    )
    assert r_post.status_code == 200
    assert r_post.get_json()["config"]["meme_folder_id"] == "meme-folder-123"
    assert r_post.get_json()["config"]["bg_folder_id"] == "bg-folder-456"

    r_get = client.get("/api/drive/sync-overview")
    assert r_get.status_code == 200
    data = r_get.get_json()
    assert data["success"] is True
    assert set(data["sources"].keys()) >= {
        "market_intelligence",
        "creator_crawler",
        "meme_library",
        "bg_library",
        "threads_media",
        "autopub_drive",
    }
    assert data["sources"]["meme_library"]["folder_id"] == "meme-folder-123"
    assert data["sources"]["bg_library"]["folder_id"] == "bg-folder-456"


def test_unified_drive_sync_all_executes_all_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_sync_orchestrator, "CONFIG_PATH", tmp_path / "drive_sync_config.json")
    monkeypatch.setattr(drive_sync_orchestrator, "BG_MANIFEST_PATH", tmp_path / "bg_drive_manifest.json")
    monkeypatch.setattr(drive_sync_orchestrator, "BGM_MANIFEST_PATH", tmp_path / "bgm_drive_manifest.json")

    fake_market_rt = {
        "client": MagicMock(get_public_config_summary=lambda: {"token_configured": True}),
        "sync_service": MagicMock(sync_now=lambda trigger_source="": {"ok": True, "status": "completed"}),
        "store": MagicMock(list_market_items=lambda platform="threads", limit=12: []),
    }
    fake_creator_rt = {
        "sync_service": MagicMock(sync_now=lambda trigger_source="": {"ok": True}),
    }

    fake_bgm_payload = {"ok": True, "count": 2, "items": [{"id": "bgm1", "category": "funny"}, {"id": "bgm2", "category": "lofi"}]}
    with patch("meme_drive_sync.sync_drive_memes", return_value={"downloaded": 2, "skipped": 0}), \
         patch("bg_drive_sync.list_drive_bg_files", return_value=[{"drive_id": "bg1", "name": "sand.mp4"}]), \
         patch("bgm_drive_sync.sync_bgm_manifest", return_value=fake_bgm_payload):
        res = drive_sync_orchestrator.sync_all(
            market_rt=fake_market_rt,
            creator_rt=fake_creator_rt,
            trigger_source="test_suite",
            prewarm_media=True,
        )

    assert res["ok"] is True
    steps = res["summary"]["steps"]
    assert steps["market_intelligence"]["ok"] is True
    assert steps["creator_crawler"]["ok"] is True
    assert steps["meme_library"]["ok"] is True
    assert steps["bg_library"]["count"] == 1
    assert steps["bgm_library"]["ok"] is True
    assert steps["bgm_library"]["count"] == 2
    assert (tmp_path / "bg_drive_manifest.json").is_file()


def test_download_drive_file_falls_back_to_oauth_bearer(tmp_path):
    dest = tmp_path / "private_photo.jpg"
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.headers = {"Content-Type": "image/jpeg"}
    fake_resp.iter_content.return_value = [b"\xff\xd8\xff" + b"0" * 2048]
    fake_resp.__enter__ = lambda s: s
    fake_resp.__exit__ = lambda s, *a: False

    with patch("meme_drive_sync.download_drive_file", return_value=False), \
         patch("requests.get", return_value=fake_resp) as mock_get:
        ok = drive_sync_orchestrator.download_drive_file_with_oauth(
            "1PrivateFileId123456",
            dest,
            oauth_token="ya29.test_oauth_token",
        )

    assert ok is True
    assert dest.is_file() and dest.stat().st_size > 1024
    assert mock_get.call_args[1]["headers"]["Authorization"] == "Bearer ya29.test_oauth_token"
