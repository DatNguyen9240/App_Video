"""Regression for legacy and current Threads analysis exports."""

import json
import sqlite3

from market_intelligence.backfill_analysis import backfill_threads_analysis
from market_intelligence.normalizer import normalize_record
from market_intelligence.storage import MarketIntelligenceStore


def test_new_threads_analysis_keeps_source_topic_without_fabricating_title():
    raw = {
        "post_id": "post-1", "post_url": "https://www.threads.net/@example/post/post-1",
        "author_handle": "example", "topic": "Opening sentence",
        "content_text": "Opening sentence", "analysis": {
            "viral_mechanism": "Shared widely", "content_format": "Short post", "affiliate_angle": "No direct sale"
        },
        "traffic_analysis": {"hook_structure": "Opening hook"},
        "commercial_assessment": "Traffic only",
    }
    item = normalize_record(raw, platform_hint="threads")
    assert item["title"] is None
    assert item["text_content"] == "Opening sentence"
    assert item["summary_vi"] == "Opening sentence"
    for key in ("topic", "analysis", "traffic_analysis", "commercial_assessment"):
        assert item["extra_meta"][key] == raw[key]


def test_legacy_threads_analysis_stays_available():
    raw = {
        "post_id": "post-2", "post_url": "https://www.threads.net/@example/post/post-2",
        "title": "Legacy title", "content_full_text": "Legacy body",
        "viral_analysis": {"hook": "Legacy hook", "viral_reason": "Legacy reason"},
        "hook_analysis": {"structure": "Legacy structure"},
    }
    item = normalize_record(raw, platform_hint="threads")
    assert item["title"] == "Legacy title"
    assert item["text_content"] == "Legacy body"
    assert item["extra_meta"]["viral_analysis"] == raw["viral_analysis"]
    assert item["extra_meta"]["hook_analysis"] == raw["hook_analysis"]


def test_backfill_repairs_archived_snapshot_once_without_new_rows(tmp_path):
    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    raw = {
        "run_id": "run_example", "platform": "threads", "items": [{
            "post_id": "post-1", "post_url": "https://www.threads.net/@example/post/post-1",
            "author_handle": "example", "content_text": "Full source text", "topic": "Full source text",
            "analysis": {"viral_mechanism": "Shared"},
            "traffic_analysis": {"hook_structure": "Question"},
            "commercial_assessment": "Traffic only",
        }],
    }
    store.ingest_raw_file(
        file_id="raw_one", file_name="threads_trend_example.json",
        raw_bytes=json.dumps(raw).encode(), folder_path="01_Market_Data",
    )
    db = sqlite3.connect(store.db_path)
    before = db.execute("SELECT COUNT(*) FROM market_item_snapshots").fetchone()[0]
    db.execute("UPDATE market_items SET text_content=NULL, summary_vi=NULL, extra_meta_json='{}'")
    db.execute("UPDATE market_item_snapshots SET summary_vi=NULL, extra_meta_json='{}'")
    db.commit()
    db.close()
    store.close()
    result = backfill_threads_analysis(str(tmp_path / "market_intel.db"), apply=True)
    assert result["items"] == 1 and result["snapshots"] == 1
    db = sqlite3.connect(tmp_path / "market_intel.db")
    assert db.execute("SELECT text_content FROM market_items").fetchone()[0] == "Full source text"
    assert json.loads(db.execute("SELECT extra_meta_json FROM market_item_snapshots").fetchone()[0])["analysis"] == raw["items"][0]["analysis"]
    assert db.execute("SELECT COUNT(*) FROM market_item_snapshots").fetchone()[0] == before
    db.close()
    assert backfill_threads_analysis(str(tmp_path / "market_intel.db"), apply=True)["snapshots"] == 0


def test_backfill_preserves_manual_edits_and_existing_metadata(tmp_path):
    store = MarketIntelligenceStore(data_dir=str(tmp_path))
    raw = {
        "run_id": "run_manual", "platform": "threads", "items": [{
            "post_id": "post-3", "post_url": "https://www.threads.net/@example/post/post-3",
            "content_text": "Original", "topic": "Original",
            "analysis": {"viral_mechanism": "From source"},
            "traffic_analysis": {"hook_structure": "From source"},
        }],
    }
    store.ingest_raw_file(
        file_id="raw_manual", file_name="threads_trend_manual.json",
        raw_bytes=json.dumps(raw).encode(), folder_path="01_Market_Data",
    )
    store.close()
    db = sqlite3.connect(tmp_path / "market_intel.db")
    db.execute("UPDATE market_items SET text_content=?, summary_vi=?, extra_meta_json=?", (
        "Edited body", "Edited summary", json.dumps({"analysis": {"viral_mechanism": "Edited"}, "editor_note": "Keep"}),
    ))
    db.execute("UPDATE market_item_snapshots SET summary_vi=?, extra_meta_json=?", (
        "Edited snapshot", json.dumps({"analysis": {"viral_mechanism": "Edited snapshot"}, "editor_note": "Keep"}),
    ))
    db.commit()
    db.close()

    backfill_threads_analysis(str(tmp_path / "market_intel.db"), apply=True)
    db = sqlite3.connect(tmp_path / "market_intel.db")
    item = db.execute("SELECT text_content, summary_vi, extra_meta_json FROM market_items").fetchone()
    snapshot = db.execute("SELECT summary_vi, extra_meta_json FROM market_item_snapshots").fetchone()
    db.close()
    assert item[:2] == ("Edited body", "Edited summary")
    assert snapshot[0] == "Edited snapshot"
    assert json.loads(item[2])["analysis"]["viral_mechanism"] == "Edited"
    assert json.loads(snapshot[1])["analysis"]["viral_mechanism"] == "Edited snapshot"
    assert json.loads(item[2])["editor_note"] == "Keep"
    assert json.loads(item[2])["traffic_analysis"] == raw["items"][0]["traffic_analysis"]
