"""Tests for Threads Studio sample-style `threads_split_meme` layout and Meme+Audio Registry."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for p in (str(SRC_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import meme_sound_manager
bg_mod = __import__("04_bg_audio")
pipe_mod = __import__("05_pipeline")


def test_meme_sound_manager_catalog_and_mp4_priority(tmp_path):
    # Existing bundled catalog has paired GIF + MP3 items
    catalog = meme_sound_manager.list_memes_with_audio()
    assert len(catalog) >= 15
    bruh = next((m for m in catalog if m["id"] == "bruh"), None)
    assert bruh is not None
    assert bruh["has_audio"] is True
    assert bruh["audio_path"].endswith("bruh.mp3")

    # Custom memes_video/*.mp4 directory takes native video+audio entries
    mv_dir = tmp_path / "memes_video"
    mv_dir.mkdir()
    (mv_dir / "oggy_reaction.mp4").write_bytes(b"mp4")
    custom = meme_sound_manager.list_memes_with_audio(memes_dir=tmp_path / "empty", memes_video_dir=mv_dir)
    assert len(custom) == 1
    assert custom[0]["is_video"] is True
    assert custom[0]["has_audio"] is True
    assert custom[0]["audio_path"].endswith("oggy_reaction.mp4")


def test_threads_split_meme_timeline_attaches_meme_and_sfx():
    post = SimpleNamespace(
        content="Hôm qua chạy xe gặp chuyện dở khóc dở cười mọi người ạ.",
        comments=[
            SimpleNamespace(content="Nghe mà tức giùm luôn á!", emotion="shock"),
            SimpleNamespace(content="Haha quá đỉnh luôn bạn ơi.", emotion="funny"),
        ],
    )
    timing = {
        "post": {"path": "post.mp3", "duration_ms": 4000},
        "comments": [
            {"path": "c1.mp3", "duration_ms": 2500, "emotion": "shock", "text": "Nghe mà tức giùm"},
            {"path": "c2.mp3", "duration_ms": 2200, "emotion": "funny", "text": "Haha quá đỉnh"},
        ],
    }

    timeline, audio_seq, overlay_sfx, total_dur, _ = pipe_mod.build_timeline_with_emotional_pacing(
        post, timing, layout_preset="threads_split_meme", bg_mode="wireframe_grid"
    )
    meme_layers = [it for it in timeline if it.get("type") == "threads_split_meme_clip"]
    assert len(meme_layers) == 3
    assert all(it["width"] == 950 and it["height"] == 534 for it in meme_layers)
    assert len(overlay_sfx) == 3
    assert all(os.path.exists(s["path"]) for s in overlay_sfx)
    assert len(audio_seq) == 3
    assert total_dur > 8.0


def test_wireframe_grid_background_loop_generates_valid_mp4():
    loop_path = bg_mod.ensure_wireframe_grid_loop()
    assert os.path.exists(loop_path)
    assert os.path.getsize(loop_path) > 1000
    assert os.path.basename(loop_path) != "wireframe_grid_base.mp4"

