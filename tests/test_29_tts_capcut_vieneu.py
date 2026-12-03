"""Tests for CapCut TTS, VieNeu-TTS, Edge-TTS providers and 03_tts/reup_pipeline routing."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for p in (str(SRC_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import tts_providers
tts_mod = __import__("03_tts")
import reup_pipeline


def test_capcut_rate_and_voice_helpers():
    assert tts_providers.parse_capcut_rate("+15%") == "1.15"
    assert tts_providers.parse_capcut_rate("-20%") == "0.80"
    assert tts_providers.parse_capcut_rate("+0%") == "1.00"
    assert tts_providers.parse_capcut_rate("200%") == "2.00"
    assert tts_providers.clean_capcut_voice_id("capcut:BV074_streaming") == "BV074_streaming"
    assert tts_providers.clean_capcut_voice_id("") == "BV075_streaming"


def test_resolve_vieneu_ref_audio_finds_bundled_refs():
    hoat = tts_providers._resolve_vieneu_ref_audio("vieneu:hoat_ngon")
    thanh = tts_providers._resolve_vieneu_ref_audio("vieneu:thanh_nien")
    assert hoat is not None and hoat.endswith("hoat_ngon_ref.wav")
    assert thanh is not None and thanh.endswith("thanh_nien_tu_tin_ref.wav")
    assert tts_providers._resolve_vieneu_ref_audio("vieneu:default") is None


def test_text_to_speech_capcut_fallback_to_edge(tmp_path, monkeypatch):
    out_mp3 = tmp_path / "capcut_fb.mp3"
    calls = []

    def fake_capcut(*args, **kwargs):
        calls.append("capcut")
        return False

    def fake_edge(text, output_path, **kwargs):
        calls.append("edge")
        Path(output_path).write_bytes(b"MP3DATA" * 300)
        return True

    monkeypatch.setattr(tts_providers, "synthesize_capcut_tts", fake_capcut)
    monkeypatch.setattr(tts_providers, "synthesize_vieneu_tts", lambda *a, **kw: False)
    monkeypatch.setattr(tts_providers, "synthesize_edge_tts", fake_edge)

    res = tts_mod.text_to_speech("Xin chao test", str(out_mp3), voice="capcut:BV075_streaming", rate="+15%")
    assert res == str(out_mp3)
    assert out_mp3.exists()
    assert calls == ["capcut", "edge"]


def test_text_to_speech_legacy_voice_falls_back_to_capcut(tmp_path, monkeypatch):
    out_mp3 = tmp_path / "legacy_fb.mp3"
    seen = {}

    monkeypatch.setattr(tts_mod, "synthesize_omnivoice", lambda *a, **kw: False)

    def fake_capcut(text, output_path, **kwargs):
        seen["voice"] = kwargs.get("voice")
        Path(output_path).write_bytes(b"MP3DATA" * 300)
        return True

    monkeypatch.setattr(tts_providers, "synthesize_capcut_tts", fake_capcut)

    res = tts_mod.text_to_speech("Xin chao", str(out_mp3), voice="nam_hai", rate="+15%")
    assert res == str(out_mp3)
    assert seen["voice"] == "capcut:BV075_streaming"


def test_synthesize_vieneu_tts_with_mock_engine(tmp_path, monkeypatch):
    out_mp3 = tmp_path / "vieneu_mock.mp3"
    seen = {}

    class _FakeVieneu:
        def infer(self, text, **kwargs):
            seen["text"] = text
            seen["ref_audio"] = kwargs.get("ref_audio")
            return [0.0] * 100

        def save(self, audio, wav_path):
            Path(wav_path).write_bytes(b"RIFF" + b"\x00" * 1024)

    monkeypatch.setattr(
        tts_providers.subprocess,
        "run",
        lambda cmd, **kw: (Path(cmd[-1]).write_bytes(b"MP3" * 400), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
    )
    ok = tts_providers.synthesize_vieneu_tts(
        "Xin chao VieNeu",
        str(out_mp3),
        voice="vieneu:hoat_ngon",
        standardize_fn=lambda p, **kw: Path(p).exists(),
        engine_factory=lambda: _FakeVieneu(),
    )
    assert ok is True
    assert seen["ref_audio"].endswith("hoat_ngon_ref.wav")
    assert not Path(f"{out_mp3}.vieneu.wav").exists()


def test_synthesize_reup_tts_parallel_preserves_order(tmp_path, monkeypatch):
    work_dir = tmp_path / "reup_tts_parallel"
    work_dir.mkdir(parents=True, exist_ok=True)
    segments = [
        {"start_ms": 0, "vi_text": "Cau thu nhat", "original_text": "1"},
        {"start_ms": 500, "vi_text": "Cau thu hai", "original_text": "2"},
        {"start_ms": 1000, "vi_text": "Cau thu ba", "original_text": "3"},
    ]

    monkeypatch.setattr(
        tts_mod,
        "text_to_speech",
        lambda text, output_path, **kw: (Path(output_path).write_bytes(b"MP3" * 300), output_path)[1],
    )
    monkeypatch.setattr(
        reup_pipeline,
        "_load_audio_via_ffmpeg",
        lambda mp3_p, wav_p: (Path(wav_p).write_bytes(b"WAV" * 300), [0] * 1200)[1],
    )

    enriched = reup_pipeline.synthesize_reup_tts(segments, str(work_dir), voice="capcut:BV075_streaming")
    assert [e["id"] for e in enriched] == [1, 2, 3]
    assert [e["vi_text"] for e in enriched] == ["Cau thu nhat", "Cau thu hai", "Cau thu ba"]
    assert enriched[1]["start_ms"] >= enriched[0]["end_ms"] + 150
