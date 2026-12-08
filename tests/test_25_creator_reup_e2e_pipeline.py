"""Regression tests for TASK 04: Douyin/Bilibili Reup pipeline, cookie isolation, yt-dlp error classification, and 2-worker ParallelReupPool."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for _p in (str(ROOT_DIR), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import reup_pipeline
from creator_reup import (
    CreatorReupStore,
    ParallelReupPool,
    run_bilibili_local_crawl,
    verify_local_mp4_output,
)


def _seed_two_approved_videos(store: CreatorReupStore):
    req = store.create_crawl_request({
        "request_id": "creq_bili_par_1",
        "crawl_id": "crawl_bili_par_1",
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/546195",
        "creator_id": "546195",
        "requested_count": 5,
        "filters": {},
        "prompt_text": "test",
    })
    payload = {
        "schema_version": "1.1",
        "platform": "bilibili",
        "request_id": req["request_id"],
        "crawl_id": req["crawl_id"],
        "crawl": {"stop_reason": "target_reached", "crawled_at": "2026-12-01T10:00:00+08:00"},
        "stats": {"target_count": 5},
        "creator": {"profile_url": "https://space.bilibili.com/546195", "creator_id": "546195"},
        "items": [
            {
                "video_id": "BV1xx411c7mD",
                "video_id_secondary": "av170001",
                "creator_id": "546195",
                "content_type": "video",
                "video_url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "title": "Bili Video 1",
                "views": 150000,
                "likes": 12000,
                "duration_seconds": 45,
                "published_at": "2026-12-01T09:00:00+08:00",
            },
            {
                "video_id": "BV1yy411c7mE",
                "video_id_secondary": "av170002",
                "creator_id": "546195",
                "content_type": "video",
                "video_url": "https://www.bilibili.com/video/BV1yy411c7mE",
                "title": "Bili Video 2",
                "views": 220000,
                "likes": 18000,
                "duration_seconds": 60,
                "published_at": "2026-12-01T09:10:00+08:00",
            },
        ],
    }
    store.ingest_creator_json(
        raw_payload=json.dumps(payload),
        file_name="bili_par.json",
        file_id="f_bili_par",
        source_kind="bili_local_collector",
        request_id=req["request_id"],
        crawl_id=req["crawl_id"],
    )
    vkeys = ["bilibili:BV1xx411c7mD", "bilibili:BV1yy411c7mE"]
    store.update_video_rights(vkeys, rights_status="approved_for_reup")
    return vkeys


def test_per_platform_cookie_isolation_and_error_classification(tmp_path, monkeypatch):
    manual_file = tmp_path / "reup_cookies.txt"
    monkeypatch.setattr(reup_pipeline, "REUP_MANUAL_COOKIES_PATH", str(manual_file))
    monkeypatch.setattr(reup_pipeline, "BASE_DIR", str(tmp_path))
    import supabase_store
    monkeypatch.setattr(supabase_store, "is_configured", lambda: False)

    # Save Douyin cookies (valid auth key) and Bilibili cookies separately
    dy_raw = "ttwid=abc123; sessionid=xyz999; odin_tt=ok"
    bi_raw = "SESSDATA=bili_sess; bili_jct=bili_csrf; DedeUserID=546195"
    reup_pipeline.save_manual_cookies(dy_raw, target_url="https://www.douyin.com/video/123", platform_source="douyin")
    reup_pipeline.save_manual_cookies(bi_raw, target_url="https://www.bilibili.com/video/BV1xx411c7mD", platform_source="bilibili")

    dy_args = reup_pipeline._build_ytdlp_auth_and_net_args("https://www.douyin.com/video/123", browser_cookies="manual")
    bi_args = reup_pipeline._build_ytdlp_auth_and_net_args("https://www.bilibili.com/video/BV1xx411c7mD", browser_cookies="manual")
    dy_cookie_path = dy_args[dy_args.index("--cookies") + 1]
    bi_cookie_path = bi_args[bi_args.index("--cookies") + 1]
    assert dy_cookie_path.endswith("reup_cookies_douyin.txt")
    assert reup_pipeline._cookie_file_has_domain(dy_cookie_path, ".douyin.com")
    assert not reup_pipeline._cookie_file_has_domain(dy_cookie_path, ".bilibili.com")
    assert reup_pipeline._cookie_file_has_domain(bi_cookie_path, ".bilibili.com")
    assert not reup_pipeline._cookie_file_has_domain(bi_cookie_path, ".douyin.com")

    # Classify HTTP 403 / Fresh cookies despite valid auth cookies -> blocked_authorized_source
    is_fatal, msg = reup_pipeline._classify_ytdlp_error(
        "ERROR: [Douyin] 7689: Fresh cookies (not necessarily logged in) are needed",
        "https://www.douyin.com/video/7689",
        dy_args,
    )
    assert is_fatal is True
    assert "blocked_authorized_source" in msg

    # Verify download_video_from_url stops immediately on attempt 1 without format fallback retries
    popen_calls = []

    class _FakeProc:
        def __init__(self):
            self.returncode = 1
            self.stdout = iter(["ERROR: [Douyin] 7689: Fresh cookies (not necessarily logged in) are needed\n"])

        def poll(self):
            return 1

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        p = _FakeProc()
        # Provide readline() interface
        lines = ["ERROR: [Douyin] 7689: Fresh cookies (not necessarily logged in) are needed\n"]

        class _Out:
            def readline(self):
                return lines.pop(0) if lines else ""

        p.stdout = _Out()
        return p

    monkeypatch.setattr(
        "creator_reup.playwright_media_downloader.download_douyin_with_playwright",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("skip_pw_for_ytdlp_unit_test")),
    )
    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    with pytest.raises(RuntimeError, match="blocked_authorized_source"):
        reup_pipeline.download_video_from_url("https://www.douyin.com/video/7689", str(tmp_path / "dl"), browser_cookies="manual")
    assert len(popen_calls) == 1
    assert os.path.exists(str(tmp_path / "reup_cookies_douyin.txt"))


def test_two_parallel_workers_isolated_ffprobe_and_restart_recovery(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "store"))
    vkeys = _seed_two_approved_videos(store)
    jobs, blocked = store.claim_and_create_reup_jobs(vkeys, config={"voice": "nam_hai"})
    assert len(jobs) == 2 and blocked == []

    final_dir = tmp_path / "final"
    work_base = tmp_path / "work"
    final_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = reup_pipeline.get_ffmpeg_exe()

    seen_workers = {}
    barrier = threading.Barrier(2, timeout=5.0)

    def _runner(**kwargs):
        url = kwargs["source_url"]
        wdir = kwargs["work_dir"]
        out_name = kwargs["output_filename"]
        out_mp4 = str(final_dir / out_name)
        seen_workers[url] = (wdir, out_mp4)
        # Prove both workers actually run concurrently!
        barrier.wait()
        if "BV1yy411c7mE" in url:
            raise RuntimeError("simulated single-worker failure")
        subprocess.run(
            [
                ffmpeg_exe, "-y", "-nostdin",
                "-f", "lavfi", "-i", "color=c=black:s=320x240:d=1",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1",
                "-c:v", "libx264", "-t", "1", "-c:a", "aac", "-shortest",
                out_mp4,
            ],
            check=True,
            capture_output=True,
            timeout=20,
        )
        return {"video_filename": out_name, "video_path": out_mp4, "source_video": os.path.join(wdir, "source.mp4"), "caption": "ok"}

    pool = ParallelReupPool(
        store,
        pipeline_runner=_runner,
        base_work_dir=str(work_base),
        final_dir=str(final_dir),
        max_workers=2,
    )
    pool.wake()
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        jlist = store.list_reup_jobs(limit=10)
        if all(j["status"] in ("completed", "failed") for j in jlist):
            break
        time.sleep(0.1)
    pool.stop()

    j_by_vk = {j["video_key"]: j for j in store.list_reup_jobs(limit=10)}
    assert j_by_vk["bilibili:BV1xx411c7mD"]["status"] == "completed"
    assert j_by_vk["bilibili:BV1yy411c7mE"]["status"] == "failed"
    ok_mp4, msg_mp4 = verify_local_mp4_output(j_by_vk["bilibili:BV1xx411c7mD"]["output_path"])
    assert ok_mp4, msg_mp4
    assert len({w for w, _ in seen_workers.values()}) == 2

    # Retry failed job + verify restart recovery
    requeued, r_blk = store.retry_failed_reup_jobs([j_by_vk["bilibili:BV1yy411c7mE"]["job_id"]])
    assert len(requeued) == 1 and r_blk == []
    claimed = store.claim_next_queued_job("worker-01")
    assert claimed is not None and claimed["status"] == "running"
    assert store.requeue_interrupted_jobs() == 1
    restored = next(j for j in store.list_reup_jobs(limit=10) if j["job_id"] == claimed["job_id"])
    assert restored["status"] == "queued"
