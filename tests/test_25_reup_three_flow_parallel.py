"""Focused tests for Reup Pipeline V2: 3 Input Flows, Cookie Management, and 2-Worker Parallel Pool."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src import reup_pipeline
from src.creator_reup import (
    CreatorDriveSyncService,
    CreatorReupStore,
    MAX_CONCURRENT_REUP,
    ParallelReupPool,
)


def test_1_and_2_creator_sync_and_bulk_link_common_store_dedup(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "reup_store"))
    req = store.create_crawl_request({
        "request_id": "creq_flow1_1",
        "crawl_id": "crawl_flow1_1",
        "platform": "douyin",
        "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA123",
        "creator_id": "MS4wLjABAAAA123",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })
    payload = {
        "schema_version": "1.1",
        "platform": "douyin",
        "request_id": req["request_id"],
        "crawl_id": req["crawl_id"],
        "crawl": {"stop_reason": "profile_exhausted", "crawled_at": "2026-12-01T10:00:00+08:00"},
        "stats": {"target_count": 5},
        "creator": {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA123", "creator_id": "MS4wLjABAAAA123"},
        "items": [
            {
                "video_id": "7411223344556677889",
                "creator_id": "MS4wLjABAAAA123",
                "content_type": "video",
                "video_url": "https://www.douyin.com/video/7411223344556677889",
                "title": "Flow 1 Douyin Video",
                "likes": 12000,
                "duration_seconds": 45,
                "published_at": "2026-12-01T09:00:00+08:00",
            }
        ],
    }

    class _FakeCFClient:
        def reload_config(self): pass
        def is_configured(self): return True
        def list_reup_files(self, cursor=None, limit=100, page_token=None):
            return {
                "ok": True,
                "scope_folder_id": "1Jnyp8_13th7JKYf4VnxvQeKpiMvt3YV3",
                "has_more": False,
                "files": [{"file_id": "f_dy_1", "name": "creator_crawl_douyin_1.json", "modified_time": "2026-12-01T10:05:00Z"}],
            }
        def download_reup_file(self, file_id):
            return json.dumps(payload).encode("utf-8"), {"file_id": file_id}

    svc = CreatorDriveSyncService(store=store, client=_FakeCFClient())
    sync_res = svc.sync_now()
    assert sync_res["files_ingested"] == 1
    assert len(store.query_videos(platform="douyin")) == 1

    # Flow 2: Bulk Link Crawler receives Douyin (dup of Flow 1) + YouTube + TikTok + invalid URL
    def _fake_subproc_run(cmd, **kw):
        url = cmd[-1]
        m = mock.MagicMock()
        if "youtube.com" in url:
            m.returncode = 0
            m.stdout = json.dumps({"id": "dQw4w9WgXcQ", "title": "YT Video", "duration": 60, "view_count": 5000, "like_count": 300, "uploader": "YTChan"})
        elif "tiktok.com" in url:
            m.returncode = 0
            m.stdout = json.dumps({"id": "7399887766554433221", "title": "TT Video", "duration": 30, "view_count": 9000, "like_count": 800, "uploader": "TTUser"})
        else:
            m.returncode = 0
            m.stdout = json.dumps({"id": "7411223344556677889", "title": "Flow 1 Douyin Video", "duration": 45, "like_count": 12000})
        return m

    with mock.patch("subprocess.run", side_effect=_fake_subproc_run):
        crawled = reup_pipeline.crawl_bulk_video_urls(
            "https://www.douyin.com/video/7411223344556677889\n"
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ\n"
            "https://www.tiktok.com/@u/video/7399887766554433221\n"
            "https://example.com/not-supported"
        )
    ingest = store.ingest_bulk_links(crawled)
    assert ingest["added"] == 2  # YT + TT
    assert ingest["duplicate"] == 1  # Douyin deduped against Flow 1!
    assert ingest["failed"] == 1  # example.com
    assert store.get_warehouse_summary()["total"] == 3


def test_3_unapproved_video_blocked_from_processing(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "reup_store"))
    ingest = store.ingest_bulk_links([
        {"input_url": "https://www.youtube.com/watch?v=abc12345", "canonical_url": "https://www.youtube.com/watch?v=abc12345", "platform": "youtube", "video_id": "abc12345", "status": "ok", "title": "Unapproved"}
    ])
    vk = ingest["items"][0]["video_key"]
    jobs, blocked = store.claim_and_create_reup_jobs([vk], config={})
    assert jobs == []
    assert blocked and "rights_not_approved" in blocked[0]["reason"]
    assert store.claim_next_queued_job("worker-01") is None


def test_4_5_6_8_parallel_two_workers_isolation_error_and_no_rerun_completed(tmp_path):
    assert MAX_CONCURRENT_REUP == 2
    store = CreatorReupStore(data_dir=str(tmp_path / "reup_store"))
    ingest = store.ingest_bulk_links([
        {"input_url": "https://www.youtube.com/watch?v=vidA1111", "canonical_url": "https://www.youtube.com/watch?v=vidA1111", "platform": "youtube", "video_id": "vidA1111", "status": "ok", "title": "Vid A"},
        {"input_url": "https://www.youtube.com/watch?v=vidB2222", "canonical_url": "https://www.youtube.com/watch?v=vidB2222", "platform": "youtube", "video_id": "vidB2222", "status": "ok", "title": "Vid B"},
    ])
    vks = [x["video_key"] for x in ingest["items"]]
    store.update_video_rights(vks, rights_status="approved_for_reup")
    jobs, blocked = store.claim_and_create_reup_jobs(vks, config={"voice": "nam_hai"})
    assert len(jobs) == 2 and not blocked

    final_dir = tmp_path / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    work_dirs_seen = []
    barrier = threading.Barrier(2, timeout=5.0)

    def _fake_pipeline(**kw):
        wdir = kw["work_dir"]
        work_dirs_seen.append(wdir)
        kw["stage_cb"]("downloading", None)
        # Prove both workers are executing concurrently!
        barrier.wait()
        kw["stage_cb"]("processing", os.path.join(wdir, "source.mp4"))
        if "vidA1111" in kw["source_url"]:
            raise RuntimeError("Simulated download error on Video A")
        out_mp4 = final_dir / kw["output_filename"]
        out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
        return {"video_filename": kw["output_filename"], "video_path": str(out_mp4), "caption": "OK", "source_video": os.path.join(wdir, "source.mp4")}

    pool = ParallelReupPool(
        store,
        pipeline_runner=_fake_pipeline,
        base_work_dir=str(tmp_path / "work"),
        final_dir=str(final_dir),
        max_workers=2,
    )
    with mock.patch("src.creator_reup.storage.verify_local_mp4_output", return_value=(True, "ok")):
        pool.wake()
        deadline = time.time() + 6.0
        while time.time() < deadline:
            wh = store.get_warehouse_summary()
            if wh["completed"] == 1 and wh["failed"] == 1:
                break
            time.sleep(0.05)
        pool.stop()

    wh = store.get_warehouse_summary()
    assert wh["completed"] == 1  # Video B completed despite Video A failing!
    assert wh["failed"] == 1
    assert len(set(work_dirs_seen)) == 2  # Distinct isolated work_dir per worker!

    # Test 8: retry_failed_reup_jobs ONLY re-queues Video A, never re-runs completed Video B
    requeued, _ = store.retry_failed_reup_jobs()
    assert len(requeued) == 1
    assert requeued[0]["source_video_id"] == "vidA1111"


def test_7_restart_recovery_preserves_queue(tmp_path):
    db_dir = str(tmp_path / "reup_store")
    store1 = CreatorReupStore(data_dir=db_dir)
    ingest = store1.ingest_bulk_links([
        {"input_url": "https://www.youtube.com/watch?v=vidR9999", "canonical_url": "https://www.youtube.com/watch?v=vidR9999", "platform": "youtube", "video_id": "vidR9999", "status": "ok", "title": "Vid R"}
    ])
    vk = ingest["items"][0]["video_key"]
    store1.update_video_rights([vk], rights_status="approved_for_reup")
    jobs, _ = store1.claim_and_create_reup_jobs([vk], config={})
    claimed = store1.claim_next_queued_job("worker-01")
    assert claimed and claimed["status"] == "running"

    # Simulate App restart -> new Store + ParallelReupPool preserves & requeues running job
    store2 = CreatorReupStore(data_dir=db_dir)
    recovered = store2.requeue_interrupted_jobs()
    assert recovered == 1
    reclaimed = store2.claim_next_queued_job("worker-01")
    assert reclaimed and reclaimed["job_id"] == jobs[0]["job_id"]


def test_9_cookie_passed_per_platform_without_leaking(tmp_path):
    with mock.patch.object(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", str(tmp_path / "reup_cookies.txt")):
        # Save Douyin cookie & verify yt-dlp args include --cookies for Douyin, NOT for YouTube!
        reup_pipeline.save_manual_cookies("ttwid=SECRET_DY_123; sessionid=ABC", platform_source="douyin")
        dy_args = reup_pipeline._build_ytdlp_auth_and_net_args("https://www.douyin.com/video/7411223344556677889")
        assert "--cookies" in dy_args
        yt_args = reup_pipeline._build_ytdlp_auth_and_net_args("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert "--cookies" not in yt_args  # Domain isolation prevents passing Douyin cookies to YouTube!

        # Chrome live session option passes --cookies-from-browser chrome
        ch_args = reup_pipeline._build_ytdlp_auth_and_net_args("https://www.bilibili.com/video/BV1xx411c7mD", browser_cookies="chrome")
        assert "--cookies-from-browser" in ch_args and "chrome" in ch_args


def test_10_cookie_error_classification_early_stop_and_retry_keeps_cookie(tmp_path):
    cookie_main = tmp_path / "reup_cookies.txt"
    with mock.patch.object(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", str(cookie_main)):
        # 1) Missing auth key -> classified clearly and stops immediately without retrying format 2
        reup_pipeline.save_manual_cookies("foo=bar", platform_source="douyin")
        popen_calls = []

        def _fake_popen(cmd, **kw):
            popen_calls.append(cmd)
            m = mock.MagicMock()
            m.stdout.readline.side_effect = [
                "ERROR: [Douyin] 123: Fresh cookies (not necessarily logged in) are needed\n",
                "",
            ]
            m.poll.return_value = 1
            m.returncode = 1
            return m

        with mock.patch("subprocess.Popen", side_effect=_fake_popen):
            with pytest.raises(RuntimeError, match="thiếu cookie xác thực cần thiết"):
                reup_pipeline.download_video_from_url("https://www.douyin.com/video/7689276803429168249", str(tmp_path / "w1"))
        assert len(popen_calls) == 1  # Did NOT waste time retrying lighter format!
        assert cookie_main.exists()  # Never auto-deletes cookie on error!

        # 2) Valid auth keys present, but extractor 403 -> classified as extractor block
        reup_pipeline.save_manual_cookies("ttwid=ok1; s_v_web_id=ok2; sessionid=ok3", platform_source="douyin")
        popen_calls.clear()
        with mock.patch("subprocess.Popen", side_effect=_fake_popen):
            with pytest.raises(RuntimeError, match="Lỗi extractor yt-dlp"):
                reup_pipeline.download_video_from_url("https://www.douyin.com/video/7689276803429168249", str(tmp_path / "w2"))
        assert len(popen_calls) == 1
        assert "--cookies" in popen_calls[0]

        # 3) Expired cookie -> classified as expired
        expired_netscape = ".douyin.com\tTRUE\t/\tTRUE\t1000000\tttwid\told\n"
        cookie_main.write_text(expired_netscape, encoding="utf-8")
        is_fatal, msg = reup_pipeline._classify_ytdlp_error(
            "Fresh cookies are needed",
            "https://www.douyin.com/video/7689276803429168249",
            ["--cookies", str(cookie_main)],
        )
        assert is_fatal is True and "hết hạn" in msg
