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


def test_threads_unified_views_display_unit_suffix_run_scope_and_diagnostic(tmp_path):
    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    payload = {
        "contract_version": "3.3",
        "output_format": "threads_unified",
        "platform": "threads",
        "run_id": "daily_threads_20261202_0600",
        "items": [
            {
                "post_id": "DgXnzsck6Eq",
                "post_url": "https://www.threads.com/@coccoc.official/post/DgXnzsck6Eq",
                "author_username": "coccoc.official",
                "content_text": "Có phải người miền Nam sẽ gọi Cốc Cốc là Ly Ly không?",
                "views": 536000,
                "views_display": "536K views",
                "views_precision": "rounded_display",
                "views_source": "threads_web_browser",
                "views_measured_at": "2026-12-02T06:32:00+07:00",
                "views_evidence_url": "https://www.threads.com/@coccoc.official/post/DgXnzsck6Eq",
                "likes": 25434,
                "comments": 238,
                "verification_status": "cross_verified_web",
                "classification": "NEW",
                "quality_qualified": True,
                "quality_tier": "very_hot",
                "analysis": {"viral_mechanism": "Lan truyền tự nhiên"},
            }
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    first = store.ingest_raw_file("sync1", "threads_unified_20261202_0600.json", raw, folder_path="Threads", platform_hint="threads")
    assert first["parsed"] == 1 and first["inserted"] == 1
    second = store.ingest_raw_file("sync2", "threads_unified_20261202_0600.json", raw, folder_path="Threads", platform_hint="threads")
    assert second["inserted"] == 0

    res = store.query_items(
        platform="threads",
        run_key="daily_threads_20261202_0600",
        activity_filter="new",
        quality_filter="all",
        hot_only=True,
        limit=20,
    )
    assert res["total"] == 1
    assert res["run_id"] == "daily_threads_20261202_0600"
    assert res["items"][0]["post_id"] == "DgXnzsck6Eq"
    assert res["items"][0]["trend_tier"] == "very_hot"

    # Excluded run must expose diagnostic_reason instead of silent 0
    bad_payload = {
        "contract_version": "3.3",
        "output_format": "threads_unified",
        "platform": "threads",
        "run_id": "daily_threads_bad_01",
        "items": [
            {
                "post_id": "BAD_VIEWS_1",
                "post_url": "https://www.threads.com/@u/post/BAD_VIEWS_1",
                "author_username": "u",
                "content_text": "Missing provenance",
                "views": 100000,
                "likes": 2000,
                "classification": "NEW",
                "quality_qualified": True,
            }
        ],
    }
    store.ingest_raw_file("sync3", "threads_bad.json", json.dumps(bad_payload).encode("utf-8"), folder_path="Threads", platform_hint="threads")
    bad_res = store.query_items(platform="threads", run_key="daily_threads_bad_01", activity_filter="new", hot_only=True, limit=20)
    assert bad_res["total"] == 0
    assert "unverified_views" in (bad_res.get("diagnostic_reason") or "")
    store.close()
