"""Tests for TASK 01: Three-folder Creator_Crawler Google Drive Sync routing, cursors, and dedup."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for _p in (str(ROOT_DIR), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from creator_reup import CreatorDriveSyncService, CreatorReupStore
from market_intelligence.cloudflare_client import CloudflareBridgeClient
from market_intelligence.storage import MarketIntelligenceStore
from market_intelligence.sync_service import MarketSyncService


class _ThreeFolderFakeClient:
    """Mock CloudflareBridgeClient simulating 01_Market_Data + Creator_Crawler (Threads/Douyin/Bilibili)."""

    def __init__(self, market_files=None, reup_files=None, payloads=None):
        self.market_files = list(market_files or [])
        self.reup_files = list(reup_files or [])
        self.payloads = dict(payloads or {})
        self.downloaded_market = []
        self.downloaded_reup = []
        self.market_cursors_seen = []
        self.reup_cursors_seen = []

    def reload_config(self):
        pass

    def is_configured(self):
        return True

    def list_market_files(self, cursor=None, limit=100, page_token=None):
        self.market_cursors_seen.append(cursor)
        files = [f for f in self.market_files if not cursor or str(f.get("modified_time") or "") > cursor]
        return {
            "ok": True,
            "scope_folder_id": "1qJK7InQpioHTdrWAyMvoVrCuZYf2D-2s",
            "has_more": False,
            "files": files,
            "active_file_ids": [f["file_id"] for f in self.market_files],
        }

    def download_market_file(self, file_id):
        self.downloaded_market.append(file_id)
        return self.payloads[file_id], {"file_id": file_id}

    def list_reup_files(self, cursor=None, limit=100, page_token=None):
        self.reup_cursors_seen.append(cursor)
        files = [f for f in self.reup_files if not cursor or str(f.get("modified_time") or "") > cursor]
        return {
            "ok": True,
            "scope_folder_id": "1Jnyp8_13th7JKYf4VnxvQeKpiMvt3YV3",
            "has_more": False,
            "files": files,
            "active_file_ids": [f["file_id"] for f in self.reup_files],
        }

    def download_reup_file(self, file_id):
        self.downloaded_reup.append(file_id)
        return self.payloads[file_id], {"file_id": file_id}


def _make_creator_payload(platform: str, req_id: str, crawl_id: str, creator_id: str, profile_url: str, video_id: str, video_url: str):
    return json.dumps({
        "schema_version": "1.1",
        "platform": platform,
        "request_id": req_id,
        "crawl_id": crawl_id,
        "crawl": {"stop_reason": "profile_exhausted", "crawled_at": "2026-12-01T10:00:00+08:00"},
        "stats": {"target_count": 5},
        "creator": {"profile_url": profile_url, "creator_id": creator_id},
        "items": [
            {
                "video_id": video_id,
                "creator_id": creator_id,
                "content_type": "video",
                "video_url": video_url,
                "title": f"{platform} test video",
                "views": 120000 if platform == "bilibili" else None,
                "likes": 12000,
                "duration_seconds": 45,
                "published_at": "2026-12-01T09:00:00+08:00",
            }
        ],
    }).encode("utf-8")


def _make_threads_payload(post_id: str):
    return json.dumps({
        "contract_version": "3.3",
        "output_format": "threads_unified",
        "platform": "threads",
        "run_id": f"daily_threads_{post_id}",
        "crawl_time": "2026-12-01T06:00:00+07:00",
        "items": [
            {
                "platform": "threads",
                "post_id": post_id,
                "post_url": f"https://www.threads.net/@user1/post/{post_id}",
                "author_username": "user1",
                "content_text": f"Threads test post {post_id}",
                "views": 120000,
                "views_display": "120K",
                "views_precision": "rounded_display",
                "views_source": "threads_web_browser",
                "views_measured_at": "2026-12-01T06:05:00+07:00",
                "views_evidence_url": f"https://www.threads.net/@user1/post/{post_id}",
                "likes": 5000,
                "comments": 120,
                "verification_status": "cross_verified_web",
                "trend_tier": "hot",
                "quality_qualified": True,
            }
        ],
    }).encode("utf-8")


def test_worker_v2_and_client_reup_endpoints():
    worker_js = (ROOT_DIR / "cloudflare-worker" / "worker.v2.js").read_text(encoding="utf-8")
    for token in (
        "/api/app/reup/files",
        "1Jnyp8_13th7JKYf4VnxvQeKpiMvt3YV3",
        "1zjwx0eKiY0QYLlNzH9epBh5WtfuQRDVX",
        "12kgh3KT0kQ_KF3PHlHdnOyqGcKvKD_lj",
        "1jvo5GzMD4FV9TUReN8iOJ4Z9cQTIZBPo",
        "/api/app/market/files",
    ):
        assert token in worker_js

    cl = CloudflareBridgeClient()
    with mock.patch.object(cl, "_request_with_retry") as m_req:
        m_resp = mock.MagicMock(ok=True)
        m_resp.json.return_value = {"ok": True, "files": []}
        m_req.return_value = m_resp
        cl.list_reup_files(cursor="2026-12-01T00:00:00Z", limit=50)
        assert m_req.call_args[0][:2] == ("GET", "/api/app/reup/files")


def test_three_folder_routing_cursors_audit_skip_and_dedup(tmp_path):
    creator_store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    market_store = MarketIntelligenceStore(data_dir=str(tmp_path / "market_intel"))

    req_dy = creator_store.create_crawl_request({
        "request_id": "creq_dy_1",
        "crawl_id": "crawl_dy_1",
        "platform": "douyin",
        "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA123",
        "creator_id": "MS4wLjABAAAA123",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })
    req_bi = creator_store.create_crawl_request({
        "request_id": "creq_bi_1",
        "crawl_id": "crawl_bi_1",
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/546195",
        "creator_id": "546195",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })

    market_files = [
        {"file_id": "m_th_1", "name": "threads_trend_20261201_0600.json", "folder_path": "Threads", "modified_time": "2026-12-01T06:00:00Z"},
    ]
    reup_files = [
        {"file_id": "r_th_1", "name": "threads_unified_20261201_0700.json", "folder_path": "Threads", "modified_time": "2026-12-01T07:00:00Z"},
        {"file_id": "r_dy_1", "name": "creator_crawl_douyin_1.json", "folder_path": "Douyin", "modified_time": "2026-12-01T08:00:00Z"},
        {"file_id": "r_bi_1", "name": "creator_crawl_bilibili_1.json", "folder_path": "Bilibili", "modified_time": "2026-12-01T09:00:00Z"},
        {"file_id": "r_audit_1", "name": "DOUYIN_ID_MAPPING_AUDIT.json", "folder_path": "Douyin", "modified_time": "2026-12-01T09:30:00Z"},
        {"file_id": "r_audit_th", "name": "threads_audit_20261201.json", "folder_path": "Threads", "modified_time": "2026-12-01T09:45:00Z"},
    ]
    payloads = {
        "m_th_1": _make_threads_payload("PostMkt1"),
        "r_th_1": _make_threads_payload("PostReupTh1"),
        "r_dy_1": _make_creator_payload("douyin", req_dy["request_id"], req_dy["crawl_id"], "MS4wLjABAAAA123", "https://www.douyin.com/user/MS4wLjABAAAA123", "7411223344556677889", "https://www.douyin.com/video/7411223344556677889"),
        "r_bi_1": _make_creator_payload("bilibili", req_bi["request_id"], req_bi["crawl_id"], "546195", "https://space.bilibili.com/546195", "BV1xx411c7mD", "https://www.bilibili.com/video/BV1xx411c7mD"),
        "r_audit_1": b"{}",
        "r_audit_th": b"{}",
    }

    client = _ThreeFolderFakeClient(market_files=market_files, reup_files=reup_files, payloads=payloads)
    creator_svc = CreatorDriveSyncService(store=creator_store, client=client)
    market_svc = MarketSyncService(store=market_store, client=client)

    # 1) CreatorDriveSyncService downloads ONLY Douyin & Bilibili (never Threads or audit files!)
    c_res = creator_svc.sync_now()
    assert c_res["files_ingested"] == 2
    assert set(client.downloaded_reup) == {"r_dy_1", "r_bi_1"}
    assert "r_th_1" not in client.downloaded_reup
    assert "r_audit_1" not in client.downloaded_reup
    assert len(creator_store.query_videos(platform="douyin")) == 1
    assert len(creator_store.query_videos(platform="bilibili")) == 1
    assert creator_store.get_state("creator_drive_cursor") == "2026-12-01T09:45:00Z"

    # 2) MarketIntelligenceSyncService syncs BOTH 01_Market_Data AND Creator_Crawler/Threads with separate cursors
    client.downloaded_reup.clear()
    m_res = market_svc.sync_now()
    assert m_res["files_downloaded"] == 2  # m_th_1 + r_th_1
    assert set(client.downloaded_market) == {"m_th_1"}
    assert set(client.downloaded_reup) == {"r_th_1"}
    assert "r_dy_1" not in client.downloaded_reup
    assert "r_bi_1" not in client.downloaded_reup
    assert "r_audit_th" not in client.downloaded_reup
    assert market_store.get_state("drive_cursor") == "2026-12-01T06:00:00Z"
    assert market_store.get_state("reup_threads_drive_cursor") == "2026-12-01T09:45:00Z"

    q_items = market_store.query_items(platform="threads", limit=20)["items"]
    assert {it["post_id"] for it in q_items} == {"PostMkt1", "PostReupTh1"}

    # 3) Second sync uses cursors -> zero re-downloads, zero duplicates
    client.downloaded_market.clear()
    client.downloaded_reup.clear()
    c_res2 = creator_svc.sync_now()
    m_res2 = market_svc.sync_now()
    assert c_res2["files_ingested"] == 0
    assert m_res2["files_downloaded"] == 0
    assert client.downloaded_market == []
    assert client.downloaded_reup == []
    market_store.close()
