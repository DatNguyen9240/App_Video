import json
import hashlib
import io
import sys
import threading
import types
import urllib.parse
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import creator_reup.production as creator_production
import creator_reup.storage as creator_storage
from creator_reup import (
    CreatorParseError,
    CreatorProductionRunner,
    CreatorReupStore,
    GoogleDriveOutput,
    build_creator_crawl_prompt,
    parse_creator_crawl_payload,
)
from creator_reup.drive_input import GoogleDriveCreatorInput
from creator_reup.sync_service import CreatorDriveSyncService


DOUYIN_ID = "MS4wLjABAAAAgq8cb7cn9ByhZbmx-XQDdRTvFzmJeBBXOUO4QflP96M"
REFERENCE_TIME = "2026-11-29T12:00:00+08:00"


def test_real_muse_v11_exports_remain_compatible(tmp_path):
    fixtures = ROOT_DIR / "tests" / "fixtures" / "creator_reup"
    store = CreatorReupStore(data_dir=str(tmp_path / "muse_samples"))
    for name, expected in (
        ("creator_crawl_douyin_cctvnews_20261128_1929.json", 10),
        ("creator_crawl_bilibili_546195_20261128_1937.json", 5),
    ):
        bundle = parse_creator_crawl_payload((fixtures / name).read_text(encoding="utf-8"))
        assert bundle["schema_version"] == "1.1"
        assert len(bundle["items"]) == expected
        result = store.ingest_creator_json(raw_payload=(fixtures / name).read_bytes(), file_name=name)
        assert result["acceptance_only"] and result["valid_videos_count"] == expected
    assert store.query_videos() == []


def test_v12_contract_fixtures_full_partial_incremental_checkpoint():
    fixtures = ROOT_DIR / "tests" / "fixtures" / "creator_reup"
    for name, count, mode, status in (
        ("full_creator_v12_100.json", 100, "full", "complete"),
        ("partial_creator_v12.json", 2, "full", "partial"),
        ("incremental_creator_v12.json", 1, "incremental", "complete"),
        ("checkpoint_creator_v12.json", 2, "full", "partial"),
    ):
        bundle = parse_creator_crawl_payload((fixtures / name).read_text(encoding="utf-8"))
        assert len(bundle["items"]) == count
        assert bundle["crawl_mode"] == mode
        assert bundle["scope_status"] == status


def test_creator_drive_input_is_folder_scoped_and_keeps_market_separate(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "drive_input"))

    class FakeOAuth:
        def status(self):
            return {"configured": True, "connected": True, "scope": "drive.readonly"}

        def access_token(self):
            return "fake_token"

    drive = GoogleDriveCreatorInput(store, oauth=FakeOAuth(), folder_id="creator_folder_123")
    drive._api_json = lambda _method, path, **_kwargs: (
        {"id": "creator_folder_123", "mimeType": "application/vnd.google-apps.folder", "trashed": False}
        if path == "/files/creator_folder_123" else
        {"files": [
            {"id": "c1", "name": "creator_crawl_douyin_1.json", "parents": ["creator_folder_123"]},
            {"id": "m1", "name": "threads_trend_1.json", "parents": ["creator_folder_123"]},
            {"id": "c2", "name": "creator_crawl_douyin_2.json", "parents": ["other_folder"]},
        ]}
    )
    assert drive.is_configured()
    assert [f["file_id"] for f in drive.list_creator_files()["files"]] == ["c1"]


def test_incremental_registry_upload_is_private_and_verified(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "registry"))

    class FakeOAuth:
        def access_token(self):
            return "fake_token"

    drive = GoogleDriveOutput(store, FakeOAuth())
    drive._root_folder = lambda: "private_reup_root"
    sent = {}

    def fake_request(method, url, **kwargs):
        assert method == "POST" and "uploadType=multipart" in url
        sent["body"] = kwargs["body"]
        assert b"known_video_ids" in sent["body"]
        return io.BytesIO(json.dumps({"id": "registry_file_1"}).encode())

    def fake_api(_method, _path, **_kwargs):
        media = sent["body"].split(b"Content-Type: application/json\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0]
        return {
            "id": "registry_file_1", "name": "known_video_ids_douyin_creator_req1.json",
            "parents": ["private_reup_root"], "md5Checksum": hashlib.md5(media).hexdigest(),
        }

    drive._request = fake_request
    drive._api_json = fake_api
    assert drive.upload_known_video_registry("douyin", "creator", "req1", ["2", "1", "1"]) == "registry_file_1"


def _full_creator_payload(*, platform="douyin", count=1, request_id="", crawl_id="muse_crawl_1"):
    creator_id = DOUYIN_ID if platform == "douyin" else "946974"
    profile_url = (
        f"https://www.douyin.com/user/{creator_id}"
        if platform == "douyin"
        else f"https://space.bilibili.com/{creator_id}"
    )
    items = []
    for index in range(count):
        video_id = str(1000000000000000000 + index) if platform == "douyin" else f"BV1A{index:03d}"
        video_url = (
            f"https://www.douyin.com/video/{video_id}"
            if platform == "douyin"
            else f"https://www.bilibili.com/video/{video_id}"
        )
        items.append({
            "video_id": video_id,
            "creator_id": creator_id,
            "video_url": video_url,
            "content_type": "video",
            "caption": f"Video {index}",
            "published_at": f"2026-11-{max(1, 29 - index % 20):02d}T10:00:00+08:00",
            "duration_seconds": 60,
            "views": None if platform == "douyin" else 100000 + index,
            "likes": 7000 + index,
            "comments": None,
            "shares": None,
            "thumbnail": None,
            "metrics_source": "video_page" if platform == "douyin" else "api_detail",
            "metrics_precision": "exact",
            "enrichment_level": "detail",
            "crawled_at": "2026-11-29T11:00:00+08:00",
        })
    return {
        "schema_version": "1.2",
        "request_id": request_id or "manual_full_creator_request",
        "crawl_id": crawl_id,
        "crawl_mode": "full",
        "crawl_status": "complete",
        "platform": platform,
        "creator": {
            "creator_id": creator_id,
            "creator_name": "Creator Test",
            "profile_url": profile_url,
        },
        "crawl": {
            "crawled_at": "2026-11-29T11:00:00+08:00",
            "method": "douyin_open_api" if platform == "douyin" else "bilibili_api",
            "session": "public",
            "is_checkpoint": False,
            "checkpoint_seq": 0,
            "resume": None,
            "previous_crawl_id": None,
            "known_video_ids_count": None,
            "filters": None,
            "stop_reason": "profile_exhausted",
        },
        "stats": {
            "listed_count": count,
            "video_count": count,
            "notes_count": 0,
            "enriched_count": count,
            "enrichment_failed_count": 0,
            "enrichment_failed_ids": [],
            "items_returned": count,
            "stop_reason": "profile_exhausted",
        },
        "items": items,
    }


def _create_request(store, platform="douyin"):
    profile_url = (
        f"https://www.douyin.com/user/{DOUYIN_ID}"
        if platform == "douyin"
        else "https://space.bilibili.com/946974"
    )
    request = build_creator_crawl_prompt(profile_url=profile_url, mode="full_creator")
    store.create_crawl_request(request)
    return request


def test_full_creator_100_video_library_import_dedup_metrics_and_incremental(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "library"))
    request = _create_request(store)
    payload = _full_creator_payload(count=100, request_id=request["request_id"])
    payload["items"][0].update({"likes": None, "duration_seconds": None, "published_at": None})

    first = store.ingest_creator_json(
        raw_payload=payload, file_name="creator_100.json", reference_time=REFERENCE_TIME,
    )
    assert first["videos_inserted"] == 100
    assert len(store.query_videos()) == 100
    assert all(video["rights_status"] == "pending_review" for video in store.query_videos())
    missing = store.get_video("douyin:1000000000000000000")
    assert missing["likes"] is None and missing["duration_seconds"] is None and missing["published_at"] is None
    assert missing["filter_status"] != "passed"

    repeated = store.ingest_creator_json(
        raw_payload=payload, file_id="creator_100_repeat", file_name="creator_100_repeat.json", reference_time=REFERENCE_TIME,
    )
    assert repeated["videos_inserted"] == 0
    assert repeated["videos_deduped"] == 100

    production_key = "douyin:1000000000000000001"
    store.update_video_rights([production_key], rights_status="approved_for_reup", rights_note="Permission recorded")
    queue, blocked = store.create_production_queue([production_key], sort_strategy="oldest_first")
    assert queue and not blocked
    duplicate_queue, duplicate_blocked = store.create_production_queue([production_key])
    assert duplicate_queue is None and duplicate_blocked[0]["reason"] == "already_in_queue"

    update = _full_creator_payload(count=2, request_id=request["request_id"], crawl_id="muse_crawl_2")
    update["items"][1]["likes"] = 22000
    update["items"][1]["crawled_at"] = "2026-11-29T11:30:00+08:00"
    refreshed = store.ingest_creator_json(
        raw_payload=update, file_name="creator_metrics_refresh.json", reference_time=REFERENCE_TIME,
    )
    assert refreshed["videos_inserted"] == 0 and refreshed["videos_deduped"] == 2
    preserved = store.get_video(production_key)
    assert preserved["likes"] == 22000
    assert preserved["rights_status"] == "approved_for_reup"
    assert preserved["rights_note"] == "Permission recorded"
    assert preserved["dedup_status"] == "duplicate_in_queue"
    assert preserved["matched_job_id"] == queue["items"][0]["job_id"]
    assert store.get_job(queue["items"][0]["job_id"])["status"] == "queued"

    incremental_request = build_creator_crawl_prompt(
        profile_url=f"https://www.douyin.com/user/{DOUYIN_ID}", mode="full_creator",
        crawl_mode="incremental", previous_crawl_id="muse_crawl_1",
        known_video_ids_drive_file_id="known_registry_file", known_video_ids_count=100,
    )
    store.create_crawl_request(incremental_request)
    incremental = _full_creator_payload(count=1, request_id=incremental_request["request_id"], crawl_id="muse_crawl_3")
    incremental["crawl_mode"] = "incremental"
    incremental["crawl"]["previous_crawl_id"] = "muse_crawl_1"
    incremental["crawl"]["known_video_ids_count"] = 100
    incremental["crawl"]["stop_reason"] = "caught_up"
    incremental["stats"]["stop_reason"] = "caught_up"
    incremental["items"][0]["video_id"] = "1999999999999999999"
    incremental["items"][0]["video_url"] = "https://www.douyin.com/video/1999999999999999999"
    added = store.ingest_creator_json(
        raw_payload=incremental, file_name="incremental.json", reference_time=REFERENCE_TIME,
    )
    assert added["videos_inserted"] == 1
    assert len(store.query_videos()) == 101


def test_full_creator_partial_scope_does_not_close_request_and_schema_validation(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "partial"))
    request = _create_request(store)
    payload = _full_creator_payload(count=2, request_id=request["request_id"])
    payload["crawl_status"] = "partial"
    payload["crawl"].update({"stop_reason": "scan_limit_reached"})
    payload["stats"]["stop_reason"] = "scan_limit_reached"
    result = store.ingest_creator_json(raw_payload=payload, file_name="partial.json", reference_time=REFERENCE_TIME)
    assert result["videos_inserted"] == 2
    assert store.get_crawl_request(request["request_id"])["status"] == "awaiting_muse"
    assert store.get_crawl_request(request["request_id"])["last_result"]["scope_status"] == "partial"

    invalid = _full_creator_payload(count=1, request_id=request["request_id"], crawl_id="muse_crawl_bad")
    invalid["crawl_status"] = "complete"
    invalid["crawl"]["stop_reason"] = "scan_limit_reached"
    invalid["stats"]["stop_reason"] = "scan_limit_reached"
    with pytest.raises(CreatorParseError):
        parse_creator_crawl_payload(invalid)


def test_v12_checkpoint_resume_and_invalid_counters(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "checkpoint"))
    req = _create_request(store)
    payload = _full_creator_payload(count=2, request_id=req["request_id"])
    payload["crawl_status"] = "partial"
    payload["crawl"].update({
        "is_checkpoint": True, "checkpoint_seq": 1,
        "resume": {"last_video_id": payload["items"][-1]["video_id"], "last_cursor": "page:2"},
        "stop_reason": "rate_limited", "enumeration_status": "partial", "enrichment_status": "complete",
    })
    payload["stats"]["stop_reason"] = "rate_limited"
    store.ingest_creator_json(raw_payload=payload, file_name="checkpoint_1.json")
    assert store.get_crawl_request(req["request_id"])["status"] == "awaiting_muse"
    final = _full_creator_payload(count=3, request_id=req["request_id"])
    store.ingest_creator_json(raw_payload=final, file_name="final.json")
    assert store.get_crawl_request(req["request_id"])["status"] == "synced"
    with pytest.raises(Exception, match="Checkpoint"):
        store.ingest_creator_json(raw_payload=payload, file_id="late_checkpoint_file", file_name="late_checkpoint.json")
    assert len(store.query_videos()) == 3

    bad = _full_creator_payload(count=2)
    bad["stats"]["items_returned"] = 1
    with pytest.raises(CreatorParseError):
        parse_creator_crawl_payload(bad)

    unfinished = _full_creator_payload(count=2)
    unfinished["crawl_status"] = "partial"
    unfinished["crawl"]["stop_reason"] = "enrichment_incomplete"
    unfinished["crawl"]["enumeration_status"] = "complete"
    unfinished["crawl"]["enrichment_status"] = "partial"
    unfinished["stats"].update({
        "stop_reason": "enrichment_incomplete", "enriched_count": 1,
        "enrichment_failed_count": 1, "enrichment_failed_ids": [unfinished["items"][1]["video_id"]],
    })
    unfinished["items"][1]["enrichment_level"] = "list"
    assert parse_creator_crawl_payload(unfinished)["crawl"]["enrichment_status"] == "partial"
    bad = _full_creator_payload(count=2)
    bad["items"][1]["video_id"] = bad["items"][0]["video_id"]
    with pytest.raises(CreatorParseError):
        parse_creator_crawl_payload(bad)


def test_manual_cookie_queue_pauses_for_reentry_without_persisting_secret(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "manual_cookie"))
    request = _create_request(store)
    payload = _full_creator_payload(count=1, request_id=request["request_id"])
    store.ingest_creator_json(raw_payload=payload, file_name="manual_cookie.json", reference_time=REFERENCE_TIME)
    key = "douyin:1000000000000000000"
    store.update_video_rights([key], rights_status="approved_for_reup")
    queue, blocked = store.create_production_queue([key], config={"custom_cookies": "cookie_secret_must_not_persist"})
    assert queue and not blocked

    with store._connect() as conn:
        config_json = conn.execute("SELECT config_json FROM creator_production_queues WHERE queue_id = ?", (queue["queue_id"],)).fetchone()[0]
    assert "cookie_secret_must_not_persist" not in config_json
    assert "ephemeral_memory_only" in config_json

    assert store.recover_production_queues() == []
    paused = store.get_production_queue(queue["queue_id"])
    assert paused["status"] == "paused"
    assert "Nhập lại cookie" in paused["error_message"]


def test_production_queue_claim_is_atomic_across_store_instances(tmp_path, monkeypatch):
    monkeypatch.setattr(creator_storage, "verify_local_mp4_output", lambda _path: (True, "ok"))
    db_dir = tmp_path / "atomic_queue"
    first_store = CreatorReupStore(data_dir=str(db_dir))
    queue_id, _job_id, _output = _seed_completed_render(first_store, tmp_path)
    second_store = CreatorReupStore(data_dir=str(db_dir))
    barrier = threading.Barrier(2)
    claims = []

    def _claim(store):
        barrier.wait(timeout=5)
        claims.append(store.claim_production_queue(queue_id))

    workers = [
        threading.Thread(target=_claim, args=(store,))
        for store in (first_store, second_store)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert sum(claim is not None for claim in claims) == 1
    assert first_store.get_production_queue(queue_id)["status"] == "running"


def test_library_sort_strategies_are_stable_for_dates_and_views(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "sort"))
    request = _create_request(store, "bilibili")
    payload = _full_creator_payload(platform="bilibili", count=3, request_id=request["request_id"])
    payload["items"][0].update({"views": 1200000, "published_at": "2026-11-20T10:00:00+08:00"})
    payload["items"][1].update({"views": 300000, "published_at": "2026-11-21T10:00:00+08:00"})
    payload["items"][2].update({"views": 80000, "published_at": "2026-11-22T10:00:00+08:00"})
    store.ingest_creator_json(raw_payload=payload, file_name="bilibili.json", reference_time=REFERENCE_TIME)

    oldest = [item["source_video_id"] for item in store.query_videos(platform="bilibili", sort_by="oldest_first")]
    newest = [item["source_video_id"] for item in store.query_videos(platform="bilibili", sort_by="newest_first")]
    by_views = [item["source_video_id"] for item in store.query_videos(platform="bilibili", sort_by="views_desc")]
    by_tier = [item["source_video_id"] for item in store.query_videos(platform="bilibili", sort_by="views_tier_oldest_first")]
    assert oldest == ["BV1A000", "BV1A001", "BV1A002"]
    assert newest == ["BV1A002", "BV1A001", "BV1A000"]
    assert by_views == ["BV1A000", "BV1A001", "BV1A002"]
    assert by_tier == ["BV1A000", "BV1A001", "BV1A002"]


class _Tracker:
    def reset(self):
        pass

    def log(self, *_args, **_kwargs):
        pass

    def pause_for_review(self, *_args, **_kwargs):
        pass

    def update_progress(self, *_args, **_kwargs):
        pass

    def finish_pipeline(self, **_kwargs):
        pass

    def request_cancel(self, *_args, **_kwargs):
        pass

    def set_error(self, *_args, **_kwargs):
        pass


def _seed_completed_render(store, tmp_path):
    request = _create_request(store)
    payload = _full_creator_payload(count=1, request_id=request["request_id"])
    store.ingest_creator_json(raw_payload=payload, file_name="queue.json", reference_time=REFERENCE_TIME)
    key = "douyin:1000000000000000000"
    store.update_video_rights([key], rights_status="approved_for_reup")
    queue, blocked = store.create_production_queue([key])
    assert queue and not blocked
    job_id = queue["items"][0]["job_id"]
    output = tmp_path / "rendered.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"mock-valid-mp4")
    store.update_reup_job_status(job_id, status="completed", output_path=str(output), output_filename="rendered.mp4")
    return queue["queue_id"], job_id, output


def _fake_verified_upload(store, job, metadata):
    for artifact_type, file_name, mime_type in (
        ("final_mp4", "final.mp4", "video/mp4"),
        ("cover", "cover.jpg", "image/jpeg"),
        ("metadata", "metadata.json", "application/json"),
    ):
        store.save_job_artifact({
            "job_id": job["job_id"],
            "artifact_type": artifact_type,
            "file_id": f"test_{job['job_id']}_{artifact_type}",
            "file_name": file_name,
            "mime_type": mime_type,
            "local_path": job.get("output_path") or "mocked",
            "size_bytes": 1,
            "sha256_checksum": "0" * 64,
            "md5_checksum": "0" * 32,
            "status": "verified",
        })
    store.mark_video_product_ready(job["job_id"], metadata)


def test_crash_recovery_and_upload_retry_do_not_rerender(tmp_path, monkeypatch):
    store = CreatorReupStore(data_dir=str(tmp_path / "production"))
    monkeypatch.setattr(creator_storage, "verify_local_mp4_output", lambda _path: (True, "ok"))
    monkeypatch.setattr(creator_production, "verify_local_mp4_output", lambda _path: (True, "ok"))
    queue_id, job_id, output = _seed_completed_render(store, tmp_path)

    store.update_queue_item(job_id, stage="upload", status="running")
    store.update_queue_status(queue_id, "running")
    resumed = store.recover_production_queues()
    assert resumed == [queue_id]
    recovered = store.get_production_queue(queue_id)
    assert recovered["status"] == "queued"
    assert recovered["items"][0]["status"] == "queued"
    assert recovered["items"][0]["stage"] == "upload"
    assert Path(output).is_file()

    pipeline = types.SimpleNamespace(
        FINAL_DIR=str(tmp_path / "final"),
        run_reup_pipeline=mock.MagicMock(side_effect=AssertionError("completed render must not run again")),
    )
    calls = {"upload": 0}
    uploaded_metadata = []

    class FakeDrive:
        def upload_product(self, job, _cover_path, metadata):
            calls["upload"] += 1
            if calls["upload"] == 1:
                raise RuntimeError("simulated Drive upload failure")
            uploaded_metadata.append(metadata)
            _fake_verified_upload(store, job, metadata)

    runner = CreatorProductionRunner(store, FakeDrive(), pipeline_loader=lambda: pipeline, tracker=_Tracker())
    runner._create_cover = lambda _pipeline, _video, path: Path(path).write_bytes(b"\xff\xd8" + b"x" * 600)

    first = runner.run_queue_sync(queue_id)
    assert first["status"] == "completed_with_errors"
    assert first["items"][0]["stage"] == "upload"
    assert store.get_job(job_id)["status"] == "completed"

    assert store.retry_failed_queue_items(queue_id) == 1
    second = runner.run_queue_sync(queue_id)
    assert second["status"] == "completed"
    assert second["uploaded_count"] == 1
    assert calls["upload"] == 2
    assert pipeline.run_reup_pipeline.call_count == 0
    assert store.get_video_product("douyin:1000000000000000000")["status"] == "ready_for_publish"
    assert uploaded_metadata[0]["source_video_id"] == "1000000000000000000"
    assert uploaded_metadata[0]["creator_id"] == DOUYIN_ID
    assert uploaded_metadata[0]["checksum"]["algorithm"] == "sha256"
    assert uploaded_metadata[0]["rights"]["status"] == "approved_for_reup"
    assert uploaded_metadata[0]["product"]["file_name"] == "final.mp4"


def test_terminal_queue_actions_are_rejected_and_uploaded_work_is_cleaned(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "cleanup"))
    queue_id, job_id, _ = _seed_completed_render(store, tmp_path)
    queue = store.get_production_queue(queue_id)
    assert queue
    assert store.cancel_production_queue(queue_id) >= 0
    runner = CreatorProductionRunner(store, object(), pipeline_loader=lambda: None, tracker=_Tracker())
    assert runner.pause_queue(queue_id) is False
    assert runner.cancel_queue(queue_id) is False
    assert store.get_production_queue(queue_id)["status"] == "cancelled"

    # Only a fully verified product authorizes cleanup; the output folder remains owned by Creator Reup.
    work_dir = Path(store.data_dir) / "work" / job_id
    work_dir.mkdir(parents=True)
    (work_dir / "temporary.bin").write_bytes(b"temporary")
    assert runner.cleanup_uploaded_work_dirs() == 0
    assert work_dir.exists()

    ready_store = CreatorReupStore(data_dir=str(tmp_path / "cleanup_ready"))
    ready_queue_id, ready_job_id, _ = _seed_completed_render(ready_store, tmp_path / "ready")
    _fake_verified_upload(ready_store, ready_store.get_job(ready_job_id), {"schema_version": "creator_reup_product_1.0"})
    ready_runner = CreatorProductionRunner(ready_store, object(), pipeline_loader=lambda: None, tracker=_Tracker())
    ready_work_dir = Path(ready_store.data_dir) / "work" / ready_job_id
    ready_work_dir.mkdir(parents=True)
    (ready_work_dir / "temporary.bin").write_bytes(b"temporary")
    assert ready_runner.cleanup_uploaded_work_dirs() == 1
    assert not ready_work_dir.exists()


def test_product_ready_requires_three_verified_drive_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(creator_storage, "verify_local_mp4_output", lambda _path: (True, "ok"))
    store = CreatorReupStore(data_dir=str(tmp_path / "product_ready"))
    _queue_id, job_id, _output = _seed_completed_render(store, tmp_path)
    with pytest.raises(ValueError, match="chưa xác minh đủ 3 file Drive"):
        store.mark_video_product_ready(job_id, {})

    _fake_verified_upload(store, store.get_job(job_id), {"schema_version": "creator_reup_product_1.0"})
    product = store.get_video_product("douyin:1000000000000000000")
    assert product["status"] == "ready_for_publish"
    assert product["final_file_id"].endswith("_final_mp4")
    assert product["cover_file_id"].endswith("_cover")
    assert product["metadata_file_id"].endswith("_metadata")


def test_google_drive_output_uploads_and_verifies_private_product_with_mock_api(tmp_path, monkeypatch):
    monkeypatch.setattr(creator_storage, "verify_local_mp4_output", lambda _path: (True, "ok"))
    store = CreatorReupStore(data_dir=str(tmp_path / "mock_drive"))
    queue_id, job_id, output = _seed_completed_render(store, tmp_path)
    job = store.get_job(job_id)
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"\xff\xd8" + b"cover" * 150)
    remote_files = {}
    upload_sessions = {}
    next_id = {"value": 0}

    class _Response:
        def __init__(self, body=b"", *, status=200, headers=None):
            self.status = status
            self.headers = headers or {}
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size=-1):
            return self.body

    class _OAuth:
        def access_token(self):
            return "mock-access-token"

        def status(self):
            return {"configured": True, "connected": True, "scope": "drive.file"}

    def _opener(request, timeout=60):
        method = request.get_method()
        parsed = urllib.parse.urlparse(request.full_url)
        if method == "GET" and parsed.path.endswith("/files/generateIds"):
            next_id["value"] += 1
            return _Response(json.dumps({"ids": [f"mock_drive_id_{next_id['value']}"]}).encode())

        if method == "GET" and "/files/" in parsed.path:
            file_id = urllib.parse.unquote(parsed.path.rsplit("/", 1)[1])
            item = remote_files.get(file_id)
            return _Response(json.dumps(item).encode()) if item else None

        if method == "POST" and parsed.path.endswith("/files"):
            payload = json.loads(request.data.decode("utf-8"))
            if urllib.parse.parse_qs(parsed.query).get("uploadType") == ["resumable"]:
                session_id = str(len(upload_sessions) + 1)
                upload_sessions[session_id] = {"metadata": payload, "content": bytearray()}
                location = f"https://www.googleapis.com/upload/drive/v3/files?session={session_id}"
                return _Response(headers={"Location": location})
            remote_files[payload["id"]] = {
                **payload,
                "size": "0",
                "md5Checksum": "",
            }
            return _Response(json.dumps(remote_files[payload["id"]]).encode())

        if method == "PUT" and parsed.query.startswith("session="):
            session_id = urllib.parse.parse_qs(parsed.query)["session"][0]
            session = upload_sessions[session_id]
            content = bytes(request.data or b"")
            session["content"].extend(content)
            payload = session["metadata"]
            remote_files[payload["id"]] = {
                **payload,
                "size": str(len(session["content"])),
                "md5Checksum": hashlib.md5(session["content"]).hexdigest(),
            }
            return _Response(b"{}", status=200)

        raise AssertionError(f"Unexpected mock Google Drive request: {method} {request.full_url} (timeout={timeout})")

    output_client = GoogleDriveOutput(store, _OAuth(), opener=_opener, chunk_size=256 * 1024)
    manifest = {
        "source_video_id": job["source_video_id"],
        "creator_id": DOUYIN_ID,
        "rights": {"status": "approved_for_reup"},
    }
    result = output_client.upload_product(job, str(cover), manifest)

    product = store.get_video_product(job["video_key"])
    artifacts = {item["artifact_type"]: item for item in store.get_job_artifacts(job_id)}
    assert result["connected"] is True
    assert product["status"] == "ready_for_publish"
    assert set(artifacts) == {"final_mp4", "cover", "metadata"}
    assert all(artifact["status"] == "verified" for artifact in artifacts.values())
    assert remote_files[product["final_file_id"]]["name"] == "final.mp4"
    assert remote_files[product["cover_file_id"]]["name"] == "cover.jpg"
    assert remote_files[product["metadata_file_id"]]["name"] == "metadata.json"
    assert all(set(file["parents"]) == {store.get_state(f"drive_reup_job_folder:{job_id}")} for file in remote_files.values() if file.get("name") in {"final.mp4", "cover.jpg", "metadata.json"})
    assert output.is_file()


def test_round3_drive_cursor_inclusive_pagination_and_resume(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "cursor"))
    stamp = "2026-11-29T10:00:00.000Z"

    class OAuth:
        def status(self):
            return {"configured": True, "connected": True}

    drive = GoogleDriveCreatorInput(store, oauth=OAuth(), folder_id="creator_folder_123")
    queries = []

    def api(_method, path, *, query=None):
        if path == "/files/creator_folder_123":
            return {"id": "creator_folder_123", "mimeType": "application/vnd.google-apps.folder"}
        queries.append(query)
        return {"files": [{"id": "same_time", "name": "creator_crawl_bilibili_two.json",
                           "parents": ["creator_folder_123"], "modifiedTime": stamp}],
                "nextPageToken": "p3"}

    drive._api_json = api
    listing = drive.list_creator_files(cursor=stamp, page_token="p2")
    assert listing["next_page_token"] == "p3"
    assert listing["files"][0]["file_id"] == "same_time"
    assert f"modifiedTime >= '{stamp}'" in queries[0]["q"]
    assert queries[0]["pageToken"] == "p2"

    class Client:
        def __init__(self):
            self.calls = []
            self.bad = False
            self.expired = False

        def reload_config(self):
            pass

        def is_configured(self):
            return True

        def list_creator_files(self, *, cursor, limit, page_token):
            self.calls.append((cursor, page_token))
            if self.expired and page_token:
                raise RuntimeError("expired Drive page token")
            if self.bad:
                return {"scope_folder_id": "creator_folder_123", "has_more": False,
                        "files": [{"file_id": "bad", "name": "creator_crawl_bad.json",
                                   "modified_time": "2026-11-29T11:00:00.000Z"}]}
            return {"scope_folder_id": "creator_folder_123", "has_more": page_token is None,
                    "next_page_token": "p2" if page_token is None else None,
                    "files": [{"file_id": "f1" if page_token is None else "f2",
                               "name": "threads_trend_skip.json", "modified_time": stamp}]}

        def download_creator_file(self, _file_id):
            return b"{broken", {}

    client = Client()
    sync = CreatorDriveSyncService(store, client, max_list_pages=1)
    assert sync.sync_now()["status"] == "partial_error"
    assert store.get_state("creator_drive_page_token") == "p2"
    assert store.get_state("creator_drive_cursor") is None
    client.expired = True
    assert sync.sync_now()["status"] == "partial_error"
    assert not store.get_state("creator_drive_page_token")
    assert store.get_state("creator_drive_cursor") is None
    client.expired = False
    assert sync.sync_now()["status"] == "partial_error"
    assert sync.sync_now()["status"] == "completed"
    assert client.calls[-1] == (None, "p2")
    assert store.get_state("creator_drive_cursor") == stamp
    assert not store.get_state("creator_drive_page_token")
    client.bad = True
    assert sync.sync_now()["status"] == "partial_error"
    assert client.calls[-1] == (stamp, None)
    assert store.get_state("creator_drive_cursor") == stamp


def test_round3_partial_metrics_preserve_known_values_and_provenance(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "metrics"))
    request = _create_request(store, "bilibili")
    payload = _full_creator_payload(platform="bilibili", count=1, request_id=request["request_id"])
    store.ingest_creator_json(raw_payload=payload, file_name="original.json", reference_time=REFERENCE_TIME)
    key = "bilibili:BV1A000"
    original = store.get_video(key)
    store.update_video_rights([key], rights_status="approved_for_reup", rights_note="Licensed test")

    partial = _full_creator_payload(platform="bilibili", count=1, request_id=request["request_id"],
                                    crawl_id="muse_partial_metrics")
    partial["crawl_status"] = "partial"
    partial["crawl"].update({"stop_reason": "login_required", "enumeration_status": "complete",
                              "enrichment_status": "partial"})
    partial["stats"].update({"stop_reason": "login_required", "enriched_count": 0,
                              "enrichment_failed_count": 1,
                              "enrichment_failed_ids": [partial["items"][0]["video_id"]]})
    partial["items"][0].update({"views": None, "likes": None, "comments": None, "shares": None,
                                 "favorites": None, "enrichment_level": "list",
                                 "crawled_at": "2026-11-29T11:45:00+08:00"})
    store.ingest_creator_json(raw_payload=partial, file_name="partial.json", reference_time=REFERENCE_TIME)
    retained = store.get_video(key)
    for field in ("views", "likes", "comments", "shares", "favorites", "effective_views", "effective_likes"):
        assert retained[field] == original[field], field
    assert retained["rights_status"] == "approved_for_reup"
    assert retained["rights_note"] == "Licensed test"
    assert retained["filter_status"] == original["filter_status"]
    assert retained["raw_item"]["views"] is None
    assert retained["metric_observations"]["views"]["exact_at"] == original["raw_item"]["crawled_at"]
    assert retained["metric_observations"]["views"]["effective_precision"] == "exact"

    rounded = json.loads(json.dumps(partial))
    rounded["crawl_id"] = "muse_rounded_metrics"
    rounded["items"][0].update({"views_display": "120K", "views_approx": 120000,
                                 "metrics_precision": "display_rounded",
                                 "metrics_source": "api_list",
                                 "crawled_at": "2026-11-29T12:00:00+08:00"})
    store.ingest_creator_json(raw_payload=rounded, file_name="rounded.json", reference_time=REFERENCE_TIME)
    mixed = store.get_video(key)
    assert mixed["views"] == original["views"]
    assert mixed["effective_views"] == 120000
    assert mixed["metric_observations"]["views"]["exact_at"] == original["raw_item"]["crawled_at"]
    assert mixed["metric_observations"]["views"]["effective_at"] == "2026-11-29T12:00:00+08:00"
    assert mixed["metric_observations"]["views"]["effective_precision"] == "display_rounded"

    zero = _full_creator_payload(platform="bilibili", count=1, request_id=request["request_id"],
                                 crawl_id="muse_zero_metric")
    zero["items"][0].update({"views": None, "likes": 0, "crawled_at": "2026-11-29T12:15:00+08:00"})
    store.ingest_creator_json(raw_payload=zero, file_name="zero.json", reference_time=REFERENCE_TIME)
    assert store.get_video(key)["likes"] == 0
    assert store.get_video(key)["effective_likes"] == 0


@pytest.mark.parametrize("reason", ["login_required", "captcha_required", "error", "rate_limited"])
def test_round3_enumeration_complete_enrichment_partial_state_matrix(reason):
    payload = _full_creator_payload(count=2)
    payload["crawl_status"] = "partial"
    payload["crawl"].update({"stop_reason": reason, "enumeration_status": "complete",
                              "enrichment_status": "partial"})
    payload["stats"].update({"stop_reason": reason, "enriched_count": 1,
                              "enrichment_failed_count": 1,
                              "enrichment_failed_ids": [payload["items"][1]["video_id"]]})
    payload["items"][1]["enrichment_level"] = "list"
    parsed = parse_creator_crawl_payload(payload)
    assert parsed["crawl"]["enumeration_status"] == "complete"
    assert parsed["crawl"]["enrichment_status"] == "partial"
    inconsistent = json.loads(json.dumps(payload))
    inconsistent["stats"]["enriched_count"] = 2
    with pytest.raises(CreatorParseError, match="enriched_count"):
        parse_creator_crawl_payload(inconsistent)
    inconsistent = json.loads(json.dumps(payload))
    inconsistent["stats"]["enrichment_failed_ids"] = [payload["items"][0]["video_id"]]
    with pytest.raises(CreatorParseError):
        parse_creator_crawl_payload(inconsistent)


def test_round3_checkpoint_sequence_and_duplicate_incremental(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "checkpoint_order"))
    request = _create_request(store)
    base = _full_creator_payload(count=1, request_id=request["request_id"])
    base["crawl_status"] = "partial"
    base["crawl"].update({"is_checkpoint": True, "checkpoint_seq": 1,
                          "resume": {"last_video_id": base["items"][0]["video_id"]},
                          "stop_reason": "rate_limited"})
    base["stats"]["stop_reason"] = "rate_limited"
    store.ingest_creator_json(raw_payload=base, file_name="ckpt1.json")
    later = json.loads(json.dumps(base))
    later["crawl"]["checkpoint_seq"] = 3
    store.ingest_creator_json(raw_payload=later, file_name="ckpt3.json")
    stale = json.loads(json.dumps(base))
    stale["crawl"]["checkpoint_seq"] = 2
    with pytest.raises(Exception, match="Checkpoint"):
        store.ingest_creator_json(raw_payload=stale, file_name="ckpt2.json")

    final = _full_creator_payload(count=1, request_id=request["request_id"])
    store.ingest_creator_json(raw_payload=final, file_name="final.json")
    after_final = json.loads(json.dumps(base))
    after_final["crawl"]["checkpoint_seq"] = 4
    with pytest.raises(Exception, match="Checkpoint"):
        store.ingest_creator_json(raw_payload=after_final, file_name="ckpt4.json")
    repeated = store.ingest_creator_json(raw_payload=final, file_id="duplicate_final",
                                         file_name="duplicate_final.json")
    assert repeated["videos_inserted"] == 0
    assert len(store.query_videos()) == 1
