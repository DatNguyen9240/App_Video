"""Offline end-to-end tests for Bilibili Creator Crawl -> Import -> Download/Processing Pipeline."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from poc.bili_local_collector import BlockedCrawlError
from src.creator_reup import (
    CreatorRequestCorrelationError,
    CreatorReupStore,
    resolve_bilibili_profile_url,
    run_bilibili_local_crawl,
)
from src import reup_pipeline


class _FakeBiliSource:
    """Deterministic offline BilibiliSource supporting pagination, blocks, and incremental runs."""

    def __init__(self, pages: Dict[int, Dict[str, Any]], details: Dict[str, Dict[str, Any]], block_on_page: Optional[int] = None):
        self.pages = pages
        self.details = details
        self.block_on_page = block_on_page
        self.list_calls: List[int] = []
        self.detail_calls: List[str] = []
        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0

    def describe_session_policy(self) -> Dict[str, Any]:
        return {
            "session_mode": "playwright_persistent",
            "forged_cookies_used": False,
            "telemetry_spoofing_used": False,
            "raw_cookies_extracted": False,
        }

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        self.list_calls.append(pn)
        self.list_requests += 1
        self.request_count += 1
        if self.block_on_page is not None and pn == self.block_on_page:
            raise BlockedCrawlError("Simulated -352 block", stop_reason="access_blocked", bili_code=-352)
        return self.pages.get(pn, {"page": {"pn": pn, "ps": ps, "count": 0}, "list": {"vlist": []}})

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        self.detail_calls.append(bvid)
        self.detail_requests += 1
        self.request_count += 1
        return self.details.get(bvid)


def _make_sample_bili_data():
    import time
    now_ts = int(time.time()) - 3600
    pages = {
        1: {
            "page": {"pn": 1, "ps": 30, "count": 2},
            "list": {
                "vlist": [
                    {
                        "bvid": "BV1xx411c7mD",
                        "aid": 170001,
                        "title": "Bilibili Qualified Video 1",
                        "pic": "https://i0.hdslb.com/bfs/archive/1.jpg",
                        "play": 120000,
                        "created": now_ts,
                        "length": "01:30",
                        "mid": 546195,
                        "author": "UpTest",
                    },
                    {
                        "bvid": "BV1yy411c7mE",
                        "aid": 170002,
                        "title": "Bilibili Filtered Out Video 2",
                        "pic": "https://i0.hdslb.com/bfs/archive/2.jpg",
                        "play": 1000,
                        "created": now_ts - 100,
                        "length": "01:00",
                        "mid": 546195,
                        "author": "UpTest",
                    },
                ]
            },
        }
    }
    details = {
        "BV1xx411c7mD": {
            "bvid": "BV1xx411c7mD",
            "aid": 170001,
            "title": "Bilibili Qualified Video 1",
            "pic": "https://i0.hdslb.com/bfs/archive/1.jpg",
            "duration": 90,
            "pubdate": now_ts,
            "owner": {"mid": 546195, "name": "UpTest"},
            "stat": {"view": 120000, "like": 8500, "reply": 120, "share": 45, "favorite": 300},
        }
    }
    return pages, details


def test_bili_e2e_collector_auto_import_and_idempotency(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    pages, details = _make_sample_bili_data()
    src = _FakeBiliSource(pages, details)

    res = run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195/upload/video",
        requested_count=5,
        session_mode="server_spi",
        source=src,
    )
    assert res["mid"] == "546195"
    assert res["canonical_profile_url"] == "https://space.bilibili.com/546195"
    assert res["stop_reason"] == "profile_exhausted"
    assert res["ingest"] is not None
    assert res["ingest"]["valid_videos_count"] == 1

    videos = store.query_videos(platform="bilibili")
    assert len(videos) == 1
    assert videos[0]["source_video_id"] == "BV1xx411c7mD"
    assert videos[0]["secondary_video_key"] == "bilibili:av170001"
    assert videos[0]["lifecycle_status"] == "qualified"

    # Re-ingesting exact same payload is idempotent (no duplicate video rows)
    raw_payload = json.loads(Path(res["output_path"]).read_text(encoding="utf-8"))
    store.ingest_creator_json(raw_payload=raw_payload, source_kind="manual", file_name="reimport.json")
    assert len(store.query_videos(platform="bilibili")) == 1


def test_bili_e2e_checkpoint_resume_on_block(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    pages, details = _make_sample_bili_data()
    blocked_src = _FakeBiliSource(pages, details, block_on_page=1)

    res1 = run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195",
        requested_count=5,
        session_mode="server_spi",
        source=blocked_src,
    )
    assert res1["blocked"] is True
    assert res1["stop_reason"] == "access_blocked"
    assert Path(res1["checkpoint_path"]).exists()

    # Resume using same request_id + checkpoint_path with unblocked source
    ok_src = _FakeBiliSource(pages, details)
    res2 = run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195",
        requested_count=5,
        session_mode="server_spi",
        request_id=res1["request"]["request_id"],
        resume_checkpoint_path=res1["checkpoint_path"],
        source=ok_src,
    )
    assert res2["blocked"] is False
    assert res2["stop_reason"] == "profile_exhausted"
    assert len(store.query_videos(platform="bilibili")) == 1


def test_bili_e2e_incremental_watermark_stops_cleanly(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    pages, details = _make_sample_bili_data()
    src1 = _FakeBiliSource(pages, details)

    r1 = run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195",
        requested_count=5,
        mode="incremental",
        session_mode="server_spi",
        source=src1,
    )
    assert r1["stop_reason"] == "profile_exhausted"

    # Second incremental run sees same item at watermark -> zero detail calls needed
    src2 = _FakeBiliSource(pages, details)
    r2 = run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195",
        requested_count=5,
        mode="incremental",
        session_mode="server_spi",
        source=src2,
    )
    assert r2["stop_reason"] == "profile_exhausted"
    assert src2.detail_calls == []


def test_bili_bvid_av_dedup_and_wrong_creator_rejection(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    req = store.create_crawl_request({
        "request_id": "creq_test_bili_1",
        "crawl_id": "crawl_test_bili_1",
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/546195",
        "creator_id": "546195",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })

    # Wrong creator_id must be rejected
    bad_payload = {
        "schema_version": "1.1",
        "platform": "bilibili",
        "request_id": req["request_id"],
        "crawl_id": req["crawl_id"],
        "crawl": {"stop_reason": "profile_exhausted", "crawled_at": "2026-11-30T12:00:00+08:00"},
        "stats": {"target_count": 5},
        "creator": {"profile_url": "https://space.bilibili.com/999999", "creator_id": "999999"},
        "items": [],
    }
    with pytest.raises(CreatorRequestCorrelationError):
        store.ingest_creator_json(raw_payload=bad_payload, source_kind="manual", file_name="bad.json")

    # BVID + av secondary_video_key dedup
    now_iso = "2026-11-30T12:00:00+08:00"
    p1 = {
        "schema_version": "1.1",
        "platform": "bilibili",
        "request_id": req["request_id"],
        "crawl_id": req["crawl_id"],
        "crawl": {"stop_reason": "profile_exhausted", "crawled_at": now_iso},
        "stats": {"target_count": 5},
        "creator": {"profile_url": "https://space.bilibili.com/546195", "creator_id": "546195"},
        "items": [
            {
                "video_id": "BV1xx411c7mD",
                "video_id_secondary": "av170001",
                "creator_id": "546195",
                "content_type": "video",
                "video_url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "title": "Test BVID",
                "views": 120000,
                "likes": 8500,
                "duration_seconds": 60,
                "published_at": now_iso,
            }
        ],
    }
    store.ingest_creator_json(raw_payload=p1, source_kind="manual", file_name="ok.json")
    vids = store.query_videos(platform="bilibili")
    assert len(vids) == 1
    store.update_video_rights([vids[0]["video_key"]], rights_status="approved_for_reup")

    jobs, blocked = store.claim_and_create_reup_jobs([vids[0]["video_key"]], config={})
    assert len(jobs) == 1 and not blocked

    # Second item with same av170001 video_id_secondary is detected as duplicate_in_queue
    req2 = store.create_crawl_request({
        "request_id": "creq_alias_2",
        "crawl_id": "crawl_alias_2",
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/546195",
        "creator_id": "546195",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })
    p2 = {
        "schema_version": "1.1",
        "platform": "bilibili",
        "request_id": req2["request_id"],
        "crawl_id": req2["crawl_id"],
        "crawl": {"stop_reason": "profile_exhausted", "crawled_at": now_iso},
        "stats": {"target_count": 5},
        "creator": {"profile_url": "https://space.bilibili.com/546195", "creator_id": "546195"},
        "items": [
            {
                "video_id": "av170001",
                "video_id_secondary": "BV1xx411c7mD",
                "creator_id": "546195",
                "content_type": "video",
                "video_url": "https://www.bilibili.com/video/av170001",
                "title": "Test AV alias",
                "views": 120000,
                "likes": 8500,
                "duration_seconds": 60,
                "published_at": now_iso,
            }
        ],
    }
    alias_res = store.ingest_creator_json(raw_payload=p2, source_kind="manual", file_name="alias.json")
    vids_after = store.query_videos(platform="bilibili")
    assert len(vids_after) == 1
    assert vids_after[0]["dedup_status"] == "duplicate_in_queue"
    assert alias_res["videos_deduped"] >= 1 or vids_after[0]["matched_job_id"] == jobs[0]["job_id"]


def test_bili_shortlink_resolution_and_correlation(tmp_path):
    class _FakeResp:
        def __init__(self, url):
            self._url = url
        def geturl(self):
            return self._url
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    with mock.patch("urllib.request.urlopen", return_value=_FakeResp("https://space.bilibili.com/546195?from=b23")):
        resolved = resolve_bilibili_profile_url("https://b23.tv/abc123")
    assert resolved == "https://space.bilibili.com/546195"

    # Offline b23.tv correlation when request_id + crawl_id match
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
        req = store.create_crawl_request({
            "request_id": "creq_b23_1",
            "crawl_id": "crawl_b23_1",
            "platform": "bilibili",
            "profile_url": "https://b23.tv/abc123",
            "creator_id": None,
            "requested_count": 5,
            "filters": {},
            "prompt_text": "test",
        })
        store.ingest_creator_json(
            raw_payload={
                "schema_version": "1.1",
                "platform": "bilibili",
                "request_id": req["request_id"],
                "crawl_id": req["crawl_id"],
                "crawl": {"stop_reason": "profile_exhausted", "crawled_at": "2026-11-30T12:00:00+08:00"},
                "stats": {"target_count": 5},
                "creator": {"profile_url": "https://space.bilibili.com/546195", "creator_id": "546195"},
                "items": [],
            },
            source_kind="manual",
            file_name="b23.json",
        )
    assert store.get_crawl_request(req["request_id"])["status"] == "synced"


def test_reup_pipeline_download_checkpoint_and_retry_no_duplicate(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "creator_reup"))
    pages, details = _make_sample_bili_data()
    src = _FakeBiliSource(pages, details)
    run_bilibili_local_crawl(
        store,
        profile_url="https://space.bilibili.com/546195",
        requested_count=5,
        session_mode="server_spi",
        source=src,
    )
    vids = store.query_videos(platform="bilibili")
    vk = vids[0]["video_key"]
    store.update_video_rights([vk], rights_status="approved_for_reup")

    jobs, blocked = store.claim_and_create_reup_jobs([vk], config={"voice": "nam_hai"})
    assert len(jobs) == 1 and not blocked
    job_id = jobs[0]["job_id"]
    job_work_dir = str(tmp_path / "reup_work" / job_id)
    final_dir = tmp_path / "final"
    final_dir.mkdir(parents=True, exist_ok=True)

    dl_calls = []

    def _fake_download(url, wdir, **kw):
        dl_calls.append(url)
        os.makedirs(wdir, exist_ok=True)
        p = os.path.join(wdir, "source.mp4")
        Path(p).write_bytes(b"ftypmp42" * 512)
        return p

    def _fake_probe(path):
        return {"duration": 15.0, "width": 1080, "height": 1920}

    def _fake_render(**kw):
        Path(kw["output_mp4"]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16384)
        return kw["output_mp4"]

    stages_seen: List[str] = []

    def _stage_cb(stage, local_path=None):
        stages_seen.append(stage)
        store.update_reup_job_stage(job_id, job_stage=stage, work_dir=job_work_dir, source_local_path=local_path)

    # Run 1: Download succeeds, then AI script step fails
    ok, _, _ = store.reverify_and_start_job(job_id)
    assert ok is True
    with mock.patch.object(reup_pipeline, "FINAL_DIR", str(final_dir)), \
         mock.patch.object(reup_pipeline, "download_video_from_url", side_effect=_fake_download), \
         mock.patch.object(reup_pipeline, "probe_video_info", side_effect=_fake_probe), \
         mock.patch.object(reup_pipeline, "extract_and_translate_segments", side_effect=RuntimeError("Gemini transient 503")):
        with pytest.raises(RuntimeError, match="Gemini transient 503"):
            reup_pipeline.run_reup_pipeline(
                source_url=jobs[0]["source_url"],
                work_dir=job_work_dir,
                stage_cb=_stage_cb,
            )

    store.update_reup_job_status(job_id, status="failed", work_dir=job_work_dir, error_message="Gemini transient 503")
    assert len(dl_calls) == 1
    assert stages_seen == ["downloading", "downloaded", "processing"]
    assert store.query_videos(platform="bilibili")[0]["lifecycle_status"] == "failed"

    # Retry: reuses existing job_id + cached source.mp4 without re-downloading or creating duplicate jobs
    requeued, retry_blocked = store.retry_failed_reup_jobs([job_id], config={"voice": "nam_hai"})
    assert len(requeued) == 1 and not retry_blocked
    assert requeued[0]["job_id"] == job_id
    assert len(store.list_reup_jobs()) == 1  # NO duplicate job row

    stages_retry: List[str] = []
    ok2, _, _ = store.reverify_and_start_job(job_id)
    assert ok2 is True
    with mock.patch.object(reup_pipeline, "FINAL_DIR", str(final_dir)), \
         mock.patch.object(reup_pipeline, "download_video_from_url", side_effect=_fake_download), \
         mock.patch.object(reup_pipeline, "probe_video_info", side_effect=_fake_probe), \
         mock.patch.object(reup_pipeline, "extract_and_translate_segments", return_value={"segments": [{"start_ms": 0, "end_ms": 1000, "text": "Hi"}], "video_title": "T", "video_caption": "C", "hashtags": "#bili"}), \
         mock.patch.object(reup_pipeline, "synthesize_reup_tts", return_value=[{"start_ms": 0, "end_ms": 1000, "text": "Hi"}]), \
         mock.patch.object(reup_pipeline, "mix_reup_audio", return_value=None), \
         mock.patch.object(reup_pipeline, "write_reup_ass_subtitles", return_value=None), \
         mock.patch.object(reup_pipeline, "render_reup_video", side_effect=_fake_render):
        res = reup_pipeline.run_reup_pipeline(
            source_url=jobs[0]["source_url"],
            work_dir=job_work_dir,
            stage_cb=lambda st, lp=None: stages_retry.append(st),
        )

    # download_video_from_url was NOT called a second time!
    assert len(dl_calls) == 1
    assert stages_retry == ["downloaded", "processing"]

    # Verify completion with real non-empty MP4 output
    with mock.patch("src.creator_reup.storage.verify_local_mp4_output", return_value=(True, "ok")):
        done_job = store.update_reup_job_status(
            job_id,
            status="completed",
            job_stage="completed",
            work_dir=job_work_dir,
            source_local_path=res["source_video"],
            output_filename=res["video_filename"],
            output_path=res["video_path"],
            caption=res["caption"],
        )
    assert done_job["status"] == "completed"
    assert len(store.list_reup_jobs()) == 1
    assert store.query_videos(platform="bilibili")[0]["lifecycle_status"] == "completed"


def test_app_ui_flask_creator_reup_bilibili_and_douyin_unbroken(tmp_path):
    os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
    import app_ui

    test_store = CreatorReupStore(data_dir=str(tmp_path / "ui_creator_reup"))
    fake_rt = {"store": test_store, "sync_service": mock.MagicMock()}
    pages, details = _make_sample_bili_data()
    src = _FakeBiliSource(pages, details)

    with mock.patch.object(app_ui, "get_creator_reup_runtime", return_value=fake_rt):
        client = app_ui.app.test_client()
        # Run crawl endpoint with injected source
        from poc.bili_local_collector import BiliLocalCollector as _RealCollector
        with mock.patch("poc.bili_local_collector.BiliLocalCollector", side_effect=lambda *a, **kw: _RealCollector(source=src)):
            resp = client.post("/api/creator_reup/bilibili/crawl", json={
                "profile_url": "https://space.bilibili.com/546195",
                "requested_count": 5,
                "session_mode": "server_spi",
            })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["stop_reason"] == "profile_exhausted"

        # Query videos endpoint returns lifecycle_status & metrics
        vresp = client.get("/api/creator_reup/videos?platform=bilibili")
        assert vresp.status_code == 200
        vdata = vresp.get_json()
        assert len(vdata["videos"]) == 1
        assert vdata["videos"][0]["lifecycle_status"] == "qualified"

    # Existing Douyin flow remains unbroken
    test_store.create_crawl_request({
        "request_id": "creq_douyin_unbroken_1",
        "crawl_id": "crawl_douyin_unbroken_1",
        "platform": "douyin",
        "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA123",
        "creator_id": "MS4wLjABAAAA123",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })
    test_store.ingest_creator_json(
        raw_payload={
            "schema_version": "1.1",
            "platform": "douyin",
            "request_id": "creq_douyin_unbroken_1",
            "crawl_id": "crawl_douyin_unbroken_1",
            "crawl": {"stop_reason": "profile_exhausted", "crawled_at": "2026-11-30T12:00:00+08:00"},
            "stats": {"target_count": 5},
            "creator": {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA123", "creator_id": "MS4wLjABAAAA123"},
            "items": [
                {
                    "video_id": "7411223344556677889",
                    "creator_id": "MS4wLjABAAAA123",
                    "content_type": "video",
                    "video_url": "https://www.douyin.com/video/7411223344556677889",
                    "title": "Douyin Sample",
                    "likes": 12000,
                    "duration_seconds": 45,
                    "published_at": "2026-11-30T12:00:00+08:00",
                }
            ],
        },
        source_kind="manual",
        file_name="douyin.json",
    )
    assert len(test_store.query_videos(platform="douyin")) == 1
