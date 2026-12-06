import importlib.util
import json
import math
import struct
from pathlib import Path
from unittest.mock import MagicMock, patch

import app_ui
import tts_providers

BASE_DIR = Path(__file__).resolve().parents[1]


def _load_bg_audio():
    spec = importlib.util.spec_from_file_location("bg04", BASE_DIR / "src" / "04_bg_audio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_perceptual_meme_gain_curve_is_psychoacoustically_attenuated():
    bg04 = _load_bg_audio()
    assert bg04.compute_perceptual_meme_gain(0.0) == 0.0
    assert bg04.compute_perceptual_meme_gain(0.01) == 0.0

    g15 = bg04.compute_perceptual_meme_gain(0.15)
    g30 = bg04.compute_perceptual_meme_gain(0.30)
    g50 = bg04.compute_perceptual_meme_gain(0.50)
    g100 = bg04.compute_perceptual_meme_gain(1.00)

    assert 0.0 < g15 < g30 < g50 < g100 <= 0.70
    # 30% slider must be significantly quieter than raw linear 0.30 so brickwall memes sit gently behind speech
    assert g30 < 0.12
    assert g50 < 0.25


def test_expanded_tts_voices_include_capcut_24_and_gemini_16():
    voices = tts_providers.get_all_tts_voices()
    assert len(voices) >= 45
    by_engine = {}
    for v in voices:
        by_engine.setdefault(v["engine"], []).append(v["id"])

    assert len(by_engine.get("capcut", [])) >= 24
    assert len(by_engine.get("gemini", [])) >= 16
    assert "capcut:BV560_streaming" in by_engine["capcut"]
    assert "capcut:vi_female_huong" in by_engine["capcut"]
    assert "capcut:multi_female_peiqi_uranus_bigtts" in by_engine["capcut"]
    assert "gemini:Puck" in by_engine["gemini"]
    assert "gemini:Aoede" in by_engine["gemini"]

    client = app_ui.app.test_client()
    res = client.get("/api/tts/voices")
    assert res.status_code == 200
    assert len(res.get_json()["voices"]) >= 45


def test_synthesize_gemini_tts_converts_pcm_to_standardized_mp3(tmp_path):
    out_mp3 = tmp_path / "gemini_test.mp3"
    # Generate 0.4s of 440Hz 16-bit 24kHz PCM sine wave
    n_samples = int(24000 * 0.4)
    pcm = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 24000)))
        for i in range(n_samples)
    )

    fake_part = MagicMock()
    fake_part.inline_data.data = pcm
    fake_cand = MagicMock()
    fake_cand.content.parts = [fake_part]
    fake_resp = MagicMock()
    fake_resp.candidates = [fake_cand]

    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = fake_resp

    with patch("google.genai.Client", return_value=fake_client):
        ok = tts_providers.synthesize_gemini_tts(
            "Xin chào mọi người nha!",
            str(out_mp3),
            voice="gemini:Puck",
            rate="+10%",
            api_keys=["fake-key-123"],
        )

    assert ok is True
    assert out_mp3.is_file() and out_mp3.stat().st_size > 1000


def test_director_config_8_commenters_have_8_distinct_voices():
    cfg = json.loads((BASE_DIR / "config" / "director_config.json").read_text(encoding="utf-8"))
    roles = cfg["voice_casting"]["roles"]
    cmt_voices = [roles[f"commenter_{i}"]["voice"] for i in range(1, 9)]
    assert len(set(cmt_voices)) == 8
