from __future__ import annotations

import json
import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "src"))

import app_ui  # noqa: E402
from market_intelligence.storage import MarketIntelligenceStore  # noqa: E402
from threads_content_factory import (  # noqa: E402
    ThreadsContentStore,
    analyze_crawled_trends,
    compute_text_uniqueness,
    detect_ai_cliches,
    generate_threads_posts,
    load_threads_market_candidates,
    reset_default_store_for_tests,
    rewrite_threads_post,
)


@pytest.fixture
def isolated_factory_env(tmp_path, monkeypatch):
    db_path = tmp_path / "threads_content_test.db"
    media_dir = tmp_path / "threads_content_media"

    monkeypatch.setenv("THREADS_CONTENT_DB_PATH", str(db_path))
    monkeypatch.setenv("THREADS_CONTENT_MEDIA_DIR", str(media_dir))
    reset_default_store_for_tests()

    mstore = MarketIntelligenceStore(data_dir=str(tmp_path / "market_intel_dir"))
    # Seed 2 realistic crawled Threads posts into isolated MarketIntelligenceStore
    mstore._conn.execute(
        """
        INSERT INTO market_items (
            id, dedup_key, platform, post_id, author_handle, author_name,
            title, text_content, url, likes_count, comments_count, views_count,
            reposts_count, trend_tier, metrics_json, extra_meta_json, raw_payload_json,
            first_seen_at, last_seen_at, updated_at
        ) VALUES (?, ?, 'threads', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'very_hot', '{}', ?, '{}', '2026-12-08T00:00:00Z', '2026-12-08T00:00:00Z', '2026-12-08T00:00:00Z')
        """,
        (
            "th_src_1",
            "threads:p1",
            "p1",
            "minh_vanphong",
            "Minh Văn Phòng",
            "Deadline cuối năm",
            "Tháng 12 công ty nào cũng hô hào KPI nhưng máy in thì hết mực từ thứ Hai rồi mấy bà ơi.",
            "https://www.threads.net/@minh_vanphong/post/p1",
            2400,
            185,
            42000,
            60,
            json.dumps(
                {
                    "analysis": {
                        "viral_mechanism": "Đánh trúng nỗi khổ văn phòng cuối năm theo giọng hài hước tự trào",
                        "content_format": "observation",
                    },
                    "comments_top": [{"username": "linh", "text": "Công ty tui còn hỏng điều hòa giữa mùa nóng"}],
                },
                ensure_ascii=False,
            ),
        ),
    )
    mstore._conn.execute(
        """
        INSERT INTO market_items (
            id, dedup_key, platform, post_id, author_handle, author_name,
            title, text_content, url, likes_count, comments_count, views_count,
            reposts_count, trend_tier, metrics_json, extra_meta_json, raw_payload_json,
            first_seen_at, last_seen_at, updated_at
        ) VALUES (?, ?, 'threads', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'hot', '{}', ?, '{}', '2026-12-08T01:00:00Z', '2026-12-08T01:00:00Z', '2026-12-08T01:00:00Z')
        """,
        (
            "th_src_2",
            "threads:p2",
            "p2",
            "genz_tech_notes",
            "Tech Notes",
            "Dùng AI lọc mail",
            "Từ ngày nhờ AI tóm tắt 50 email buổi sáng trong 30 giây, tôi đỡ trầm cảm mỗi sáng thứ Hai hẳn.",
            "https://www.threads.net/@genz_tech_notes/post/p2",
            1500,
            92,
            28000,
            45,
            json.dumps({"analysis": {"viral_mechanism": "Chia sẻ workflow thực tế tiết kiệm thời gian"}}, ensure_ascii=False),
        ),
    )
    mstore._conn.commit()
    monkeypatch.setattr(app_ui, "_resolve_threads_market_store", lambda: mstore)

    try:
        yield {
            "db_path": db_path,
            "media_dir": media_dir,
            "market_store": mstore,
        }
    finally:
        reset_default_store_for_tests()
        try:
            mstore._conn.close()
        except Exception:
            pass


def test_store_personas_and_style_example_learning(tmp_path):
    store = ThreadsContentStore(db_path=tmp_path / "store.db")
    try:
        personas = store.list_personas()
        assert len(personas) >= 4
        assert any(p["id"] == "genz_relatable" for p in personas)

        d1 = store.create_draft(
            {
                "persona_id": "genz_relatable",
                "content": "Lương chưa về mà giỏ hàng đã đầy, đúng là sống bằng niềm tin.",
                "topic": "Tài chính cuối tháng",
                "source_item_ids": ["th_src_1"],
            }
        )
        assert d1["status"] == "draft"
        assert d1["use_as_style_example"] is False

        # Approving automatically flags draft for future AI voice calibration
        approved = store.set_draft_status(d1["id"], "approved", human_feedback="Giọng tự nhiên ok")
        assert approved is not None
        assert approved["status"] == "approved"
        assert approved["use_as_style_example"] is True

        # Moving an approved draft to published retains its style example flag
        published = store.set_draft_status(d1["id"], "published")
        assert published is not None
        assert published["use_as_style_example"] is True

        examples = store.get_approved_style_examples(persona_id="genz_relatable")
        assert len(examples) == 1
        assert examples[0]["id"] == d1["id"]
        assert "th_src_1" in store.list_used_market_item_ids()
    finally:
        store.close()


def test_uniqueness_score_and_cliche_detector():
    source_text = "Tháng 12 công ty nào cũng hô hào KPI nhưng máy in thì hết mực từ thứ Hai rồi mấy bà ơi."
    unique_post = "Mỗi lần sếp bảo cố gắng nốt tuần này cho xong quý, tôi lại nhìn cốc cà phê nguội ngắt trên bàn rồi tự cười nhẹ."
    copied_post = "Tháng 12 công ty nào cũng hô hào KPI nhưng máy in thì hết mực từ thứ Hai rồi mấy bạn ơi."

    assert compute_text_uniqueness(unique_post, [source_text]) >= 85.0
    assert compute_text_uniqueness(copied_post, [source_text]) < 40.0

    flags = detect_ai_cliches("1/ Hôm nay mình xin chia sẻ câu chuyện này. Đừng quên follow nhé!")
    assert any("Hôm nay mình xin chia sẻ" in f for f in flags)
    assert any("follow" in f.lower() for f in flags)
    assert any("reply" in f.lower() for f in flags)


def test_ai_engine_analyze_generate_with_style_examples_and_rewrite(isolated_factory_env):
    store = ThreadsContentStore(db_path=isolated_factory_env["db_path"])
    try:
        # Seed 1 approved post to verify prompt receives style calibration examples
        ex = store.create_draft(
            {
                "persona_id": "genz_relatable",
                "content": "Tưởng đi làm văn phòng nhàn hạ ai dè ngồi họp online hết nửa thanh xuân.",
                "status": "approved",
            }
        )
        assert ex["use_as_style_example"] is True

        cand = load_threads_market_candidates(market_store=isolated_factory_env["market_store"])
        assert cand["total"] == 2

        captured_prompts = []

        def fake_analyze_llm(system_prompt, user_prompt, temperature):
            captured_prompts.append(user_prompt)
            return json.dumps(
                {
                    "trends": [
                        {
                            "topic": "Áp lực cuối năm và chuyện văn phòng",
                            "hot_signal": "Bài về KPI cuối năm nhận 2.4k tim",
                            "why_viral": "Đánh trúng tâm lý dân văn phòng mệt mỏi",
                            "content_angle": "Kể khoảnh khắc nhận ra đồng nghiệp còn thức khuya nhắn tin cùng mình",
                            "suggested_formats": ["confession", "observation"],
                            "audience_hook": "11 giờ đêm vẫn thấy nick sếp sáng đèn...",
                            "keywords": ["deadline", "cuối năm"],
                            "niche": "công sở",
                            "source_item_ids": ["th_src_1"],
                        }
                    ]
                },
                ensure_ascii=False,
            )

        trends = analyze_crawled_trends(cand["items"], niche="công sở", count=1, llm_fn=fake_analyze_llm)
        assert len(trends) == 1
        saved_trends = store.save_trend_analyses(trends)

        def fake_generate_llm(system_prompt, user_prompt, temperature):
            captured_prompts.append(user_prompt)
            assert "Tưởng đi làm văn phòng nhàn hạ" in user_prompt
            return json.dumps(
                {
                    "posts": [
                        {
                            "topic": "Đêm muộn vẫn mở laptop",
                            "angle": "Khoảnh khắc tắt đèn mà đầu vẫn nghĩ slide sáng mai",
                            "content_format": "confession",
                            "content": "[1/2] Hôm qua gập máy lúc 11 rưỡi đêm tưởng xong việc rồi, ai dè nằm xuống lại nhớ quên gửi file cho chị kế toán. Sợ thật sự.",
                            "hashtags": [],
                            "ai_notes": "Tự nhiên, không self-reply sau khi lọc prefix",
                        },
                        {
                            "topic": "Mẹo giữ bình tĩnh đầu tuần",
                            "angle": "Tách 3 việc nhỏ thay vì nhìn cả núi việc",
                            "content_format": "tip_list",
                            "content": "Sáng thứ Hai đừng mở inbox vội, pha ly nước xong chốt 2 việc nhẹ nhất trước cho đầu nó tỉnh đã.",
                            "hashtags": [],
                            "ai_notes": "Ngắn gọn dễ đọc",
                        },
                    ]
                },
                ensure_ascii=False,
            )

        drafts = generate_threads_posts(
            store,
            trend_brief=saved_trends[0],
            source_items=cand["items"],
            persona_id="genz_relatable",
            count=2,
            llm_fn=fake_generate_llm,
        )
        assert len(drafts) == 2
        assert all(d["char_count"] <= 500 for d in drafts)
        assert not drafts[0]["content"].startswith("[1/2]")
        assert drafts[0]["uniqueness_score"] > 70.0

        rewritten = rewrite_threads_post(
            store,
            drafts[1],
            mode="shorter",
            reference_texts=[it["text_content"] for it in cand["items"]],
            llm_fn=lambda s, u, t: json.dumps(
                {
                    "content": "Sáng thứ Hai cứ từ từ pha nước đã, đừng vội mở inbox làm gì cho tụt mood.",
                    "angle": "Siêu ngắn",
                    "ai_notes": "Rút gọn",
                },
                ensure_ascii=False,
            ),
        )
        assert rewritten["char_count"] < drafts[1]["char_count"]
        assert rewritten["status"] == "draft"
    finally:
        store.close()


def test_flask_threads_content_factory_api_and_publish(isolated_factory_env, monkeypatch):
    import real_image_search  # type: ignore
    import requests as http_requests
    import threads_content_factory.ai_engine as ai_mod

    monkeypatch.setattr(ai_mod, "call_gemini_text", lambda sys_p, usr_p, temp=0.8: json.dumps(
        {
            "trends": [
                {
                    "topic": "AI giảm tải sáng thứ Hai",
                    "hot_signal": "1.5k likes trên Threads",
                    "why_viral": "Ai cũng ngán dọn inbox",
                    "content_angle": "Góc nhìn người lười viết mail chuyển sang dùng prompt ngắn",
                    "suggested_formats": ["tip_list"],
                    "audience_hook": "Từ hồi bớt viết mail màu mè...",
                    "keywords": ["AI", "email"],
                    "niche": "tech",
                    "source_item_ids": ["th_src_2"],
                }
            ],
            "posts": [
                {
                    "topic": "Bớt màu mè khi nhắn việc",
                    "angle": "Thực chiến văn phòng",
                    "content_format": "tip_list",
                    "content": "Từ hồi nhờ AI lọc mấy cái mail dài ngoằng, sáng thứ Hai của mình bớt ngộp hẳn ra.",
                    "hashtags": [],
                    "ai_notes": "Tự nhiên",
                }
            ],
        },
        ensure_ascii=False,
    ))

    client = app_ui.app.test_client()

    # 1. Sources endpoint reads crawled Threads & flags used items
    res_src = client.get("/api/threads_content/sources")
    assert res_src.status_code == 200
    d_src = res_src.get_json()
    assert d_src["ok"] is True
    assert len(d_src["items"]) == 2

    # 2. Analyze crawled trends
    res_an = client.post("/api/threads_content/analyze", json={"source_ids": ["th_src_2"], "niche": "tech", "count": 1})
    assert res_an.status_code == 200
    trends = res_an.get_json()["trends"]
    assert len(trends) == 1

    # 3. Generate standalone Threads draft
    res_gen = client.post(
        "/api/threads_content/generate",
        json={"trend_id": trends[0]["id"], "persona_id": "genz_tech_ai", "count": 1},
    )
    assert res_gen.status_code == 200
    drafts = res_gen.get_json()["drafts"]
    assert len(drafts) == 1
    draft_id = drafts[0]["id"]

    # 4. Enforce <= 500 char limit cleanly
    res_long = client.put(f"/api/threads_content/drafts/{draft_id}", json={"content": "a" * 505})
    assert res_long.status_code == 400

    # 5. Approve draft & check style example count increments
    res_ok = client.put(
        f"/api/threads_content/drafts/{draft_id}",
        json={"status": "approved", "human_feedback": "Ổn áp"},
    )
    assert res_ok.status_code == 200
    assert res_ok.get_json()["draft"]["use_as_style_example"] is True

    # 6. Upload image & suggest image routes work cleanly on local media dir
    res_up = client.post(
        f"/api/threads_content/drafts/{draft_id}/upload_image",
        data={"file": (BytesIO(b"\xff\xd8\xff\xe0dummyjpg"), "photo.jpg")},
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 200
    up_draft = res_up.get_json()["draft"]
    assert up_draft["media_url"].startswith("/api/threads_content/media/")
    assert Path(up_draft["media_local_path"]).exists()

    # Serve uploaded media safely
    res_media = client.get(up_draft["media_url"])
    assert res_media.status_code == 200

    # Suggest real image mock
    fake_real_img = isolated_factory_env["media_dir"] / f"{draft_id}_real.jpg"
    fake_real_img.write_bytes(b"\xff\xd8\xff\xe0realimgbytes")
    monkeypatch.setattr(real_image_search, "search_and_download_real_image", lambda q, output_path=None, **kw: str(fake_real_img))
    res_sug = client.post(f"/api/threads_content/drafts/{draft_id}/suggest_image", json={"topic": "desk"})
    assert res_sug.status_code == 200

    # Create second text-only draft to test Auto-Drip + Publish Now
    res_d2 = client.post(
        "/api/threads_content/drafts",
        json={"persona_id": "genz_relatable", "content": "Tối nay uống trà sữa ít đường cho đỡ áy náy.", "status": "approved"},
    )
    assert res_d2.status_code == 200
    draft2_id = res_d2.get_json()["draft"]["id"]

    # 7. Publish mock hitting /media/upload and /contents
    posted_calls = []

    def fake_post(url, headers=None, json=None, files=None, timeout=30):
        resp = MagicMock()
        resp.headers = {"Content-Type": "application/json"}
        if url.endswith("/media/upload"):
            file_tuple = (files or {}).get("file")
            posted_calls.append(("upload", url, file_tuple))
            resp.status_code = 201
            resp.json.return_value = {"id": "media_uuid_123", "url": "https://cdn.example.com/media_uuid_123.jpg"}
            return resp
        if url.endswith("/contents"):
            posted_calls.append(("contents", json))
            resp.status_code = 201
            resp.json.return_value = {"id": f"content_{len(posted_calls)}"}
            return resp
        resp.status_code = 404
        resp.json.return_value = {"message": "Not found"}
        return resp

    monkeypatch.setattr(http_requests, "post", fake_post)

    # Immediate text-only publish on draft2_id -> enters 'publishing' until AutoPub worker confirms PUBLISHED
    res_pub_now = client.post(
        "/api/threads_content/drafts/publish",
        headers={"Authorization": "Bearer jwt_tok_123", "x-user-id": "usr_1"},
        json={"draft_ids": [draft2_id], "account_ids": ["acc_th_1"], "mode": "now"},
    )
    assert res_pub_now.status_code == 200
    d_pub = res_pub_now.get_json()
    assert d_pub["published_count"] == 1
    assert d_pub["results"][0]["status"] == "publishing"
    assert any(item[0] == "contents" and item[1]["targetPlatforms"] == ["THREADS"] and item[1]["publishImmediately"] is True and item[1]["mediaIds"] == [] for item in posted_calls)

    # Sync status transitions 'publishing' -> 'published' with externalPostUrl
    def fake_get_sync_published(url, headers=None, timeout=15):
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {
            "id": "content_1",
            "status": "PUBLISHED",
            "publishingTasks": [
                {
                    "platform": "THREADS",
                    "status": "PUBLISHED",
                    "externalPostUrl": "https://www.threads.net/@demo/post/999",
                    "publishedAt": "2026-12-08T04:31:00Z",
                }
            ],
        }
        return r

    monkeypatch.setattr(http_requests, "get", fake_get_sync_published)
    res_sync = client.post("/api/threads_content/drafts/sync_status", json={"draft_ids": [draft2_id]})
    assert res_sync.status_code == 200
    d_sync = res_sync.get_json()
    assert d_sync["synced_count"] == 1
    assert d_sync["has_pending"] is False
    dr2_after = client.get(f"/api/threads_content/drafts/{draft2_id}").get_json()["draft"]
    assert dr2_after["status"] == "published"
    assert dr2_after["published_url"] == "https://www.threads.net/@demo/post/999"

    # Auto-Drip publish on draft_id (has image -> should upload image with explicit image/jpeg MIME first)
    posted_calls.clear()
    res_pub_drip = client.post(
        "/api/threads_content/drafts/publish",
        json={
            "draft_ids": [draft_id],
            "account_ids": ["acc_th_1"],
            "mode": "drip",
            "scheduled_at": "2026-12-10T09:00:00Z",
            "drip_interval_minutes": 60,
            "jitter_minutes": 5,
        },
    )
    assert res_pub_drip.status_code == 200
    d_drip = res_pub_drip.get_json()
    assert d_drip["published_count"] == 1
    upload_item = next(item for item in posted_calls if item[0] == "upload")
    assert len(upload_item[2]) == 3 and upload_item[2][2] == "image/jpeg"
    content_call = next(item[1] for item in posted_calls if item[0] == "contents")
    assert content_call["mediaIds"] == ["media_uuid_123"]
    assert content_call["publishImmediately"] is False
    assert "scheduledAt" in content_call


def test_threads_publish_image_fail_loudly_and_gdrive_fallback(isolated_factory_env, monkeypatch):
    import gdrive_uploader  # type: ignore
    import requests as http_requests

    client = app_ui.app.test_client()
    res_dr = client.post(
        "/api/threads_content/drafts",
        json={"persona_id": "genz_relatable", "content": "Bài có ảnh đính kèm không được phép rớt ảnh.", "status": "approved"},
    )
    assert res_dr.status_code == 200
    draft_id = res_dr.get_json()["draft"]["id"]

    res_up = client.post(
        f"/api/threads_content/drafts/{draft_id}/upload_image",
        data={"file": (BytesIO(b"\xff\xd8\xff\xe0jpegbody"), "meal.jpg")},
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 200

    # Case A: /media/upload rejects & Drive unavailable -> must fail loudly and NOT call /contents
    posted = []

    def fake_get_no_drive(url, headers=None, timeout=15):
        r = MagicMock()
        r.status_code = 400
        r.json.return_value = {"message": "Google Drive not connected"}
        return r

    def fake_post_upload_fail(url, headers=None, json=None, files=None, timeout=30):
        posted.append(url)
        r = MagicMock()
        r.headers = {"Content-Type": "application/json"}
        r.status_code = 400
        r.json.return_value = {"message": "Unsupported media MIME type"}
        return r

    monkeypatch.setattr(http_requests, "get", fake_get_no_drive)
    monkeypatch.setattr(http_requests, "post", fake_post_upload_fail)

    res_fail = client.post(
        "/api/threads_content/drafts/publish",
        json={"draft_ids": [draft_id], "account_ids": ["acc_th_1"], "mode": "now"},
    )
    d_fail = res_fail.get_json()
    assert d_fail["published_count"] == 0
    assert d_fail["failed_count"] == 1
    assert not any(u.endswith("/contents") for u in posted)
    dr_after = client.get(f"/api/threads_content/drafts/{draft_id}").get_json()["draft"]
    assert dr_after["status"] == "failed"

    # Case B: /media/upload returns relative /uploads/... URL and Drive is connected -> uses Drive mediaId
    posted_contents = []

    def fake_get_with_drive(url, headers=None, timeout=15):
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"accessToken": "drive_tok_1", "folderId": "fld_1"}
        return r

    monkeypatch.setattr(
        gdrive_uploader,
        "resumable_upload_to_drive",
        lambda path, tok, **kw: {"id": "drive_file_88", "name": "meal.jpg"},
    )

    def fake_post_rel_url(url, headers=None, json=None, files=None, timeout=30):
        r = MagicMock()
        r.headers = {"Content-Type": "application/json"}
        if url.endswith("/media/upload"):
            r.status_code = 201
            r.json.return_value = {"id": "local_media_1", "url": "/uploads/media/meal.jpg"}
            return r
        if url.endswith("/media/register-gdrive"):
            r.status_code = 201
            r.json.return_value = {"id": "gdrive_media_99"}
            return r
        if url.endswith("/contents"):
            posted_contents.append(json)
            r.status_code = 201
            r.json.return_value = {"id": "content_drive_ok"}
            return r
        r.status_code = 404
        return r

    monkeypatch.setattr(http_requests, "get", fake_get_with_drive)
    monkeypatch.setattr(http_requests, "post", fake_post_rel_url)

    res_drive_ok = client.post(
        "/api/threads_content/drafts/publish",
        json={"draft_ids": [draft_id], "account_ids": ["acc_th_1"], "mode": "now"},
    )
    assert res_drive_ok.status_code == 200
    assert res_drive_ok.get_json()["published_count"] == 1
    assert posted_contents[0]["mediaIds"] == ["gdrive_media_99"]

    # Sync status transitions 'publishing' -> 'failed' when worker reports FAILED
    def fake_get_sync_failed(url, headers=None, timeout=15):
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {
            "id": "content_drive_ok",
            "status": "FAILED",
            "publishingTasks": [
                {
                    "platform": "THREADS",
                    "status": "FAILED",
                    "errorMessage": "Threads API publishing error: Media fetch timeout",
                }
            ],
            "mediaItems": [{"url": "https://appvideomine-production.up.railway.app/api/media/public/tok"}],
        }
        return r

    monkeypatch.setattr(http_requests, "get", fake_get_sync_failed)
    res_sync_fail = client.post("/api/threads_content/drafts/sync_status", json={"draft_ids": [draft_id]})
    assert res_sync_fail.status_code == 200
    dr_failed = client.get(f"/api/threads_content/drafts/{draft_id}").get_json()["draft"]
    assert dr_failed["status"] == "failed"
    assert "Media fetch timeout" in dr_failed["error_message"]

    # Case C: remote HTTPS api_base returns relative /uploads/... URL and Drive is unavailable -> fails fast
    import autopub_proxy  # type: ignore

    monkeypatch.setattr(autopub_proxy, "autopub_api_base", lambda: "https://railway.example.com/api")
    posted_case_c = []
    monkeypatch.setattr(http_requests, "get", fake_get_no_drive)

    def fake_post_case_c(url, headers=None, json=None, files=None, timeout=30):
        posted_case_c.append(url)
        r = MagicMock()
        r.headers = {"Content-Type": "application/json"}
        if url.endswith("/media/upload"):
            r.status_code = 201
            r.json.return_value = {"id": "local_rel_only", "url": "/uploads/media/meal.jpg"}
            return r
        r.status_code = 201
        r.json.return_value = {"id": "should_not_happen"}
        return r

    monkeypatch.setattr(http_requests, "post", fake_post_case_c)
    res_non_https = client.post(
        "/api/threads_content/drafts/publish",
        json={"draft_ids": [draft_id], "account_ids": ["acc_th_1"], "mode": "now"},
    )
    d_non_https = res_non_https.get_json()
    assert d_non_https["published_count"] == 0
    assert d_non_https["failed_count"] == 1
    assert not any(u.endswith("/contents") for u in posted_case_c)


def test_ui_markers_and_text_only_autopub_mixin_behavior():
    html_src = (ROOT_DIR / "app_ui.py").read_text(encoding="utf-8")
    assert "currentTab === 'threads_writer'" in html_src
    assert "Viết &amp; Đăng Bài Threads" in html_src
    assert "sendSingleMarketItemToWriter" in html_src
    assert "sendSelectedThreadsToWriter" in html_src
    assert "reply_to_id" not in html_src  # Strictly NO self-reply option

    # Node.js verification of static/js/autopub_mixin.js apSubmitPost() text-only guard
    mixin_path = (ROOT_DIR / "static" / "js" / "autopub_mixin.js").as_posix()
    node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('{mixin_path}', 'utf8');
const sandbox = {{ window: {{}}, console, localStorage: {{ getItem: () => '', setItem: () => {{}} }} }};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const mixin = sandbox.window.AutopubMixin;

async function run() {{
  let fetches = [];
  let notes = [];
  const ctx = {{
    ...mixin.methods,
    notify: (msg, kind) => notes.push({{ msg, kind }}),
    apFetch: async (path, opts) => {{ fetches.push({{ path, body: JSON.parse(opts.body) }}); return {{ id: 'ok' }}; }},
    switchAutopubSubtab: async () => {{}},
    autopub: {{
      accounts: [
        {{ id: 'th1', platform: 'THREADS' }},
        {{ id: 'yt1', platform: 'YOUTUBE' }}
      ],
      createForm: {{
        importingFileName: '',
        uploadedMedia: [],
        selectedPlatforms: ['THREADS'],
        selectedAccountIds: ['th1'],
        title: 'Test Threads',
        caption: 'Bài viết text-only không cần video vẫn đăng ngon lành.',
        description: '',
        hashtags: '',
        syncDescriptionWithCaption: true,
        scheduledAt: '',
        submitting: false
      }}
    }}
  }};
  Object.defineProperty(ctx, 'apValidCreateMedia', {{
    get: mixin.computed.apValidCreateMedia
  }});

  await ctx.apSubmitPost('publish');
  if (fetches.length !== 1) throw new Error('Expected Threads text-only post to submit cleanly');
  if (JSON.stringify(fetches[0].body.mediaIds) !== '[]') throw new Error('Expected empty mediaIds');

  // Switch to YouTube without media -> must block cleanly
  fetches = [];
  notes = [];
  ctx.autopub.createForm.selectedPlatforms = ['YOUTUBE'];
  ctx.autopub.createForm.selectedAccountIds = ['yt1'];
  await ctx.apSubmitPost('publish');
  if (fetches.length !== 0 || !notes.some(n => n.kind === 'error')) {{
    throw new Error('Expected YouTube without media to be blocked');
  }}
  console.log('AUTOPUB_TEXT_ONLY_OK');
}}
run().catch(e => {{ console.error(e); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node failed: {proc.stdout}\n{proc.stderr}"
    assert "AUTOPUB_TEXT_ONLY_OK" in proc.stdout
