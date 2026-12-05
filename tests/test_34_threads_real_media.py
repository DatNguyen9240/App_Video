import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def test_crawl_strategy_excludes_video_posts_and_includes_images():
    from market_intelligence.crawl_strategy import THREADS_EXCLUSION_DEFAULTS

    assert THREADS_EXCLUSION_DEFAULTS["exclude_video_posts"] is True
    assert THREADS_EXCLUSION_DEFAULTS["include_post_images"] is True


def test_normalizer_keeps_photo_media_and_strips_video_items():
    from market_intelligence.normalizer import normalize_record

    raw_item = {
        "post_id": "DgeLeKCDm5G",
        "post_url": "https://www.threads.com/@changnguyen.02/post/DgeLeKCDm5G",
        "author_username": "changnguyen.02",
        "content_text": "Công thức lau sàn soi gương được",
        "views": 124000,
        "likes": 2279,
        "comments": 40,
        "media": [
            {
                "index": 1,
                "type": "photo",
                "format": "jpeg",
                "width": 1536,
                "height": 1251,
                "bytes": 139097,
                "sha256": "52a89b222c27c753b23aa10eaeeb4e6601213f06706df7023e41777e2f246173",
                "drive_file_id": "19hwnaFImqvmqAuXtIzYZb7gmJAT0OKxG",
            },
            {
                "index": 2,
                "type": "video",
                "format": "mp4",
                "drive_file_id": "1should_be_stripped",
            },
        ],
        "comments_top": [
            {"comment_id": "c1", "username": "baotram1723", "text": "Hay quá", "likes_count": 20, "rank": 1},
            {"comment_id": "c2", "username": "vid_user", "text": "Video cmt", "media_type": "video", "likes_count": 10, "rank": 2},
        ],
    }
    norm = normalize_record(raw_item, {"platform": "threads", "crawl_mode": "balanced"})
    meta = norm["extra_meta"]
    assert meta["has_photo_media"] is True
    assert meta["photo_count"] == 1
    assert len(meta["media"]) == 1
    assert meta["media"][0]["drive_file_id"] == "19hwnaFImqvmqAuXtIzYZb7gmJAT0OKxG"
    # Video comment should also be filtered out
    assert len(meta["comments_top"]) == 1
    assert meta["comments_top"][0]["username"] == "baotram1723"


def test_real_post_photos_render_before_post_speech_meme(tmp_path):
    from PIL import Image

    p_mod = importlib.import_module("05_pipeline")
    c_dir = tmp_path / "cards"
    a_dir = tmp_path / "audio"
    c_dir.mkdir()
    a_dir.mkdir()

    post_mp3 = str(a_dir / "post.mp3")
    cmt_mp3 = str(a_dir / "comment_1.mp3")
    p_mod.tts_mod.generate_silence_mp3(8.0, post_mp3)
    p_mod.tts_mod.generate_silence_mp3(2.5, cmt_mp3)

    img1 = tmp_path / "photo1.jpg"
    img2 = tmp_path / "photo2.jpg"
    Image.new("RGB", (800, 600), (200, 120, 60)).save(img1, "JPEG")
    Image.new("RGB", (800, 600), (60, 140, 200)).save(img2, "JPEG")

    post_obj = SimpleNamespace(
        content="Carousel 2 ảnh thật",
        comments=[SimpleNamespace(content="Đỉnh thật sự", emotion="funny", meme_file="")],
        meme_file="",
        media=[
            {"index": 1, "type": "photo", "local_path": str(img1), "selected": True},
            {"index": 2, "type": "photo", "local_path": str(img2), "selected": True},
        ],
    )
    timing = {
        "post": {"path": post_mp3, "duration_ms": 8000},
        "comments": [{"path": cmt_mp3, "duration_ms": 2500, "emotion": "funny", "text": "Đỉnh thật sự"}],
    }
    timeline, audio_seq, overlay_sfx, total_dur, _ = p_mod._build_threads_split_meme_timeline(
        post_obj, timing, cards_dir=str(c_dir), audio_dir=str(a_dir)
    )
    photos = [t for t in timeline if t.get("type") == "post_real_media"]
    memes = [t for t in timeline if t.get("type") == "threads_split_meme_clip"]

    assert len(photos) == 2
    assert photos[0]["start"] == 0.0 and photos[0]["end"] == 4.0
    assert photos[1]["start"] == 4.0 and photos[1]["end"] == 8.0
    assert len(memes) >= 1
    # Post meme MUST start at 8.0s AFTER both real photos finish
    assert memes[0]["start"] == 8.0


def test_market_media_endpoint_serves_cached_jpeg(tmp_path):
    import app_ui
    from PIL import Image
    from market_intelligence import market_media_cache

    fake_jpg = tmp_path / "19hwnaFImqvmqAuXtIzYZb7gmJAT0OKxG.jpg"
    Image.new("RGB", (320, 240), (90, 160, 210)).save(fake_jpg, "JPEG")

    client = app_ui.app.test_client()
    with patch.object(market_media_cache, "ensure_media_image_local", return_value=str(fake_jpg)):
        resp = client.get("/api/market/media/19hwnaFImqvmqAuXtIzYZb7gmJAT0OKxG")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
