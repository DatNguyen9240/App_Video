import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def test_clean_for_tts_strips_urls_blocks_and_normalizes_teencode():
    tts_mod = importlib.import_module("03_tts")

    raw = "▓t khi mua ly freeze https://s.shopee.vn/60TcvheGBw =))) cty ko trả lương đúng hạn đc"
    cleaned = tts_mod.clean_for_tts(raw)
    assert "http" not in cleaned.lower()
    assert "shopee.vn" not in cleaned.lower()
    assert "▓" not in cleaned
    assert "=)))" not in cleaned
    assert "công ty" in cleaned
    assert "không" in cleaned
    assert "được" in cleaned


def test_emoji_only_text_produces_silence_mp3_without_crash(tmp_path):
    tts_mod = importlib.import_module("03_tts")

    out_mp3 = tmp_path / "comment_2.mp3"
    res = tts_mod.text_to_speech("😭😭😭", str(out_mp3), voice="capcut:BV074_streaming")
    assert res == str(out_mp3)
    assert out_mp3.exists() and out_mp3.stat().st_size > 500
    dur = tts_mod.get_mp3_duration_ms(str(out_mp3))
    assert 1200 <= dur <= 2200


def test_split_tts_chunks_handles_long_comments_and_concats(tmp_path, monkeypatch):
    tts_mod = importlib.import_module("03_tts")
    from pydub import AudioSegment

    long_txt = (
        "Từng là nhân viên cửa hàng tiện lợi nên hiểu rất rõ cảnh tăng ca không lương, "
        "hàng về trăm kiện mỗi ngày, kiểm kê liên tục đến khuya, lại còn bị trừ tiền "
        "khi sản phẩm hết hạn hoặc dán nhầm tem giá vào cuối tuần. "
        "Nhiều bạn mới vào làm cứ nghĩ nhẹ nhàng nhưng thực tế áp lực doanh số và báo cáo hình ảnh rất nặng."
    )
    chunks = tts_mod._split_tts_chunks(long_txt, max_chars=140)
    assert len(chunks) >= 2
    assert all(len(c) <= 140 for c in chunks)

    calls = []

    def fake_single(chunk_txt, out_path, **kwargs):
        calls.append(chunk_txt)
        AudioSegment.silent(duration=350).export(out_path, format="mp3")
        return True

    monkeypatch.setattr(tts_mod, "_synthesize_single_chunk", fake_single)
    # Force chunking via _split_tts_chunks with default 260 on >280 char string
    out_mp3 = tmp_path / "long_cmt.mp3"
    tts_mod.text_to_speech(long_txt, str(out_mp3), voice="capcut:BV075_streaming")
    assert len(calls) >= 2
    assert out_mp3.exists() and out_mp3.stat().st_size > 500


def test_legacy_voice_skips_omnivoice_and_uses_capcut_fallback(tmp_path, monkeypatch):
    tts_mod = importlib.import_module("03_tts")
    import tts_providers
    from pydub import AudioSegment

    monkeypatch.delenv("ENABLE_OMNIVOICE", raising=False)

    def fail_omni(*args, **kwargs):
        raise AssertionError("OmniVoice should not be called by default for legacy voices")

    def fake_capcut(text, output_path, **kwargs):
        AudioSegment.silent(duration=400).export(output_path, format="mp3")
        return True

    monkeypatch.setattr(tts_mod, "synthesize_omnivoice", fail_omni)
    monkeypatch.setattr(tts_providers, "synthesize_capcut_tts", fake_capcut)

    out_mp3 = tmp_path / "legacy.mp3"
    tts_mod.text_to_speech("Chào bạn nhé", str(out_mp3), voice="nam_hai")
    assert out_mp3.exists() and out_mp3.stat().st_size > 500


def test_reup_tts_handles_emoji_segment_safely(tmp_path, monkeypatch):
    import reup_pipeline
    import tts_providers
    from pydub import AudioSegment

    def fake_capcut(text, output_path, **kwargs):
        AudioSegment.silent(duration=500).export(output_path, format="mp3")
        return True

    monkeypatch.setattr(tts_providers, "synthesize_capcut_tts", fake_capcut)

    segs = [
        {"start_ms": 0, "end_ms": 1500, "vi_text": "😭😭😭"},
        {"start_ms": 1600, "end_ms": 3000, "vi_text": "Câu thoại bình thường"},
    ]
    out = reup_pipeline.synthesize_reup_tts(segs, str(tmp_path), voice="capcut:BV075_streaming")
    assert len(out) == 2
    assert all(Path(s["tts_path"]).exists() for s in out)
