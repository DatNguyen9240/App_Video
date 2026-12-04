import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))


def test_probe_video_metadata_works_without_ffprobe(tmp_path, monkeypatch):
    import meme_drive_sync

    fake_mp4 = tmp_path / "sample.mp4"
    # Valid MP4 ftyp header (>2KB)
    fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 4096)

    def _no_ffprobe(*args, **kwargs):
        raise FileNotFoundError("ffprobe not installed")

    monkeypatch.setattr(meme_drive_sync.subprocess, "run", _no_ffprobe)
    meta = meme_drive_sync.probe_video_metadata(fake_mp4)
    assert meta["is_valid"] is True
    assert meta["has_audio"] is True

    # HTML error page must still be rejected
    bad_html = tmp_path / "bad.mp4"
    bad_html.write_bytes(b"<!doctype html><html><body>Quota exceeded</body></html>" + b" " * 4096)
    bad_meta = meme_drive_sync.probe_video_metadata(bad_html)
    assert bad_meta["is_valid"] is False


def test_thumbnail_middle_has_visual_and_not_blank_navy(tmp_path, monkeypatch):
    import thumbnail_ai
    from PIL import Image

    monkeypatch.setattr(thumbnail_ai, "_get_gemini_keys", lambda: [])
    monkeypatch.setattr(thumbnail_ai, "_generate_pollinations_base_image", lambda vars_d: None)
    out_jpg = tmp_path / "thumb.jpg"
    variables = {
        "headline_top": "CÂY TRE TRUMP ĐỐT",
        "headline_bottom": "CHUYỆN GÌ THẾ NÀY?!",
        "meme_choice": "shock",
    }
    ok = thumbnail_ai.render_styled_fallback_thumbnail(str(out_jpg), variables, video_path=None)
    assert ok is True
    with Image.open(out_jpg) as im:
        assert im.size == (1080, 1920)
        # Center crop must contain pasted meme sticker (not uniform solid color)
        center = im.crop((350, 750, 1040, 1350)).convert("RGB")
        extrema = center.getextrema()
        assert any(hi - lo > 40 for lo, hi in extrema), "Middle of thumbnail must not be blank solid color"


def test_threads_card_redesign_flat_clean_screenshot4(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("card_gen", str(ROOT / "src" / "02_card_gen.py"))
    card_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card_mod)

    post_img = card_mod.render_post_card(
        "kidowcun",
        "Hôm qua t chạy shopee food tầm 12h-1h đêm, gặp chuyện lạ đời...",
        likes=5100,
        theme="light",
        platform="threads",
    )
    cmt_img = card_mod.render_comment_card(
        "nguoi_qua_duong",
        "Đọc mà cạn lời luôn á trời 😭",
        likes=420,
        theme="light",
        platform="threads",
    )
    assert post_img.width == card_mod.CARD_W and post_img.height >= 220
    assert cmt_img.width == card_mod.CARD_W and cmt_img.height >= 210


def test_pre_speech_1s_pause_and_default_meme_vol_30(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("pipeline_mod", str(ROOT / "src" / "05_pipeline.py"))
    p_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(p_mod)

    # Check default meme volume = 30% in reup_settings and app_ui
    import reup_settings
    assert reup_settings.DEFAULT_REUP_SETTINGS["meme_volume"] == 0.30

    import app_ui
    client = app_ui.app.test_client()
    r_set = client.get("/api/settings")
    assert r_set.status_code == 200
    assert r_set.get_json()["meme_volume"] == 30

    # Check 1.0s pre-speech pause in _build_threads_split_meme_timeline
    c_dir = tmp_path / "cards"
    a_dir = tmp_path / "audio"
    c_dir.mkdir()
    a_dir.mkdir()
    post_mp3 = str(a_dir / "post.mp3")
    cmt_mp3 = str(a_dir / "comment_1.mp3")
    p_mod.tts_mod.generate_silence_mp3(2.5, post_mp3)
    p_mod.tts_mod.generate_silence_mp3(2.0, cmt_mp3)

    post_obj = SimpleNamespace(
        content="Sự tích cây tre Trump đốt",
        comments=[SimpleNamespace(content="Ảo ma quá", emotion="funny", meme_file="")],
        meme_file="",
    )
    timing = {
        "post": {"path": post_mp3, "duration_ms": 2500},
        "comments": [{"path": cmt_mp3, "duration_ms": 2000, "emotion": "funny", "text": "Ảo ma quá"}],
    }
    timeline, audio_seq, overlay_sfx, total_dur, _ = p_mod._build_threads_split_meme_timeline(
        post_obj, timing, cards_dir=str(c_dir), audio_dir=str(a_dir)
    )
    # audio_seq includes post.mp3, optional post meme pause, _pre_silence_1.mp3 (1.0s), comment_1.mp3, optional cmt meme pause
    assert any("post.mp3" in p for p in audio_seq)
    assert any("_pre_silence_1.mp3" in p for p in audio_seq)
    assert any("comment_1.mp3" in p for p in audio_seq)
    assert round(total_dur, 2) >= 5.5


def test_threads_parallel_batch_queue_isolated(tmp_path):
    import threads_job_queue

    seen_work_dirs = []

    def fake_runner(job_id, payload, settings, work_dir):
        seen_work_dirs.append(work_dir)
        time.sleep(0.05)
        return str(tmp_path / f"{job_id}.mp4")

    jobs = threads_job_queue.enqueue_jobs(
        [{"content": "Bài A"}, {"content": "Bài B"}],
        settings={"meme_volume": 30},
        max_workers=2,
        runner_fn=fake_runner,
    )
    assert len(jobs) == 2
    deadline = time.time() + 5.0
    while time.time() < deadline:
        cur = {j["job_id"]: j for j in threads_job_queue.list_jobs()}
        if all(cur.get(j["job_id"], {}).get("status") == "done" for j in jobs):
            break
        time.sleep(0.05)

    assert len(seen_work_dirs) == 2
    assert seen_work_dirs[0] != seen_work_dirs[1]
    for j in jobs:
        threads_job_queue.delete_job(j["job_id"])


def test_load_mod_preserves_stateful_module_identity():
    import app_ui
    m1 = app_ui.load_mod("meme_drive_sync", "meme_drive_sync.py")
    m2 = app_ui.load_mod("meme_drive_sync", "meme_drive_sync.py")
    assert m1 is m2
    assert m1._SYNC_STATE is m2._SYNC_STATE
