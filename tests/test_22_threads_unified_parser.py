"""Unified Threads JSON import and Studio source context (anonymized fixture)."""

import json
from pathlib import Path

import app_ui
from market_intelligence.normalizer import normalize_payload
from market_intelligence.storage import MarketIntelligenceStore


FIXTURE = Path(__file__).parent / "fixtures" / "market" / "threads_unified_anonymized.json"


def test_unified_items_keep_caption_and_ranked_top_comments():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    result = normalize_payload(payload, file_name=FIXTURE.name)
    assert len(result["items"]) == 3
    first, failed, empty = result["items"]
    assert first["text_content"] == payload["items"][0]["content_text"]
    assert len(first["extra_meta"]["comments_top"]) == 10
    assert [c["rank"] for c in first["extra_meta"]["comments_top"]] == list(range(1, 11))
    assert first["extra_meta"]["comments_top"][0] == {
        "comment_id": "c1", "username": "tester1", "text": "Ý kiến mẫu 1",
        "likes_count": 1, "replies_count": None, "rank": 1,
        "permalink": "https://www.threads.net/@tester1/post/c1", "created_at_ts": 1795840110,
    }
    assert failed["text_content"] == payload["items"][1]["content_text"]
    assert failed["extra_meta"]["comments_crawl"]["status"] == "failed"
    assert failed["extra_meta"]["comments_top"] == []
    assert empty["text_content"] == payload["items"][2]["content_text"]
    assert "comments_top" not in empty["extra_meta"]


def test_import_and_detail_api_preserve_raw_and_prevent_duplicates(tmp_path, monkeypatch):
    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    raw = FIXTURE.read_bytes()
    first = store.ingest_raw_file("unified-fixture", FIXTURE.name, raw, folder_path="Threads")
    second = store.ingest_raw_file("unified-fixture", FIXTURE.name, raw, folder_path="Threads")
    assert first["parsed"] == 3 and first["inserted"] == 3
    assert second["inserted"] == 0
    items = store.query_items(platform="threads")["items"]
    assert len(items) == 3
    detail = store.get_item_detail(next(item["id"] for item in items if item["post_id"] == "test-post-1"))
    assert detail["raw_payload"]["comments_top"][0]["rank"] == 10
    assert detail["text_content"] == detail["raw_payload"]["content_text"]
    assert len(detail["extra_meta"]["comments_top"]) == 10
    monkeypatch.setattr(app_ui, "get_market_runtime", lambda: {"store": store})
    response = app_ui.app.test_client().get(f"/api/market/items/{detail['id']}")
    assert response.status_code == 200
    assert len(response.json["item"]["extra_meta"]["comments_top"]) == 10
    store.close()


def test_studio_context_separates_caption_and_comments():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    complete, failed, empty = payload["items"]
    for item in payload["items"]:
        item["platform"] = "threads"
    complete["content_text"] = "Bài viết gốc. " + "Nội dung dài. " * 40
    context = app_ui._threads_script_source_context(complete)
    assert context["caption"] == complete["content_text"]
    assert len(context["comments"]) == 10
    prompt = app_ui.ai_mod.build_threads_source_context_prompt(context)
    caption_section, comments_section = prompt.split("TOP BÌNH LUẬN", 1)
    assert complete["content_text"] in caption_section
    assert "Ý kiến mẫu 1" not in caption_section
    assert "Ý kiến mẫu 1" in comments_section
    assert app_ui._threads_script_source_context(failed)["comments"] == []
    assert app_ui._threads_script_source_context(empty)["comments"] == []
    assert app_ui._threads_script_source_context({**complete, "platform": "tiktok"}) is None


def test_legacy_reimport_keeps_existing_comments(tmp_path):
    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    store.ingest_raw_file("unified", "threads_unified_test.json", json.dumps(payload).encode(), folder_path="Threads")
    old = {**payload, "items": [{k: v for k, v in payload["items"][0].items() if k not in ("comments_top", "comments_crawl")}]}
    store.ingest_raw_file("legacy", "threads_legacy_test.json", json.dumps(old).encode(), folder_path="Threads")
    item = next(x for x in store.query_items(platform="threads")["items"] if x["post_id"] == "test-post-1")
    assert len(item["extra_meta"]["comments_top"]) == 10
    store.close()


def test_threads_unified_v33_100_items_views_display_with_unit_and_api_query(tmp_path, monkeypatch):
    from market_intelligence.normalizer import is_valid_v32_views_provenance

    assert is_valid_v32_views_provenance({
        "platform": "threads",
        "views_count": 1000000,
        "views_display": "1.0M views",
        "views_precision": "rounded_display",
        "views_source": "threads_web_browser",
        "views_measured_at": "2026-12-01T06:40:06+07:00",
        "views_evidence_url": "https://www.threads.com/@sample/post/DgWu-YDk_PS",
    }) is True
    assert is_valid_v32_views_provenance({
        "platform": "threads",
        "views_count": 1000,
        "views_display": "many views",
        "views_precision": "rounded_display",
        "views_source": "threads_web_browser",
        "views_measured_at": "2026-12-01T06:40:06+07:00",
        "views_evidence_url": "https://www.threads.com/@sample/post/DgWu-YDk_PS",
    }) is False

    items = []
    for idx in range(100):
        pid = f"DgWuUnified{idx:03d}"
        views_disp = f"{100 + idx}K views" if idx % 2 == 0 else f"{1 + (idx % 5)}.0M views"
        items.append({
            "post_id": pid,
            "post_pk": f"pk_{idx}",
            "post_url": f"https://www.threads.com/@user{idx}/post/{pid}",
            "author_username": f"user{idx}",
            "posted_at": "2026-12-01T05:00:00+07:00",
            "content_text": f"Bài Threads unified mẫu #{idx}",
            "views": 100000 + idx * 1000,
            "likes": 1500 + idx * 10,
            "comments": 20,
            "reposts": 5,
            "shares": 3,
            "views_display": views_disp,
            "views_precision": "rounded_display",
            "views_source": "threads_web_browser",
            "views_measured_at": "2026-12-01T06:40:06+07:00",
            "views_evidence_url": f"https://www.threads.com/@user{idx}/post/{pid}",
            "likes_source": "threads_web+threads_cli",
            "verification_status": "cross_verified_web",
            "classification": "NEW",
            "quality_qualified": True,
            "quality_tier": "very_hot",
            "comments_crawl": {"status": "complete", "returned_count": 2},
            "comments_top": [
                {
                    "comment_id": f"c_{idx}_1",
                    "username": "commenter1",
                    "text": f"Bình luận top 1 của bài {idx}",
                    "likes_count": 50,
                    "rank": 1,
                    "created_at_ts": 1796080000,
                    "permalink": f"https://www.threads.com/@commenter1/post/c_{idx}_1",
                },
            ],
        })

    payload = {
        "run_id": "daily_threads_20261201_0600",
        "request_id": None,
        "platform": "threads",
        "output_format": "threads_unified",
        "contract_version": "3.3",
        "skill_version": "1.2",
        "quality_policy_version": "3.3-hot-only-r2-20261128",
        "counters": {
            "requested_count": 100,
            "scanned_count": 500,
            "new_qualified_count": 100,
            "quality_qualified_count": 100,
        },
        "comments_summary": {"posts_complete": 100, "comments_returned": 100},
        "items": items,
    }

    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    first = store.ingest_raw_file(
        "1cXttxlUNQer7dzqOEce94dtpicKfVQZU",
        "threads_unified_20261201_0600.json",
        raw_bytes,
        folder_path="Threads",
    )
    second = store.ingest_raw_file(
        "1cXttxlUNQer7dzqOEce94dtpicKfVQZU",
        "threads_unified_20261201_0600.json",
        raw_bytes,
        folder_path="Threads",
    )
    assert first["parsed"] == 100
    assert first["inserted"] == 100
    assert second["inserted"] == 0

    monkeypatch.setattr(app_ui, "get_market_runtime", lambda: {"store": store})
    resp = app_ui.app.test_client().get(
        "/api/market/items?platform=threads&run_key=daily_threads_20261201_0600&activity_filter=all&quality_filter=all&hot_only=0&limit=10"
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["total"] == 100
    assert len(body["items"]) == 10
    assert body["items"][0]["extra_meta"]["comments_top"][0]["rank"] == 1
    store.close()

