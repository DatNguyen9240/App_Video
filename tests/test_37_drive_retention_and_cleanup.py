import json
import os
import time
from pathlib import Path

import app_ui
import storage_cleaner


def _make_video_folder(final_dir: Path, name: str, uploaded: bool, age_offset_sec: int = 0) -> Path:
    folder = final_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / f"{name}.mp4"
    mp4.write_bytes(b"MP4DATA" * 512)
    ts = time.time() - age_offset_sec
    os.utime(mp4, (ts, ts))
    if uploaded:
        (folder / "drive_meta.json").write_text(
            json.dumps({"driveFileId": f"drv_{name}", "fileName": f"{name}.mp4"}),
            encoding="utf-8",
        )
    return mp4


def test_cleanup_immediate_deletes_only_confirmed_drive_mp4s(tmp_path):
    final_dir = tmp_path / "final"
    uploaded_mp4 = _make_video_folder(final_dir, "vid_uploaded", uploaded=True)
    local_only_mp4 = _make_video_folder(final_dir, "vid_local_only", uploaded=False)

    res = storage_cleaner.cleanup_uploaded_local_mp4s(final_dir, retention_mode="immediate")
    assert res["deleted_files"] == ["vid_uploaded.mp4"]
    assert not uploaded_mp4.exists()
    assert (uploaded_mp4.parent / "drive_meta.json").is_file()
    assert local_only_mp4.is_file()


def test_cleanup_keep_latest_5_preserves_5_newest_and_removes_older(tmp_path):
    final_dir = tmp_path / "final"
    mp4s = []
    for i in range(7):
        mp4s.append(_make_video_folder(final_dir, f"vid_{i}", uploaded=True, age_offset_sec=(7 - i) * 60))

    res = storage_cleaner.cleanup_uploaded_local_mp4s(final_dir, retention_mode="keep_latest_5")
    assert len(res["deleted_files"]) == 2
    assert set(res["deleted_files"]) == {"vid_0.mp4", "vid_1.mp4"}
    for i in range(2, 7):
        assert mp4s[i].is_file()


def test_cleanup_temp_render_files_removes_only_stale_files(tmp_path):
    tmp_bg = tmp_path / "tmp_bg"
    tmp_bg.mkdir(parents=True, exist_ok=True)
    old_f = tmp_bg / "old_clip.mp4"
    old_f.write_bytes(b"123456")
    old_ts = time.time() - 48 * 3600
    os.utime(old_f, (old_ts, old_ts))

    fresh_f = tmp_bg / "fresh_clip.mp4"
    fresh_f.write_bytes(b"123456")

    res = storage_cleaner.cleanup_temp_render_files(tmp_path, max_age_hours=24.0)
    assert res["deleted_count"] == 1
    assert not old_f.exists()
    assert fresh_f.is_file()


def test_storage_api_stats_and_cleanup_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(app_ui, "OUTPUT_DIR", str(tmp_path))
    final_dir = tmp_path / "final"
    _make_video_folder(final_dir, "vid_api", uploaded=True)

    client = app_ui.app.test_client()
    r_stats = client.get("/api/storage/stats")
    assert r_stats.status_code == 200
    d_stats = r_stats.get_json()
    assert d_stats["success"] is True
    assert d_stats["local_mp4_count"] == 1
    assert d_stats["drive_uploaded_count"] == 1

    r_clean = client.post("/api/storage/cleanup", json={"retention_mode": "immediate"})
    assert r_clean.status_code == 200
    d_clean = r_clean.get_json()
    assert d_clean["success"] is True
    assert d_clean["mp4_cleanup"]["deleted_files"] == ["vid_api.mp4"]
    assert d_clean["stats"]["local_mp4_count"] == 0
