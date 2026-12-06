import hashlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_src_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, str(SRC_DIR / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_threads_unified_v2_normalizes_comment_media_and_exclusions():
    from market_intelligence import crawl_strategy, normalizer

    assert crawl_strategy.THREADS_QUALITY_POLICY_SPEC["min_top_comments"] == 6
    assert crawl_strategy.THREADS_QUALITY_POLICY_SPEC["include_comment_images"] is True

    raw = {
        "post_id": "th_v2_cmt_01",
        "url": "https://www.threads.com/@tester/post/ABC123",
        "author_handle": "@tester",
        "text_content": "Ai giải thích hộ mình cái ảnh dưới comment với",
        "likes_count": 2400,
        "comments_count": 88,
        "views_count": 65000,
        "media": [
            {"type": "photo", "url": "https://cdn.example.com/post_img.jpg", "width": 1080, "height": 1350},
            {"type": "video", "url": "https://cdn.example.com/post_vid.mp4"},
        ],
        "comments_top": [
            {
                "username": "cmt_photo_user",
                "text": "Đây ảnh chụp màn hình rõ luôn nè",
                "likes_count": 320,
                "media": [
                    {"type": "photo", "url": "https://cdn.example.com/cmt_1.jpg", "width": 800, "height": 600},
                    {"type": "video", "url": "https://cdn.example.com/cmt_skip.mp4"},
                ],
            },
            {
                "username": "cmt_text_only",
                "text": "Quá chuẩn luôn khỏi bàn",
                "likes_count": 120,
            },
        ],
        "comments_summary": {
            "total_fetched": 6,
            "comment_media": [{"comment_index": 0, "url": "https://cdn.example.com/cmt_1.jpg"}],
        },
        "exclusions": {"min_top_comments": 6, "include_comment_images": True},
    }

    raw["platform"] = "threads"
    norm = normalizer.normalize_record(raw, envelope={"platform": "threads", "run_id": "run_v2"})
    extra = norm["extra_meta"]
    if isinstance(extra, str):
        extra = json.loads(extra)
    cmts = extra["comments_top"]
    assert len(cmts) == 2
    assert len(cmts[0]["media"]) == 1
    assert cmts[0]["media"][0]["type"] == "photo"
    assert cmts[0]["media"][0]["url"] == "https://cdn.example.com/cmt_1.jpg"
    assert extra["comment_media_count"] == 1
    assert extra["comments_summary"]["total_fetched"] == 6
    assert extra["exclusions"]["min_top_comments"] == 6


def test_pipeline_renders_comment_real_media_before_reaction_meme(tmp_path, monkeypatch):
    from PIL import Image

    c_mod = _load_src_module("content_t38", "01_content.py")
    pipe_mod = _load_src_module("pipeline_t38", "05_pipeline.py")

    cards_dir = tmp_path / "cards"
    audio_dir = tmp_path / "audio"
    cards_dir.mkdir()
    audio_dir.mkdir()

    post_png = cards_dir / "post.png"
    cmt1_png = cards_dir / "comment_1.png"
    Image.new("RGB", (900, 420), "white").save(post_png)
    Image.new("RGB", (900, 300), "white").save(cmt1_png)

    cmt_photo_local = tmp_path / "cmt_photo.jpg"
    Image.new("RGB", (640, 480), "blue").save(cmt_photo_local)

    post_mp3 = audio_dir / "post.mp3"
    cmt1_mp3 = audio_dir / "comment_1.mp3"
    post_mp3.write_bytes(b"ID3")
    cmt1_mp3.write_bytes(b"ID3")

    post_obj = c_mod.Post(
        username="author",
        content="Bài viết test ảnh comment",
        comments=[
            c_mod.Comment(
                username="cmt_user",
                reply_to="author",
                content="Ảnh minh họa nè",
                likes="50",
                media=[
                    {"type": "photo", "url": "https://cdn.example.com/cmt_photo.jpg", "selected": True},
                    {"type": "photo", "url": "https://cdn.example.com/unselected.jpg", "selected": False},
                ],
            )
        ],
    )
    timing = {
        "post": {"path": str(post_mp3), "duration_ms": 2500},
        "comments": [{"path": str(cmt1_mp3), "duration_ms": 2200, "text": "Ảnh minh họa nè", "emotion": "funny"}],
    }

    monkeypatch.setattr(pipe_mod.tts_mod, "generate_silence_mp3", lambda dur, out_p: Path(out_p).write_bytes(b"SIL"))
    monkeypatch.setattr("meme_sound_manager.pick_memes_for_script_ai", lambda *a, **k: {})
    monkeypatch.setattr(
        "meme_sound_manager.pick_meme_with_audio",
        lambda *a, **k: {
            "id": "m1",
            "path": str(cmt_photo_local),
            "visual_path": str(cmt_photo_local),
            "visual_type": "image",
            "audio_path": "",
            "duration_sec": 1.6,
            "has_audio": False,
        },
    )
    monkeypatch.setattr(
        "market_intelligence.market_media_cache.ensure_media_image_local",
        lambda m: str(cmt_photo_local),
    )

    timeline, audio_seq, overlay_sfx, total_dur, meme_events = pipe_mod._build_threads_split_meme_timeline(
        post_obj, timing, cards_dir=str(cards_dir), audio_dir=str(audio_dir)
    )

    cmt_media_items = [item for item in timeline if item.get("type") == "comment_real_media"]
    assert len(cmt_media_items) == 1
    assert cmt_media_items[0]["image"] == str(cmt_photo_local)

    cmt_memes = [
        item for item in timeline
        if item.get("type") == "threads_split_meme_clip" and item.get("start", 0) >= cmt_media_items[0]["start"]
    ]
    assert cmt_memes
    assert cmt_media_items[0]["end"] <= cmt_memes[-1]["start"] + 0.05


def test_video_lifecycle_store_states_and_3_layer_dedup(tmp_path):
    import video_lifecycle_store as vls

    reg_path = tmp_path / "video_lifecycle_registry.json"

    rec = vls.upsert_lifecycle_record(
        {
            "source_post_id": "threads_999",
            "post_url": "https://www.threads.com/@demo/post/XYZ?utm_source=ig",
            "title": "Câu chuyện văn phòng hài hước",
            "text": "Hôm nay sếp kêu tăng ca nhưng cả phòng tắt đèn về sớm",
            "author": "@demo",
            "status": "editing",
            "video_type": "threads_meme",
        },
        registry_path=reg_path,
        sync_db=False,
    )
    assert rec["status"] == "editing"
    assert rec["content_hash"]

    rec = vls.upsert_lifecycle_record(
        {
            "file_name": "20261206_vanphong/video.mp4",
            "source_post_id": "threads_999",
            "status": "ready_on_drive",
            "drive_file_id": "gd_123",
            "drive_url": "https://drive.google.com/file/d/gd_123/view",
            "local_deleted": True,
        },
        registry_path=reg_path,
        sync_db=False,
    )
    assert rec["status"] == "ready_on_drive"
    assert rec["local_deleted"] is True

    # Must NOT downgrade back to crawled when re-crawled!
    rec_after_recrawl = vls.upsert_lifecycle_record(
        {"source_post_id": "threads_999", "status": "crawled"},
        registry_path=reg_path,
        sync_db=False,
    )
    assert rec_after_recrawl["status"] == "ready_on_drive"

    # Sync from AutoPub contents populates published platform URLs
    vls.sync_from_autopub_contents(
        [
            {
                "id": "ct_1",
                "status": "PUBLISHED",
                "title": "Câu chuyện văn phòng hài hước",
                "mediaItems": [{"fileName": "20261206_vanphong/video.mp4", "storageKey": "gdrive:u1:gd_123"}],
                "publishingTasks": [
                    {
                        "id": "t1",
                        "platform": "FACEBOOK",
                        "status": "PUBLISHED",
                        "externalPostUrl": "https://facebook.com/reel/111",
                    },
                    {
                        "id": "t2",
                        "platform": "YOUTUBE",
                        "status": "PUBLISHED",
                        "externalPostUrl": "https://youtube.com/shorts/222",
                    },
                ],
            }
        ],
        registry_path=reg_path,
        sync_db=False,
    )

    # Layer 1/2/3 dedup works even after Drive MP4 deleted!
    vls.upsert_lifecycle_record(
        {"source_post_id": "threads_999", "drive_deleted": True, "status": "archived"},
        registry_path=reg_path,
        sync_db=False,
    )

    # Different URL & missing post_id -> still caught by normalized text SHA-256 content_hash!
    dup = vls.find_duplicate_match(
        post_url="https://www.threads.com/@other/post/NEW_URL",
        title="  CÂU CHUYỆN VĂN PHÒNG HÀI HƯỚC ",
        text="Hôm nay sếp kêu tăng ca nhưng cả phòng tắt đèn về sớm   ",
        author="demo",
        registry_path=reg_path,
        sync_db=False,
    )
    assert dup is not None
    assert dup["status"] == "archived"
    assert dup["platforms"]["facebook"]["url"] == "https://facebook.com/reel/111"
    assert dup["platforms"]["youtube"]["url"] == "https://youtube.com/shorts/222"


def test_flask_lifecycle_api_endpoints(tmp_path, monkeypatch):
    import app_ui
    import video_lifecycle_store as vls

    reg_path = tmp_path / "lifecycle.json"
    monkeypatch.setattr(vls, "DEFAULT_REGISTRY_PATH", reg_path)
    monkeypatch.setattr(vls, "_load_db_registry_payload", lambda: None)
    monkeypatch.setattr(vls, "_save_db_registry_payload", lambda *a, **k: None)

    client = app_ui.app.test_client()
    resp = client.post(
        "/api/videos/lifecycle/update",
        json={
            "source_post_id": "api_post_1",
            "title": "Test API Lifecycle",
            "video_type": "threads_meme",
            "status": "rendered",
            "file_name": "test_out/video.mp4",
        },
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert data["item"]["status"] == "rendered"

    lst_resp = client.get("/api/videos/lifecycle?missing_platform=tiktok")
    assert lst_resp.status_code == 200
    lst_data = lst_resp.get_json()
    assert lst_data["success"] is True
    assert any(x["file_name"] == "test_out/video.mp4" for x in lst_data["items"])
