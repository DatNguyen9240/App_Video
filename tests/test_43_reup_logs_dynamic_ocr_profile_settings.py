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
