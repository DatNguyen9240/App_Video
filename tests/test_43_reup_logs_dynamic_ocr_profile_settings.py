"""Tests for:
1. Douyin Playwright strict aweme_id + audio stream verification & _url_cache poisoning protection
2. Parallel run_reup_pipeline work_dir uniqueness (zero source.mp4 collisions)
3. Dynamic Subtitle-Tracking OCR (single-frame coords, corner logo ignore, temporal enable='between(t,...)' masking, centered sub margins)
4. Per-Profile Reup Settings API + mixed-profile Creator Reup batch + Live Logs panel in Reup Editor UI
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
for p in (str(ROOT), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _make_fake_playwright_ctx(*, responses=None, eval_value=None, url="https://www.douyin.com/video/7691517356645149049"):
    class FakePage:
        def __init__(self):
            self.url = url
            self._cb = None

        def on(self, event, cb):
            if event == "response":
                self._cb = cb

        def goto(self, _u, **_kw):
            if self._cb and responses:
                for r in responses:
                    self._cb(r)

        def wait_for_timeout(self, _ms):
            pass

        def evaluate(self, script):
            if isinstance(eval_value, types.FunctionType):
                return eval_value(script)
            return eval_value

        def title(self):
            return "Linh cẩu thảo nguyên - 抖音"

    class FakeContext:
        def add_cookies(self, _c):
            pass

        def new_page(self):
            return FakePage()

        def cookies(self):
            return []

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **_kw):
            return FakeContext()

        def close(self):
            pass

    class FakePW:
        def __init__(self):
            self.chromium = types.SimpleNamespace(launch=lambda **_kw: FakeBrowser())

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

    return lambda: FakePW()


def test_douyin_strict_target_id_rejects_recommended_feed_and_silent_cache(tmp_path, monkeypatch):
    from creator_reup import playwright_media_downloader as pmd
    import reup_pipeline

    monkeypatch.setattr(pmd.shutil, "which", lambda _n: None)
    monkeypatch.setattr(pmd, "_resolve_ffprobe_exe", lambda _f=None: "nonexistent_ffprobe")
    monkeypatch.setattr(pmd, "load_platform_cookies_for_playwright", lambda *_a, **_kw: [{"name": "ttwid", "value": "abc"}])

    # 1) Feed detail response with DIFFERENT aweme_id MUST NOT replace target_vid!
    wrong_aweme = types.SimpleNamespace(
        url="https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=999999",
        status=200,
        json=lambda: {
            "aweme_detail": {
                "aweme_id": "999999000111",
                "desc": "Wrong Movie Review",
                "video": {"play_addr": {"url_list": ["https://v26.douyinvod.com/wrong_movie.mp4"]}},
            }
        },
    )
    right_aweme = types.SimpleNamespace(
        url="https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=7691517356645149049",
        status=200,
        json=lambda: {
            "aweme_detail": {
                "aweme_id": "7691517356645149049",
                "desc": "Linh Cẩu Thảo Nguyên",
                "video": {"duration": 154000, "play_addr": {"url_list": ["https://v26.douyinvod.com/hyena_real.mp4"]}},
            }
        },
    )

    seen_urls = []

    class _FakeHttpResp:
        def __init__(self):
            self.headers = {"Content-Length": str(60 * 1024)}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=65536):
            return [b"mp4bytes" * (8 * 1024)]

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

    def fake_http_get(url, headers=None, cookies=None, stream=True, timeout=60):
        seen_urls.append(url)
        return _FakeHttpResp()

    logs = []
    res = pmd.download_douyin_with_playwright(
        "https://www.douyin.com/video/7691517356645149049",
        str(tmp_path / "dy_ok"),
        playwright_factory=_make_fake_playwright_ctx(responses=[wrong_aweme, right_aweme]),
        http_get=fake_http_get,
        log_cb=logs.append,
    )
    assert res["verified_aweme_id"] == "7691517356645149049"
    assert res["title"] == "Linh Cẩu Thảo Nguyên"
    assert seen_urls == ["https://v26.douyinvod.com/hyena_real.mp4"]
    assert any("7691517356645149049" in line for line in logs)

    # 2) Redirected away from target_vid without target aweme_detail -> explicit RuntimeError (never feed fallback!)
    import pytest
    with pytest.raises(RuntimeError) as exc_redir:
        pmd.download_douyin_with_playwright(
            "https://www.douyin.com/video/7691517356645149049",
            str(tmp_path / "dy_redir"),
            timeout_sec=0.1,
            playwright_factory=_make_fake_playwright_ctx(
                responses=[wrong_aweme],
                url="https://www.douyin.com/?recommend=1",
            ),
            http_get=fake_http_get,
        )
    assert "chuyển hướng khỏi video mục tiêu" in str(exc_redir.value)

    # 3) _url_cache rejects mismatched video_id OR silent file (has_audio=False)
    monkeypatch.setattr(reup_pipeline, "REUP_WORK_DIR", str(tmp_path / "rw"))
    bad_mp4 = tmp_path / "rw" / "wrong_source.mp4"
    bad_mp4.parent.mkdir(parents=True, exist_ok=True)
    bad_mp4.write_bytes(b"0" * 20000)

    cache_p = Path(reup_pipeline._url_cache_meta_path("https://www.douyin.com/video/7691517356645149049"))
    cache_p.parent.mkdir(parents=True, exist_ok=True)
    cache_p.write_text(json.dumps({
        "url": "https://www.douyin.com/video/7691517356645149049",
        "verified_video_id": "999999000111",
        "source_video": str(bad_mp4),
    }), encoding="utf-8")
    monkeypatch.setattr(reup_pipeline, "probe_video_info", lambda _p: {"width": 1920, "height": 1080, "duration": 10.0, "has_audio": True})
    assert reup_pipeline._find_cached_source_for_url("https://www.douyin.com/video/7691517356645149049") is None

    # Same video_id but silent video -> also rejected
    cache_p.write_text(json.dumps({
        "url": "https://www.douyin.com/video/7691517356645149049",
        "verified_video_id": "7691517356645149049",
        "source_video": str(bad_mp4),
    }), encoding="utf-8")
    monkeypatch.setattr(reup_pipeline, "probe_video_info", lambda _p: {"width": 1920, "height": 1080, "duration": 10.0, "has_audio": False})
    assert reup_pipeline._find_cached_source_for_url("https://www.douyin.com/video/7691517356645149049") is None


def test_dynamic_subtitle_tracking_ocr_ignores_watermark_tracks_time_and_renders_clean_mp4(tmp_path, monkeypatch):
    import reup_pipeline
    from reup_studio import subtitle_detector

    bg_audio = __import__("04_bg_audio")
    exe = bg_audio.get_ffmpeg_exe()

    # Build a synthetic 7-second 640x360 video using FFmpeg:
    # - 0..7s: small bright corner box top-left (x=12, y=10, w=68, h=28) simulating corner channel logo
    # - 1.0..2.8s: wide centered bright subtitle bar near bottom (x=140, y=285, w=360, h=42)
    # - 3.0..4.8s: CLEAN frame with NO bottom subtitle (logo remains in top-left!)
    # - 5.0..6.8s: wide centered bright subtitle bar near bottom (x=110, y=285, w=420, h=42)
    src_mp4 = tmp_path / "dyn_ocr_src.mp4"
    aud_wav = tmp_path / "dyn_ocr_aud.wav"
    vf_chain = ",".join([
        "drawbox=x=12:y=10:w=68:h=28:color=white@0.95:t=fill",
        "drawbox=x=140:y=285:w=360:h=42:color=white@0.95:t=fill:enable='between(t,1.0,2.8)'",
        "drawbox=x=110:y=285:w=420:h=42:color=white@0.95:t=fill:enable='between(t,5.0,6.8)'",
    ])
    subprocess.run(
        [
            exe, "-y", "-f", "lavfi", "-i", "color=c=0x1e293b:s=640x360:r=15",
            "-vf", vf_chain, "-t", "7.0", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src_mp4),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [exe, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "7.0", str(aud_wav)],
        check=True,
        capture_output=True,
    )

    # Verify _is_corner_watermark distinguishes corner logo from wide subtitle
    assert subtitle_detector._is_corner_watermark({"x_percent": 0.02, "y_percent": 0.02, "width_percent": 0.12, "height_percent": 0.08, "region": "top_left"}) is True
    assert subtitle_detector._is_corner_watermark({"x_percent": 0.16, "y_percent": 0.78, "width_percent": 0.68, "height_percent": 0.12, "region": "bottom_sub"}) is False

    # Fake EasyOCR reader whose output inspects strip brightness cleanly (white bar -> subtitle text; dark background -> [])
    def _fake_readtext(arr, detail=1, paragraph=False):
        h, w = arr.shape[:2]
        # Discovery pass sends full frame (~300+ px tall): always return corner logo + bottom sub
        if h >= 220:
            return [
                ([[12, 10], [80, 10], [80, 38], [12, 38]], "特工一号", 0.94),
                ([[140, int(h * 0.78)], [500, int(h * 0.78)], [500, int(h * 0.91)], [140, int(h * 0.91)]], "动物世界字幕", 0.95),
            ]
        # Strip pass (~60-120px tall): check if centered bright subtitle pixels exist!
        mid_row = arr[:, int(w * 0.25):int(w * 0.75)]
        if mid_row.mean() > 50:
            return [([[int(w * 0.20), int(h * 0.2)], [int(w * 0.80), int(h * 0.2)], [int(w * 0.80), int(h * 0.8)], [int(w * 0.20), int(h * 0.8)]], " linh cẩu ", 0.96)]
        return []

    fake_reader = types.SimpleNamespace(readtext=_fake_readtext)
    monkeypatch.setattr(subtitle_detector, "_get_easyocr_reader", lambda: fake_reader)
    monkeypatch.setattr(subtitle_detector, "_detect_with_gemini_vision", lambda _p: None)

    segs = [
        {"id": 1, "start_ms": 1200, "end_ms": 2600, "vi_text": "Câu một có sub cũ"},
        {"id": 2, "start_ms": 3300, "end_ms": 4500, "vi_text": "Khoảng sạch không có sub cũ"},
        {"id": 3, "start_ms": 5200, "end_ms": 6600, "vi_text": "Câu ba lại có sub cũ"},
    ]
    det = subtitle_detector.detect_subtitle_band(
        str(src_mp4),
        str(tmp_path / "ocr_dyn"),
        duration_sec=7.0,
        ffmpeg_exe=exe,
        segments=segs,
        tracking_mode="dynamic_sub_only",
        ignore_watermarks=True,
    )
    assert det["detected"] is True
    assert det["ignored_watermarks_count"] >= 0
    tracks = det["dynamic_mask_tracks"]
    assert len(tracks) == 2, f"Expected 2 subtitled windows (leaving t=3.3..4.5 unmasked), got {tracks}"
    assert tracks[0]["start_sec"] < 2.0 and tracks[0]["end_sec"] <= 3.0
    assert tracks[1]["start_sec"] >= 5.0 and tracks[1]["end_sec"] <= 7.0
    assert all(t["region"] == "bottom_sub" for t in tracks)

    # Subtitle layout must keep balanced centered margins (even if box width were smaller)
    lay = reup_pipeline.compute_effective_subtitle_layout(
        640, 360, 1080, 1920,
        frame_mode="blur_bg",
        subtitle_position_mode="at_old_sub",
        mask_boxes=[{"x_percent": 0.115, "y_percent": 0.78, "width_percent": 0.37, "height_percent": 0.10, "region": "bottom_sub"}],
    )
    assert lay["margin_l"] == 60 and lay["margin_r"] == 60

    # Render full MP4 with temporal solid_box masking + verify frame at t=1.9s IS masked, t=3.9s has clean blue-slate frame (not black box!)
    ass_p = tmp_path / "test_dyn.ass"
    reup_pipeline.write_reup_ass_subtitles(segs, str(ass_p), subtitles_enabled=False)
    out_mp4 = tmp_path / "rendered_dyn.mp4"
    # Render 14 tracks (> 10 filter threshold) to also test -filter_complex_script on Windows!
    padded_tracks = list(tracks) + [
        {"start_sec": 1.1 + i * 0.05, "end_sec": 1.2 + i * 0.05, "x_percent": 0.18, "y_percent": 0.78, "width_percent": 0.64, "height_percent": 0.12}
        for i in range(10)
    ]
    reup_pipeline.render_reup_video(
        source_video=str(src_mp4),
        mixed_audio_wav=str(aud_wav),
        ass_path=str(ass_p),
        output_mp4=str(out_mp4),
        frame_mode="blur_bg",
        mask_old_sub=True,
        subtitle_cover_mode="solid_box",
        mask_bg_opacity=0.98,
        mask_boxes=padded_tracks,
        duration_sec=7.0,
    )
    assert out_mp4.is_file() and out_mp4.stat().st_size > 20000
    assert (tmp_path / "ffmpeg_filter.txt").is_file()

    # Check pixel luma at bottom-sub center (y ~ 50% + 0.84 * 31.6% ~ 1210px in 1080x1920):
    # At t=1.9s (sub active + solid_box black@0.98 active) -> VERY DARK (< 30)
    # At t=3.9s (clean period, NO mask active) -> slate blue ~ (30,41,59) vs masked; white bar not present
    for ts, label in ((1.9, "masked"), (3.9, "unmasked")):
        fjpg = tmp_path / f"chk_{label}.jpg"
        subprocess.run([exe, "-y", "-ss", str(ts), "-i", str(out_mp4), "-frames:v", "1", str(fjpg)], check=True, capture_output=True)
        assert fjpg.is_file()
    with Image.open(tmp_path / "chk_masked.jpg") as im_m, Image.open(tmp_path / "chk_unmasked.jpg") as im_u:
        # Foreground height in 1080x1920 for 16:9 is 607.5px centered at y=656..1264; bottom_sub y=0.84 -> y=1166
        px_m = im_m.getpixel((540, 1166))
        px_u = im_u.getpixel((540, 1166))
        assert sum(px_m) < 40, f"Expected black solid_box mask at t=1.9s, got {px_m}"
        assert sum(px_u) > sum(px_m) + 30, f"Expected unmasked slate video at t=3.9s, got {px_u} vs {px_m}"


def test_per_profile_reup_settings_mixed_batch_and_live_logs_ui(tmp_path, monkeypatch):
    import app_ui
    import reup_pipeline
    import reup_settings
    import reup_studio
    import vault_manager
    import video_lifecycle_store as vls
    from test_18_creator_reup_phase1 import _build_douyin_v1_payload, _set_tracker_idle

    app_ui.reset_creator_reup_runtime_for_tests(data_dir=str(tmp_path / "cr"))
    _set_tracker_idle()

    rs_path = tmp_path / "reup_settings.json"
    rp_path = tmp_path / "reup_profile_settings.json"
    prof_json = tmp_path / "vault_profiles.json"
    work_root = tmp_path / "reup_work"
    final_dir = tmp_path / "final"

    monkeypatch.setattr(reup_settings, "DEFAULT_REUP_SETTINGS_PATH", rs_path)
    monkeypatch.setenv("REUP_SETTINGS_PATH", str(rs_path))
    monkeypatch.setattr(reup_settings, "DEFAULT_PROFILE_SETTINGS_PATH", rp_path)
    monkeypatch.setenv("REUP_PROFILE_SETTINGS_PATH", str(rp_path))
    monkeypatch.setattr(vault_manager, "DEFAULT_PROFILES_PATH", prof_json)
    monkeypatch.setattr(vault_manager, "_load_db_profiles", lambda: None)
    monkeypatch.setattr(vault_manager, "_save_db_profiles", lambda *_a, **_kw: None)
    monkeypatch.setattr(reup_studio.job_store, "DEFAULT_REUP_WORK_DIR", work_root)
    monkeypatch.setenv("REUP_STUDIO_WORK_DIR", str(work_root))
    monkeypatch.setattr(app_ui, "FINAL_DIR", str(final_dir))
    monkeypatch.setattr(reup_pipeline, "REUP_WORK_DIR", str(work_root))
    monkeypatch.setattr(reup_pipeline, "FINAL_DIR", str(final_dir))
    monkeypatch.setattr(vls, "DEFAULT_REGISTRY_PATH", tmp_path / "lifecycle.json")
    monkeypatch.setattr(vls, "_load_db_registry_payload", lambda: None)
    monkeypatch.setattr(vls, "_save_db_registry_payload", lambda *_a, **_kw: None)
    monkeypatch.setattr(app_ui, "_auto_push_rendered_to_drive", lambda *_a, **_kw: None)

    client = app_ui.app.test_client()

    # Create Profile A & Profile B and configure distinct per-profile Reup settings via API
    pa = client.post("/api/vault/profiles", json={"vault": "reup", "name": "Kênh Động Vật"}).get_json()["profile"]
    pb = client.post("/api/vault/profiles", json={"vault": "reup", "name": "Kênh Review Phim"}).get_json()["profile"]
    slug_a, slug_b = pa["slug"], pb["slug"]

    r_sa = client.post("/api/reup/settings", json={
        "profile_slug": slug_a,
        "voice": "gemini:Puck",
        "translation_mode": "genz_viet",
        "subtitle_position_mode": "below_video",
        "ocr_tracking_mode": "dynamic_sub_only",
    }).get_json()
    assert r_sa["success"] is True and slug_a in r_sa["customized_profiles"]

    r_sb = client.post("/api/reup/settings", json={
        "profile_slug": slug_b,
        "voice": "capcut:BV075_streaming",
        "translation_mode": "review_phim",
        "subtitle_position_mode": "at_old_sub",
        "ocr_tracking_mode": "static_sub_only",
    }).get_json()
    assert r_sb["success"] is True and set(r_sb["customized_profiles"]) >= {slug_a, slug_b}

    assert client.get(f"/api/reup/settings?profile_slug={slug_a}").get_json()["settings"]["voice"] == "gemini:Puck"
    assert client.get(f"/api/reup/settings?profile_slug={slug_b}").get_json()["settings"]["translation_mode"] == "review_phim"

    # Import two videos from different creators -> mapped to Profile A vs Profile B!
    p_a = _build_douyin_v1_payload(creator_id="c_animal", items=[{
        "video_id": "7691517356645149049", "creator_id": "c_animal", "creator_name": "Kênh Động Vật",
        "video_url": "https://www.douyin.com/video/7691517356645149049", "content_type": "video",
        "title": "Linh cẩu", "likes": 25000, "duration_seconds": 30, "published_at": "2026-12-07 10:00",
    }])
    p_a["creator"]["creator_name"] = "Kênh Động Vật"
    p_b = _build_douyin_v1_payload(creator_id="c_movie", items=[{
        "video_id": "7701574755829582437", "creator_id": "c_movie", "creator_name": "Kênh Review Phim",
        "video_url": "https://www.douyin.com/video/7701574755829582437", "content_type": "video",
        "title": "Review phim", "likes": 25000, "duration_seconds": 30, "published_at": "2026-12-07 10:05",
    }])
    p_b["creator"]["creator_name"] = "Kênh Review Phim"
    client.post("/api/creator_reup/import_json", json={"json_text": json.dumps(p_a), "file_name": "a.json", "reference_time": "2026-12-07T12:00:00+07:00"})
    client.post("/api/creator_reup/import_json", json={"json_text": json.dumps(p_b), "file_name": "b.json", "reference_time": "2026-12-07T12:00:00+07:00"})
    keys = ["douyin:7691517356645149049", "douyin:7701574755829582437"]
    client.post("/api/creator_reup/videos/rights", json={"video_keys": keys, "rights_status": "approved_for_reup"})

    seen_calls = []
    done_ev = threading.Event()
    lock = threading.Lock()

    def _fake_pipeline(**kwargs):
        cb = kwargs.get("log_cb")
        if cb:
            cb(f"Fake run profile={kwargs.get('profile_slug')} tone={kwargs.get('translation_mode')}", 50, "Running")
        out_rel = f"reup/{kwargs.get('profile_slug')}/clip_{len(seen_calls)}/clip.mp4"
        out_p = final_dir / out_rel
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(b"mp4ok")
        with lock:
            seen_calls.append({
                "source_url": kwargs.get("source_url"),
                "profile_slug": kwargs.get("profile_slug"),
                "voice": kwargs.get("voice"),
                "translation_mode": kwargs.get("translation_mode"),
                "work_dir": kwargs.get("work_dir"),
                "rs": kwargs.get("reup_settings") or {},
            })
            if len(seen_calls) >= 2:
                done_ev.set()
        return {"video_filename": out_rel, "video_path": str(out_p), "title": "Clip OK", "duration_sec": 2.0, "dynamic_mask_tracks": [{"start_sec": 0.5, "end_sec": 1.5}]}

    fake_mod = types.SimpleNamespace(run_reup_pipeline=_fake_pipeline, REUP_WORK_DIR=str(work_root))
    real_load = app_ui.load_mod
    monkeypatch.setattr(app_ui, "load_mod", lambda n, f: fake_mod if n == "reup_pipeline" else real_load(n, f))

    try:
        r_run = client.post("/api/creator_reup/run_selected", json={"video_keys": keys, "profile_slug": "auto"})
        assert r_run.status_code == 200
        jids = r_run.get_json()["reup_studio_job_ids"]
        assert len(jids) == 2
        assert done_ev.wait(timeout=10)
    finally:
        if getattr(app_ui, "_creator_reup_executor", None) is not None:
            app_ui._creator_reup_executor.shutdown(wait=True)
            app_ui._creator_reup_executor = None

    by_url = {c["source_url"]: c for c in seen_calls}
    c_a = by_url["https://www.douyin.com/video/7691517356645149049"]
    c_b = by_url["https://www.douyin.com/video/7701574755829582437"]
    assert c_a["voice"] == "gemini:Puck" and c_a["translation_mode"] == "genz_viet"
    assert c_a["rs"]["subtitle_position_mode"] == "below_video"
    assert c_b["voice"] == "capcut:BV075_streaming" and c_b["translation_mode"] == "review_phim"
    assert c_b["rs"]["subtitle_position_mode"] == "at_old_sub"
    assert c_a["work_dir"] != c_b["work_dir"] and c_a["work_dir"] and c_b["work_dir"]

    # Verify logs were captured onto Reup Studio jobs
    time.sleep(0.1)
    for jid in jids:
        job = reup_studio.get_job(jid, work_root=work_root)
        assert job is not None and len(job.get("logs") or []) >= 2

    # Copy + Reset per-profile API works cleanly
    r_cp = client.post("/api/reup/settings/copy", json={"src_profile_slug": slug_a, "dst_profile_slug": slug_b}).get_json()
    assert r_cp["settings"]["voice"] == "gemini:Puck"
    r_rst = client.delete(f"/api/reup/settings/profile/{slug_b}").get_json()
    assert slug_b not in r_rst["customized_profiles"]

    # HTML renders Live Logs panel & Per-Profile settings UI cleanly
    html = client.get("/").get_data(as_text=True)
    for marker in ("reup-live-logs-panel", "Nhật ký chạy Job (Live Logs)", "Copy Log", "Đang cài đặt cho Profile", "dynamic_sub_only", "mask_ignore_watermarks"):
        assert marker in html, f"Missing UI marker: {marker}"


def test_parallel_run_reup_pipeline_empty_work_dir_creates_distinct_dirs(tmp_path, monkeypatch):
    import reup_pipeline

    work_root = tmp_path / "reup_work"
    monkeypatch.setattr(reup_pipeline, "REUP_WORK_DIR", str(work_root))
    monkeypatch.setattr(reup_pipeline.time, "time", lambda: 1796636293)

    seen_work_dirs = []

    def _fake_download(url, wd, **_kwargs):
        seen_work_dirs.append(wd)
        raise RuntimeError("stop-after-workdir")

    monkeypatch.setattr(reup_pipeline, "download_video_from_url", _fake_download)

    for url in ("https://www.douyin.com/video/7691517356645149049", "https://www.douyin.com/video/7701574755829582437"):
        try:
            reup_pipeline.run_reup_pipeline(source_url=url, work_dir="")
        except RuntimeError as e:
            assert "stop-after-workdir" in str(e)

    assert len(seen_work_dirs) == 2
    assert seen_work_dirs[0] != seen_work_dirs[1]
    assert all("reup_1796636293_" in os.path.basename(w) for w in seen_work_dirs)


def test_reup_ui_logs_in_right_col_and_dedup_filter_reset_and_force_reprocess(tmp_path, monkeypatch):
    import app_ui
    import reup_pipeline
    import reup_settings
    import reup_studio
    import vault_manager
    import video_lifecycle_store as vls
    from test_18_creator_reup_phase1 import _build_douyin_v1_payload, _set_tracker_idle

    app_ui.reset_creator_reup_runtime_for_tests(data_dir=str(tmp_path / "cr_dedup"))
    _set_tracker_idle()

    monkeypatch.setattr(reup_settings, "DEFAULT_REUP_SETTINGS_PATH", tmp_path / "reup_settings.json")
    monkeypatch.setattr(reup_settings, "DEFAULT_PROFILE_SETTINGS_PATH", tmp_path / "reup_profile_settings.json")
    monkeypatch.setattr(vault_manager, "DEFAULT_PROFILES_PATH", tmp_path / "vault_profiles.json")
    monkeypatch.setattr(vault_manager, "_load_db_profiles", lambda: None)
    monkeypatch.setattr(vault_manager, "_save_db_profiles", lambda *_a, **_kw: None)
    monkeypatch.setattr(reup_studio.job_store, "DEFAULT_REUP_WORK_DIR", tmp_path / "reup_work")
    monkeypatch.setattr(app_ui, "FINAL_DIR", str(tmp_path / "final"))
    monkeypatch.setattr(reup_pipeline, "REUP_WORK_DIR", str(tmp_path / "reup_work"))
    monkeypatch.setattr(reup_pipeline, "FINAL_DIR", str(tmp_path / "final"))
    monkeypatch.setattr(vls, "DEFAULT_REGISTRY_PATH", tmp_path / "lifecycle.json")
    monkeypatch.setattr(vls, "_load_db_registry_payload", lambda: None)
    monkeypatch.setattr(vls, "_save_db_registry_payload", lambda *_a, **_kw: None)
    monkeypatch.setattr(app_ui, "_auto_push_rendered_to_drive", lambda *_a, **_kw: None)

    client = app_ui.app.test_client()

    # 1. HTML checks: Live Logs panel sits AFTER 'Biên tập từng câu thoại' inside right col lg:col-span-7 + quick cookie buttons & dedup tabs
    html = client.get("/").get_data(as_text=True)
    pos_right_col = html.index('class="lg:col-span-7 space-y-3"')
    pos_segments = html.index("Biên tập từng câu thoại", pos_right_col)
    pos_logs = html.index("reup-live-logs-panel", pos_right_col)
    assert pos_logs > pos_segments
    for marker in (
        "Mở Chrome lấy lại Cookie Douyin",
        "Mở hộp dán Cookie",
        "Chưa Reup",
        "Trong hàng đợi",
        "Đã Reup",
        "♻️ Reup lại",
    ):
        assert marker in html, f"Missing UI marker: {marker}"

    # 2. Seed 2 approved videos; mark k1 completed -> duplicate_processed
    p = _build_douyin_v1_payload(creator_id="c_test", items=[
        {
            "video_id": "7691517356645149049", "creator_id": "c_test", "creator_name": "Test Animal",
            "video_url": "https://www.douyin.com/video/7691517356645149049", "content_type": "video",
            "title": "Video 1", "likes": 25000, "duration_seconds": 30, "published_at": "2026-12-07 10:00",
        },
        {
            "video_id": "7701574755829582437", "creator_id": "c_test", "creator_name": "Test Animal",
            "video_url": "https://www.douyin.com/video/7701574755829582437", "content_type": "video",
            "title": "Video 2", "likes": 25000, "duration_seconds": 30, "published_at": "2026-12-07 10:05",
        },
    ])
    client.post("/api/creator_reup/import_json", json={"json_text": json.dumps(p), "file_name": "d.json", "reference_time": "2026-12-07T12:00:00+07:00"})
    k1 = "douyin:7691517356645149049"
    k2 = "douyin:7701574755829582437"
    client.post("/api/creator_reup/videos/rights", json={"video_keys": [k1, k2], "rights_status": "approved_for_reup"})

    store = app_ui.get_creator_reup_runtime()["store"]
    jobs_c, blk = store.claim_and_create_reup_jobs([k1], config={"voice": "capcut:BV075_streaming"})
    assert len(jobs_c) == 1 and not blk
    import subprocess
    v1_mp4 = tmp_path / "final" / "reup" / "x" / "v1.mp4"
    v1_mp4.parent.mkdir(parents=True, exist_ok=True)
    ff_exe = reup_pipeline.get_ffmpeg_exe()
    subprocess.run(
        [ff_exe, "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=10", "-t", "0.3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(v1_mp4)],
        check=True,
        capture_output=True,
    )
    store.update_reup_job_status(jobs_c[0]["job_id"], status="completed", output_filename="reup/x/v1.mp4", output_path=str(v1_mp4))

    # Query dedup_status=new excludes k1; dedup_status=duplicate_processed shows only k1; summary counts match
    r_new = client.get("/api/creator_reup/videos?dedup_status=new").get_json()
    assert [v["video_key"] for v in r_new["videos"]] == [k2]
    assert r_new["summary"]["new_count"] == 1
    assert r_new["summary"]["processed_count"] == 1
    r_proc = client.get("/api/creator_reup/videos?dedup_status=duplicate_processed").get_json()
    assert [v["video_key"] for v in r_proc["videos"]] == [k1]

    # Running with force_reprocess=True supersedes old completed job & queues k1 cleanly without UNIQUE error
    done_ev = threading.Event()

    def _fake_reup(**kwargs):
        out_p = tmp_path / "final" / "reup" / "default" / "reup_v1" / "reup_v1.mp4"
        out_p.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(v1_mp4, out_p)
        done_ev.set()
        return {"video_filename": "reup/default/reup_v1/reup_v1.mp4", "video_path": str(out_p), "title": "Reup 1"}

    fake_mod = types.SimpleNamespace(run_reup_pipeline=_fake_reup, REUP_WORK_DIR=str(tmp_path / "reup_work"))
    real_load = app_ui.load_mod
    monkeypatch.setattr(app_ui, "load_mod", lambda n, f: fake_mod if n == "reup_pipeline" else real_load(n, f))

    try:
        r_force = client.post("/api/creator_reup/run_selected", json={"video_keys": [k1], "force_reprocess": True})
        assert r_force.status_code == 200 and r_force.get_json()["ok"] is True
        assert done_ev.wait(timeout=8)
    finally:
        if getattr(app_ui, "_creator_reup_executor", None) is not None:
            app_ui._creator_reup_executor.shutdown(wait=True)
            app_ui._creator_reup_executor = None

    # After completion k1 is duplicate_processed again; POST /api/creator_reup/videos/reset_dedup resets back to new
    r_rst = client.post("/api/creator_reup/videos/reset_dedup", json={"video_keys": [k1]}).get_json()
    assert r_rst["ok"] is True and k1 in r_rst["reset_keys"]
    assert r_rst["summary"]["new_count"] == 2 and r_rst["summary"]["processed_count"] == 0


def test_dummy_cookie_detection_fast_fail_and_supabase_hydrate_protection(tmp_path, monkeypatch):
    import reup_pipeline
    from creator_reup import playwright_media_downloader as pmd

    is_bad, msg = reup_pipeline.is_placeholder_cookie_pairs(
        [("ttwid", "abc123"), ("sessionid", "xyz999"), ("odin_tt", "ok")],
        platform="douyin",
    )
    assert is_bad is True and ("abc123" in msg or "ngắn" in msg)

    is_ok, _ = reup_pipeline.is_placeholder_cookie_pairs(
        [("ttwid", "1%7CrealLookingDouyinTokenValue1234567890"), ("sessionid", "real_session_token_987654")],
        platform="douyin",
    )
    assert is_ok is False

    cookie_main = tmp_path / "reup_cookies.txt"
    monkeypatch.setattr(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", str(cookie_main))
    monkeypatch.setattr(reup_pipeline, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(reup_pipeline, "_allow_supabase_cookie_sync", lambda: False)
    reup_pipeline.save_manual_cookies("ttwid=abc123; sessionid=xyz999; odin_tt=ok", target_url="https://www.douyin.com/", platform_source="douyin")

    st = reup_pipeline.get_manual_cookies_status()
    assert st["has_cookies"] is True
    assert st["has_invalid_cookies"] is True
    assert st["platforms"]["douyin"]["is_valid_auth"] is False

    # download_douyin_with_playwright fast-fails WITHOUT calling playwright_factory when placeholder cookies detected
    called_pw = []
    import pytest
    with pytest.raises(RuntimeError, match="Cookie Douyin không hợp lệ"):
        pmd.download_douyin_with_playwright(
            "https://www.douyin.com/video/7691517356645149049",
            str(tmp_path / "dl"),
            cookies_file=str(tmp_path / "reup_cookies_douyin.txt"),
            playwright_factory=lambda: called_pw.append(True),
        )
    assert called_pw == []

    # _hydrate_cookies_from_supabase refuses dummy Supabase rows on non-mock runtime
    import supabase_store
    dummy_netscape = "# Netscape HTTP Cookie File\n.douyin.com\tTRUE\t/\tTRUE\t1799168966\tttwid\tabc123\n"
    monkeypatch.setattr(reup_pipeline, "_allow_supabase_cookie_sync", lambda: True)
    monkeypatch.setattr(reup_pipeline, "_is_mock_supabase_in_test", lambda: False)
    monkeypatch.setattr(supabase_store, "is_configured", lambda: True)
    monkeypatch.setattr(supabase_store, "list_platform_cookies", lambda: [{"platform": "douyin", "netscape_text": dummy_netscape}])
    hyd_dir = tmp_path / "hyd"
    hyd_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", str(hyd_dir / "reup_cookies.txt"))
    assert reup_pipeline._hydrate_cookies_from_supabase() is False
    assert not (hyd_dir / "reup_cookies_douyin.txt").exists()


def test_autopub_proxy_runtime_override_precedence(monkeypatch):
    import autopub_proxy

    monkeypatch.setenv("AUTOPUB_API_URL", "https://old-env.example.com/api")
    try:
        autopub_proxy.set_runtime_api_base("https://appvideomine-production.up.railway.app")
        assert autopub_proxy.autopub_api_base() == "https://appvideomine-production.up.railway.app/api"
    finally:
        autopub_proxy.set_runtime_api_base("")


def test_page_display_name_and_all_plus_four_platform_filters():
    import subprocess
    from pathlib import Path
    import app_ui

    root_dir = Path(__file__).resolve().parents[1]
    html = app_ui.app.test_client().get("/").get_data(as_text=True)
    web_html = (root_dir / "web" / "index.html").read_text(encoding="utf-8")
    mixin_js = (root_dir / "web" / "autopub_mixin.js").read_text(encoding="utf-8")

    # Never fall back to raw UUID (`acc.displayName || acc.username || acc.id`) ignoring `acc.accountName`
    assert "acc.displayName || acc.username || acc.id" not in html
    assert "acc.displayName || acc.username || acc.id" not in web_html

    for marker in (
        "apAccountDisplayName",
        "reupTargetPlatformFilter",
        "apFilteredAccountsByPlatform",
        "apAccountCountByPlatform",
        "apToggleAllPlatforms",
        "selectAllFilteredReupPages",
        "clearFilteredReupPages",
        "Tất cả",
        "FACEBOOK",
        "THREADS",
        "TIKTOK",
        "YOUTUBE",
    ):
        assert marker in html, f"Missing UI marker in Flask HTML: {marker}"
        assert marker in web_html, f"Missing UI marker in web/index.html: {marker}"

    for js_marker in ("apAccountDisplayName", "apFilteredAccountsByPlatform", "apAccountCountByPlatform", "apToggleAllPlatforms"):
        assert js_marker in mixin_js, f"Missing helper in web/autopub_mixin.js: {js_marker}"

    # Verify JS runtime behavior via Node.js
    node_script = r"""
global.window = global;
global.localStorage = { getItem: () => '', setItem: () => {} };
require('./web/autopub_mixin.js');
const m = window.AutopubMixin.methods;
const ctx = {
  autopub: {
    accounts: [
      { id: 'd24d2c1d-6cdd-49a1-896e-5be424869cc9', platform: 'FACEBOOK', accountName: 'Page Động Vật Việt' },
      { id: '8cabb3c0-8a7e-4841-adcf-0e44b156f26e', platform: 'THREADS', accountName: '@dongvat_threads' },
      { id: '99999999-1111-2222-3333-444444444444', platform: 'TIKTOK', accountName: '@dongvat_tiktok' },
      { id: 'a37159e0-7bd4-46ba-9807-c74f69ab027c', platform: 'YOUTUBE', accountName: 'Kênh Khám Phá YT' }
    ]
  },
  apAccountDisplayName: m.apAccountDisplayName,
  apFilteredAccountsByPlatform: m.apFilteredAccountsByPlatform,
  apAccountCountByPlatform: m.apAccountCountByPlatform,
  apPlatformMeta: (p) => ({ FACEBOOK: { short: 'FB' }, THREADS: { short: 'TH' }, TIKTOK: { short: 'TT' }, YOUTUBE: { short: 'YT' } }[p] || { short: p })
};
if (m.apAccountDisplayName({ id: 'uuid-1', accountName: 'Trang Review Phim', platform: 'FACEBOOK' }) !== 'Trang Review Phim') {
  throw new Error('Display name mismatch');
}
if (m.apFilteredAccountsByPlatform.call(ctx, 'ALL').length !== 4) throw new Error('ALL count mismatch');
if (m.apFilteredAccountsByPlatform.call(ctx, 'FACEBOOK').length !== 1) throw new Error('FB count mismatch');
if (m.apFilteredAccountsByPlatform.call(ctx, 'THREADS').length !== 1) throw new Error('TH count mismatch');
if (m.apFilteredAccountsByPlatform.call(ctx, 'TIKTOK').length !== 1) throw new Error('TT count mismatch');
if (m.apFilteredAccountsByPlatform.call(ctx, 'YOUTUBE').length !== 1) throw new Error('YT count mismatch');
console.log('NODE_AUTOPUB_FILTER_OK');
"""
    proc = subprocess.run(["node", "-e", node_script], cwd=str(root_dir), capture_output=True, text=True, check=True)
    assert "NODE_AUTOPUB_FILTER_OK" in proc.stdout


