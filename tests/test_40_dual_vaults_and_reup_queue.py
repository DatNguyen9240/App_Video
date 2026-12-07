import json
import os
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for p in (str(ROOT_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
import app_ui
import gdrive_uploader
import pipeline_tracker
import reup_pipeline
import reup_studio
import vault_manager


def _make_dummy_mp4(path: Path) -> Path:
    ffmpeg_exe = reup_pipeline.get_ffmpeg_exe()
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg_exe, "-y", "-nostdin",
            "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=1.2",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.2",
            "-c:v", "libx264", "-t", "1.2", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=20,
    )
    return path


def test_latest_video_threads_isolation_and_vault_scan(tmp_path, monkeypatch):
    import video_lifecycle_store as vls
    final_dir = tmp_path / "final"
    prof_path = tmp_path / "vault_profiles.json"
    reg_path = tmp_path / "lifecycle.json"
    monkeypatch.setattr(vault_manager, "DEFAULT_PROFILES_PATH", prof_path)
    monkeypatch.setattr(vls, "DEFAULT_REGISTRY_PATH", reg_path)
    monkeypatch.setattr(vls, "_load_db_registry_payload", lambda: None)
    monkeypatch.setattr(app_ui, "FINAL_DIR", str(final_dir))

    threads_mp4 = _make_dummy_mp4(final_dir / "threads" / "kenh_a" / "story_01" / "video.mp4")
    (threads_mp4.parent / "meta.json").write_text(
        json.dumps({"title": "Threads Story", "source": "threads", "vault": "threads", "profile_slug": "kenh_a"}),
        encoding="utf-8",
    )
    time.sleep(0.05)
    reup_mp4 = _make_dummy_mp4(final_dir / "reup" / "creator_b" / "reup_02" / "video.mp4")
    (reup_mp4.parent / "meta.json").write_text(
        json.dumps({"title": "Reup Clip", "source": "reup", "vault": "reup", "profile_slug": "creator_b"}),
        encoding="utf-8",
    )
    # Make reup clearly newer than threads
    now = time.time()
    os.utime(threads_mp4, (now - 60, now - 60))
    os.utime(reup_mp4, (now, now))

    client = app_ui.app.test_client()
    r_threads = client.get("/api/latest_video?vault=threads").get_json()
    assert r_threads["exists"] is True
    assert r_threads["filename"] == "threads/kenh_a/story_01/video.mp4"
    assert r_threads["vault"] == "threads"

    r_reup = client.get("/api/latest_video?vault=reup").get_json()
    assert r_reup["exists"] is True
    assert r_reup["filename"] == "reup/creator_b/reup_02/video.mp4"
    assert r_reup["vault"] == "reup"

    v_threads = client.get("/api/vault/videos?vault=threads").get_json()
    assert [v["rel_video"] for v in v_threads["videos"]] == ["threads/kenh_a/story_01/video.mp4"]

    v_reup = client.get("/api/vault/videos?vault=reup").get_json()
    assert [v["rel_video"] for v in v_reup["videos"]] == ["reup/creator_b/reup_02/video.mp4"]


def test_vault_profiles_crud_and_drive_subfolders(tmp_path, monkeypatch):
    prof_path = tmp_path / "vault_profiles.json"
    monkeypatch.setattr(vault_manager, "DEFAULT_PROFILES_PATH", prof_path)

    client = app_ui.app.test_client()
    res_save = client.post(
        "/api/vault/profiles",
        json={
            "vault": "reup",
            "name": "Review Động Vật",
            "account_ids": ["acc_fb_1", "acc_yt_1"],
            "default_hashtags": "#dongvat #shorts",
            "posts_per_day": 2,
            "post_times": ["09:00", "18:00"],
        },
    )
    assert res_save.status_code == 200
    saved = res_save.get_json()
    slug = saved["profile"]["slug"]
    assert slug
    assert saved["profile"]["account_ids"] == ["acc_fb_1", "acc_yt_1"]

    res_get = client.get("/api/vault/profiles?vault=reup").get_json()
    assert any(p["slug"] == slug for p in res_get["profiles"])

    # Compute Stock Runway (4 unpublished items @ 2/day = 2.0 days -> green)
    runway = vault_manager.compute_profile_runway(
        [{"vault": "reup", "profile_slug": slug, "lifecycle_status": "rendered"} for _ in range(4)],
        vault_manager.load_profiles(prof_path, sync_db=False),
    )
    matched_rw = [r for r in runway if r["vault"] == "reup" and r["slug"] == slug]
    assert matched_rw and matched_rw[0]["runway_days"] == 2.0
    assert matched_rw[0]["status_emoji"] == "🟢"

    # gdrive_uploader 4-segment rel_video check
    final_dir = tmp_path / "final"
    vid = _make_dummy_mp4(final_dir / "reup" / slug / "job_1" / "video.mp4")
    (vid.parent / "meta.json").write_text(
        json.dumps({"vault": "reup", "profile_slug": slug, "profile_name": "Review Động Vật"}),
        encoding="utf-8",
    )
    safe_rel, resolved = gdrive_uploader.resolve_safe_studio_mp4(final_dir, f"reup/{slug}/job_1/video.mp4")
    assert safe_rel == f"reup/{slug}/job_1/video.mp4"
    assert resolved == vid.resolve()

    # Drive hierarchy resolution mock: AutoPub_Videos -> Reup -> Review Động Vật
    created_folders = []

    def _fake_ensure(token, parent_id, name, session=None):
        created_folders.append((name, parent_id))
        return f"fld_{len(created_folders)}"

    monkeypatch.setattr(gdrive_uploader, "ensure_drive_subfolder", _fake_ensure)
    folder_id = gdrive_uploader.resolve_drive_target_folder(
        access_token="tok",
        root_folder_id="root_fld",
        rel_name=safe_rel,
        file_path=resolved,
    )
    assert folder_id == "fld_2"
    assert created_folders == [("Reup", "root_fld"), ("Review Động Vật", "fld_1")]

    # Delete custom profile
    res_del = client.delete(f"/api/vault/profiles?vault=reup&slug={slug}").get_json()
    assert res_del["success"] is True


def test_reup_multi_worker_queue_allows_adding_while_threads_and_reup_running(tmp_path, monkeypatch):
    from test_18_creator_reup_phase1 import _build_douyin_v1_payload, _set_tracker_idle

    app_ui.reset_creator_reup_runtime_for_tests(data_dir=str(tmp_path / "cr"))
    work_root = tmp_path / "reup_work"
    final_dir = tmp_path / "final"
    prof_path = tmp_path / "vault_profiles.json"
    rs_path = tmp_path / "reup_settings.json"

    import video_lifecycle_store as vls
    monkeypatch.setenv("REUP_STUDIO_WORK_DIR", str(work_root))
    monkeypatch.setattr(app_ui, "FINAL_DIR", str(final_dir))
    monkeypatch.setattr(reup_pipeline, "FINAL_DIR", str(final_dir))
    monkeypatch.setattr(vault_manager, "DEFAULT_PROFILES_PATH", prof_path)
    monkeypatch.setattr(vls, "DEFAULT_REGISTRY_PATH", tmp_path / "lifecycle.json")
    monkeypatch.setattr(vls, "_load_db_registry_payload", lambda: None)
    monkeypatch.setattr(vls, "_save_db_registry_payload", lambda *_a, **_kw: None)
    monkeypatch.setattr(app_ui, "_auto_push_rendered_to_drive", lambda *_a, **_kw: None)

    rs_mod = app_ui.load_mod("reup_settings", "reup_settings.py")
    monkeypatch.setattr(rs_mod, "DEFAULT_REUP_SETTINGS_PATH", rs_path)

    # 1. Pipeline tracker is RUNNING (Threads Studio active) -> Reup queue MUST NOT return 409!
    _set_tracker_idle()
    app_ui.tracker.reset()
    app_ui.tracker.start_step("render", "Threads đang render song song...", percent=45)

    client = app_ui.app.test_client()
    payload = _build_douyin_v1_payload(
        creator_id="creator_zoo",
        items=[
            {
                "video_id": f"771314263763666868{i}",
                "creator_id": "creator_zoo",
                "creator_name": "Thế Giới Động Vật",
                "video_url": f"https://www.douyin.com/video/771314263763666868{i}",
                "content_type": "video",
                "title": f"Clip {i}",
                "likes": 25000,
                "duration_seconds": 40,
                "published_at": "2026-11-28 16:05",
            }
            for i in (1, 2, 3)
        ],
    )
    assert client.post(
        "/api/creator_reup/import_json",
        json={"json_text": json.dumps(payload), "file_name": "zoo.json", "reference_time": "2026-11-28T18:06:00+07:00"},
    ).status_code == 200
    keys = [f"douyin:771314263763666868{i}" for i in (1, 2, 3)]
    assert client.post("/api/creator_reup/videos/rights", json={"video_keys": keys, "rights_status": "approved_for_reup"}).status_code == 200

    # Configure max_workers = 2
    cfg_resp = client.post("/api/reup/queue/config", json={"max_workers": 2}).get_json()
    assert cfg_resp["success"] is True and cfg_resp["max_workers"] == 2

    # Mock reup_pipeline.run_reup_pipeline to track concurrency peak cleanly
    active_lock = threading.Lock()
    state = {"active": 0, "peak": 0, "done": 0}
    two_running_event = threading.Event()
    all_done_event = threading.Event()
    outputs = []

    def _fake_reup_pipeline(**kwargs):
        with active_lock:
            state["active"] += 1
            if state["active"] > state["peak"]:
                state["peak"] = state["active"]
            if state["active"] >= 2:
                two_running_event.set()
        # Verify ReupWorker thread is immune to global Threads tracker cancellation
        assert pipeline_tracker.is_cancelled() is False
        time.sleep(0.25)
        out_rel = kwargs.get("output_filename") or f"reup/default/{time.time_ns()}/video.mp4"
        out_mp4 = _make_dummy_mp4(final_dir / out_rel)
        with active_lock:
            state["active"] -= 1
            state["done"] += 1
            outputs.append(out_rel)
            if state["done"] >= 3:
                all_done_event.set()
        return {
            "video_filename": out_rel,
            "video_path": str(out_mp4),
            "title": "Done Clip",
            "caption": "Caption demo",
            "duration_sec": 1.2,
        }

    fake_mod = types.SimpleNamespace(run_reup_pipeline=_fake_reup_pipeline)
    real_load_mod = app_ui.load_mod
    monkeypatch.setattr(app_ui, "load_mod", lambda n, f: fake_mod if n == "reup_pipeline" else real_load_mod(n, f))

    try:
        # Enqueue key[0] while Threads tracker is running -> MUST return 200
        r1 = client.post("/api/creator_reup/run_selected", json={"video_keys": [keys[0]], "reup_settings": {"max_workers": 2}})
        assert r1.status_code == 200, r1.get_json()
        assert r1.get_json()["queued"] == 1

        # Immediately add [keys[0], keys[1], keys[2]]: duplicate keys[0] skipped, keys[1..2] enqueued!
        r2 = client.post("/api/creator_reup/run_selected", json={"video_keys": keys, "reup_settings": {"max_workers": 2}})
        assert r2.status_code == 200, r2.get_json()
        d2 = r2.get_json()
        assert d2["queued"] == 2
        assert keys[0] in (d2.get("skipped_duplicates") or [])

        assert all_done_event.wait(timeout=15), f"Timed out waiting for 3 parallel reup jobs: {state}"
        assert state["peak"] == 2
        assert len(outputs) == 3
        assert all(o.startswith("reup/") and o.endswith(".mp4") for o in outputs)
    finally:
        _set_tracker_idle()
        if getattr(app_ui, "_creator_reup_executor", None) is not None:
            app_ui._creator_reup_executor.shutdown(wait=True)
            app_ui._creator_reup_executor = None
        if getattr(reup_studio.service, "_REUP_EXECUTOR", None) is not None:
            reup_studio.service._REUP_EXECUTOR.shutdown(wait=True)
            reup_studio.service._REUP_EXECUTOR = None


def test_ui_dual_vault_controls_and_inline_scripts():
    client = app_ui.app.test_client()
    html = client.get("/").get_data(as_text=True)

    for marker in (
        "Kho Thành Phẩm Reup theo Profile",
        "Kho Thành Phẩm Threads theo Profile",
        "dashboardVaultTab",
        "loadLatestVideo()",
        "/api/latest_video?vault=threads",
        "saveReupQueueConfig()",
        "cancelReupJob(",
        "openProfileModal(",
        "openDripModal(",
    ):
        assert marker in html, f"Missing UI marker in index HTML: {marker}"

    inline_scripts = re.findall(r"<script[^>]*>([\s\S]*?)</script>", html)
    for idx_s, js_block in enumerate(inline_scripts):
        if js_block.strip():
            chk = subprocess.run(["node", "--check", "-"], input=js_block, text=True, capture_output=True)
            assert chk.returncode == 0, f"Inline script #{idx_s} syntax error: {chk.stderr}"

    mixin_text = (ROOT_DIR / "static" / "js" / "autopub_mixin.js").read_text(encoding="utf-8")
    assert "apApplyProfileBinding(" in mixin_text
    assert "apScheduleDripBatch(" in mixin_text
