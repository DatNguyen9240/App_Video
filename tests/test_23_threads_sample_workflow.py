import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def test_normalizer_preserves_crawled_avatars():
    from market_intelligence.normalizer import normalize_threads_comments, normalize_record

    item = {
        "platform": "threads",
        "post_id": "p_123",
        "author_handle": "@kidowcun",
        "author_avatar_url": "https://scontent.cdninstagram.com/v/author.jpg",
        "text_content": "Hôm qua chạy shopee food gặp chuyện lạ",
        "url": "https://www.threads.net/@kidowcun/post/p_123",
        "comments_top": [
            {
                "rank": 1,
                "comment_id": "c_1",
                "username": "user_one",
                "avatar_url": "https://scontent.cdninstagram.com/v/c1.jpg",
                "text": "Quá dữ luôn",
                "likes_count": 50,
            },
            {
                "rank": 2,
                "comment_id": "c_2",
                "username": "user_two",
                "profile_pic_url": "https://scontent.cdninstagram.com/v/c2.jpg",
                "text": "Nghe sợ thật",
                "likes_count": 20,
            },
        ],
    }
    _crawl, cmts = normalize_threads_comments(item)
    assert len(cmts) == 2
    assert cmts[0]["avatar_url"] == "https://scontent.cdninstagram.com/v/c1.jpg"
    assert cmts[1]["avatar_url"] == "https://scontent.cdninstagram.com/v/c2.jpg"

    norm = normalize_record(item, envelope={"file_name": "test.json"})
    assert norm["extra_meta"]["author_avatar_url"] == "https://scontent.cdninstagram.com/v/author.jpg"


def test_threads_split_meme_timeline_rotates_multi_memes(tmp_path):
    p05 = importlib.import_module("05_pipeline")

    post_png = tmp_path / "post.png"
    post_png.write_bytes(b"png")
    post_mp3 = tmp_path / "post.mp3"
    post_mp3.write_bytes(b"mp3")
    cmt_mp3 = tmp_path / "cmt1.mp3"
    cmt_mp3.write_bytes(b"mp3")

    old_cards = p05.CARDS_DIR
    p05.CARDS_DIR = str(tmp_path)
    try:
        post_obj = SimpleNamespace(
            content="Câu chuyện rất dài cần nhiều meme nối tiếp nhau",
            meme_file="",
            comments=[SimpleNamespace(meme_file="", emotion="funny", text="Quá đỉnh")],
        )
        timing = {
            "post": {"path": str(post_mp3), "duration_ms": 24000},
            "comments": [
                {"path": str(cmt_mp3), "duration_ms": 5000, "emotion": "funny", "text": "Quá đỉnh"}
            ],
        }
        timeline, audio_seq, overlay_sfx, total_dur, _arc = p05._build_threads_split_meme_timeline(post_obj, timing)
        meme_clips = [t for t in timeline if t.get("type") == "threads_split_meme_clip"]
        assert len(meme_clips) >= 4
        assert total_dur >= 28.0
        assert len(audio_seq) == 3
        assert "_pre_silence_1.mp3" in audio_seq[1]
        assert len(overlay_sfx) >= 1
    finally:
        p05.CARDS_DIR = old_cards


def test_ui_and_css_reference_updates():
    import app_ui

    css_txt = (ROOT / "static" / "css" / "dashboard_theme.css").read_text(encoding="utf-8")
    assert "max-width: none;" in css_txt
    assert "overflow-x: hidden;" in css_txt

    html = app_ui.app.test_client().get("/").get_data(as_text=True)
    assert "SẢN XUẤT HÀNG LOẠT" not in html
    assert "Batch Mode" not in html
    assert "previewCardIndex" in html
    assert "loadReupCookieStatus(true)" in html
    assert "createdCloudflareCredential" in html
    assert "cloudflareCreatedCredential" not in html
