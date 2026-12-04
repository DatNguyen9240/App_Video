import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / rel_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_unified_tts_voices_api_and_ui():
    import app_ui

    tp_mod = _load("tts_providers_test", "src/tts_providers.py")
    all_voices = tp_mod.get_all_tts_voices()
    ids = {v["id"] for v in all_voices}
    # All 10 CapCut voices + VieNeu voices must be present
    for cv in tp_mod.CAPCUT_VI_VOICES:
        assert cv["id"] in ids
    assert "vieneu:default" in ids
    assert "vieneu:thanh_nien" in ids
    assert "vieneu:hoat_ngon" in ids

    client = app_ui.app.test_client()
    resp = client.get("/api/tts/voices")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["success"] is True
    assert len(payload["voices"]) == len(all_voices)

    # All voice selects in app_ui.py should bind to ttsVoices
    html = app_ui.HTML_TEMPLATE
    assert html.count("v in ttsVoices") >= 7
    assert 'v-if="settings.layout_preset === \'sandwich\'"' in html
    assert 'value="sandwich_puzzle"' not in html


def test_director_config_uses_capcut_casting_and_no_hardcoded_comment_voice():
    import app_ui

    cfg = json.loads((ROOT / "config" / "director_config.json").read_text(encoding="utf-8"))
    roles = cfg["voice_casting"]["roles"]
    assert roles["author"]["voice"].startswith("capcut:")
    for i in range(1, 9):
        assert roles[f"commenter_{i}"]["voice"].startswith("capcut:")
    # Different roles should have varied voices (not all BV074_streaming)
    cmt_voices = {roles[f"commenter_{i}"]["voice"] for i in range(1, 9)}
    assert len(cmt_voices) >= 4

    html = app_ui.HTML_TEMPLATE
    assert "const voiceCmt = 'capcut:BV074_streaming'" not in html
    assert "resolveCastingVoice" in html
    assert "applyVoiceCastingToComments" in html


def test_post_speech_meme_appears_after_tts_with_reaction_pause(tmp_path):
    p_mod = _load("pipeline_meme_loop_test", "src/05_pipeline.py")
    c_dir = tmp_path / "cards"
    a_dir = tmp_path / "audio"
    c_dir.mkdir()
    a_dir.mkdir()

    post_mp3 = str(a_dir / "post.mp3")
    cmt_mp3 = str(a_dir / "comment_1.mp3")
    p_mod.tts_mod.generate_silence_mp3(2.5, post_mp3)
    p_mod.tts_mod.generate_silence_mp3(12.0, cmt_mp3)

    post_obj = SimpleNamespace(
        content="Bài viết ngắn",
        comments=[SimpleNamespace(content="Comment siêu dài 12 giây nè", emotion="funny", meme_file="")],
        meme_file="",
    )
    timing = {
        "post": {"path": post_mp3, "duration_ms": 2500},
        "comments": [{"path": cmt_mp3, "duration_ms": 12000, "emotion": "funny", "text": "Comment siêu dài 12 giây nè"}],
    }
    timeline, audio_seq, overlay_sfx, total_dur, _ = p_mod._build_threads_split_meme_timeline(
        post_obj, timing, cards_dir=str(c_dir), audio_dir=str(a_dir)
    )
    meme_clips = [t for t in timeline if t.get("type") == "threads_split_meme_clip"]
    # Exactly 1 post-speech meme for post + 1 post-speech meme for comment_1
    assert len(meme_clips) == 2
    post_meme, cmt_meme = meme_clips[0], meme_clips[1]
    assert round(post_meme["start"], 2) == 2.5
    assert 1.5 <= round(post_meme["end"] - post_meme["start"], 2) <= 3.5
    # Comment meme must start AFTER post_total + pre_silence + 12.0s comment speech
    assert cmt_meme["start"] >= post_meme["end"] + 12.0
    assert 1.5 <= round(cmt_meme["end"] - cmt_meme["start"], 2) <= 3.5
    assert any("_meme_pause_cmt_1.mp3" in p for p in audio_seq)
    assert all(ov.get("loop") is False for ov in overlay_sfx if ov.get("is_meme"))


def test_bg_audio_loops_short_meme_audio_with_stream_loop(tmp_path):
    bg_mod = _load("bg_audio_loop_test", "src/04_bg_audio.py")
    p_mod = _load("pipeline_tts_helper", "src/05_pipeline.py")

    voice_mp3 = str(tmp_path / "voice.mp3")
    short_meme_mp3 = str(tmp_path / "meme.mp3")
    out_mp3 = str(tmp_path / "mixed.mp3")
    p_mod.tts_mod.generate_silence_mp3(8.0, voice_mp3)
    p_mod.tts_mod.generate_silence_mp3(1.5, short_meme_mp3)

    res = bg_mod.build_mixed_audio_with_sfx(
        [voice_mp3],
        out_mp3,
        bg_music_path=None,
        overlay_sfx=[{"file": short_meme_mp3, "time": 0.2, "vol": 0.3, "max_dur": 7.5, "loop": True, "is_meme": True}],
        bg_volume=0.0,
    )
    assert os.path.exists(res)
    assert os.path.getsize(res) > 1000


def test_app_ui_inline_js_has_valid_syntax():
    import re
    import shutil
    import subprocess
    import app_ui

    node = shutil.which("node")
    if not node:
        return
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", app_ui.HTML_TEMPLATE, re.S)
    for idx, script in enumerate(scripts):
        if not script.strip():
            continue
        res = subprocess.run([node, "--check", "-"], input=script, text=True, capture_output=True)
        assert res.returncode == 0, f"JS syntax error in script #{idx}: {res.stderr}"
