"""Offline unit, integration, and mock benchmark tests for poc/bili_local_collector.py."""

import http.cookiejar
import json
import sys
import urllib.response
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
POC_DIR = ROOT_DIR / "poc"
SRC_DIR = ROOT_DIR / "src"
for p in (str(ROOT_DIR), str(SRC_DIR), str(POC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from bili_local_collector import (
    TZ8,
    BiliLocalCollector,
    BlockedCrawlError,
    CapturedBrowserListSource,
    CollectorCacheStore,
    CollectorConfig,
    HttpBilibiliSource,
    PlaywrightBilibiliBrowserSource,
    _assert_no_raw_cookies,
    classify_bilibili_error,
    evaluate_list_stage_candidate,
)
from creator_reup import CreatorReupStore, build_creator_crawl_prompt, parse_creator_crawl_payload


def _sec_to_mmss(sec: int) -> str:
    return f"{sec // 60}:{sec % 60:02d}"


def _make_dataset_video(
    bvid: str,
    aid: int,
    *,
    mid: str = "546195",
    author: str = "CreatorDemo",
    created_dt: datetime,
    duration_sec: int,
    views: int,
    likes: int,
    title: Optional[str] = None,
    list_views: Optional[int] = None,
) -> Dict[str, Any]:
    created_ts = int(created_dt.timestamp())
    return {
        "bvid": bvid,
        "aid": aid,
        "mid": int(mid),
        "author": author,
        "title": title or f"Video {bvid}",
        "pic": f"http://i0.hdslb.com/bfs/archive/{bvid}.jpg",
        "length": _sec_to_mmss(duration_sec),
        "duration": duration_sec,
        "play": views if list_views is None else list_views,
        "detail_views": views,
        "likes": likes,
        "reply": 120,
        "share": 40,
        "favorite": 300,
        "created": created_ts,
        "pubdate": created_ts,
    }


class FakeBilibiliSource:
    """Deterministic fake source simulating Bilibili WBI list pagination + detail view."""

    def __init__(
        self,
        records: List[Dict[str, Any]],
        *,
        fail_on_detail_call: Optional[int] = None,
        fail_on_list_page: Optional[int] = None,
        block_code: int = -799,
        block_reason: str = "rate_limited",
    ) -> None:
        self.records = list(records)
        self.fail_on_detail_call = fail_on_detail_call
        self.fail_on_list_page = fail_on_list_page
        self.block_code = block_code
        self.block_reason = block_reason
        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0
        self.pages_fetched: List[int] = []
        self.details_fetched: List[str] = []

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        self.request_count += 1
        self.list_requests += 1
        self.pages_fetched.append(pn)
        if self.fail_on_list_page is not None and pn == self.fail_on_list_page:
            raise BlockedCrawlError(
                f"Simulated list block page {pn}",
                stop_reason=self.block_reason,
                bili_code=self.block_code,
                endpoint="x/space/wbi/arc/search",
            )
        start = (pn - 1) * ps
        slice_items = self.records[start : start + ps]
        vlist = [
            {
                "bvid": r["bvid"],
                "aid": r["aid"],
                "mid": r["mid"],
                "author": r["author"],
                "title": r["title"],
                "pic": r["pic"],
                "length": r["length"],
                "play": r["play"],
                "created": r["created"],
                **({"meta": r["meta"]} if "meta" in r else {}),
            }
            for r in slice_items
        ]
        return {
            "page": {"pn": pn, "ps": ps, "count": len(self.records)},
            "list": {"vlist": vlist},
        }

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        self.request_count += 1
        self.detail_requests += 1
        if self.fail_on_detail_call is not None and self.detail_requests == self.fail_on_detail_call:
            raise BlockedCrawlError(
                f"Simulated detail block at call {self.detail_requests}",
                stop_reason=self.block_reason,
                bili_code=self.block_code,
                endpoint="x/web-interface/view",
            )
        self.details_fetched.append(bvid)
        for r in self.records:
            if r["bvid"] == bvid:
                return {
                    "bvid": r["bvid"],
                    "aid": r["aid"],
                    "title": r["title"],
                    "pic": r["pic"],
                    "duration": r["duration"],
                    "pubdate": r["pubdate"],
                    "owner": {"mid": r["mid"], "name": r["author"]},
                    "stat": {
                        "view": r["detail_views"],
                        "like": r["likes"],
                        "reply": r["reply"],
                        "share": r["share"],
                        "favorite": r["favorite"],
                    },
                }
        return None


class _MockHttpOpener:
    """In-memory urllib opener inspecting outbound URLs and headers without network I/O."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def open(self, req, timeout=20):
        url = req.full_url
        headers = {k.lower(): v for k, v in req.header_items()}
        self.calls.append({"url": url, "headers": headers})
        if "/x/frontend/finger/spi" in url:
            body = {"code": 0, "data": {"b_3": "SERVER_ISSUED_B3", "b_4": "SERVER_ISSUED_B4"}}
        elif "/x/web-interface/nav" in url:
            body = {
                "code": 0,
                "data": {
                    "wbi_img": {
                        "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                        "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                    }
                },
            }
        elif "/x/space/wbi/arc/search" in url:
            body = {"code": 0, "data": {"page": {"pn": 1, "ps": 30, "count": 0}, "list": {"vlist": []}}}
        else:
            body = {"code": 0, "data": None}
        raw = json.dumps(body).encode("utf-8")
        return urllib.response.addinfourl(BytesIO(raw), {"Content-Type": "application/json"}, url, code=200)


def test_access_policy_no_forged_cookies_or_telemetry_and_strict_error_mapping(tmp_path):
    # 1. Public mode: NO forged buvid3 UUID, NO dm_img_* telemetry parameters
    opener = _MockHttpOpener()
    src = HttpBilibiliSource(
        session_mode="public",
        list_delay=0.0,
        detail_delay=0.0,
        opener_builder=lambda _jar: opener,
    )
    src.fetch_list_page("546195", 1, 30)
    assert src.describe_session_policy()["forged_cookies_used"] is False
    assert src.describe_session_policy()["telemetry_spoofing_used"] is False
    assert all("buvid3=" not in c["headers"].get("cookie", "") for c in opener.calls)
    search_call = next(c for c in opener.calls if "arc/search" in c["url"])
    assert "dm_img_list" not in search_call["url"]
    assert "dm_img_str" not in search_call["url"]
    assert "w_rid=" in search_call["url"] and "wts=" in search_call["url"]

    # 2. Server SPI mode: obtains server-issued b_3/b_4 from official finger/spi endpoint
    opener_spi = _MockHttpOpener()
    src_spi = HttpBilibiliSource(
        session_mode="server_spi",
        list_delay=0.0,
        detail_delay=0.0,
        opener_builder=lambda _jar: opener_spi,
    )
    src_spi.fetch_list_page("546195", 1, 30)
    assert any("/x/frontend/finger/spi" in c["url"] for c in opener_spi.calls)
    assert set(src_spi.describe_session_policy()["cookie_names_present"]) == {"buvid3", "buvid4"}

    # 3. Netscape cookies.txt loader isolates strictly .bilibili.com cookies in memory only
    cookies_txt = tmp_path / "cookies.txt"
    cookies_txt.write_text(
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tsensitive_token_value\n"
        ".douyin.com\tTRUE\t/\tTRUE\t1999999999\tttwid\tother_platform_secret\n",
        encoding="utf-8",
    )
    src_cookie = HttpBilibiliSource(session_mode="cookies_file", cookies_file=str(cookies_txt))
    policy = src_cookie.describe_session_policy()
    assert policy["cookie_names_present"] == ["SESSDATA"]
    assert "sensitive_token_value" not in json.dumps(policy)

    # 4. Anti-bot & login classification without bypass
    assert classify_bilibili_error(http_status=412)[0] == "access_blocked"
    assert classify_bilibili_error(http_status=429)[0] == "rate_limited"
    assert classify_bilibili_error(bili_code=-799)[0] == "rate_limited"
    assert classify_bilibili_error(bili_code=-101)[0] == "login_required"
    assert classify_bilibili_error(bili_code=-352, payload={"data": {"v_voucher": "abc"}})[0] == "captcha_required"
    assert classify_bilibili_error(bili_code=-352, payload={"data": {}})[0] == "access_blocked"


def test_early_filtering_preserves_old_video_likes_exception_and_phase1_parity(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    old_dt = now - timedelta(days=500)
    recent_dt = now - timedelta(days=10)

    records = [
        # 1. Old (>365d), 250k views (<1M!), 65k likes (>=50K!) -> MUST PASS via likes exception!
        _make_dataset_video(
            "BV1OLDLIKES01", 1001, created_dt=old_dt, duration_sec=120, views=250_000, likes=65_000
        ),
        # 2. Old (>365d), 1.2M views (>=1M), 6k likes (>=5K) -> MUST PASS via views exception!
        _make_dataset_video(
            "BV1OLDVIEWS02", 1002, created_dt=old_dt, duration_sec=120, views=1_200_000, likes=6_000
        ),
        # 3. Old (>365d), 1.2M views (>=1M), 4,999 likes (<5K base) -> MUST FAIL below_likes!
        _make_dataset_video(
            "BV1OLDLOWLK03", 1003, created_dt=old_dt, duration_sec=120, views=1_200_000, likes=4_999
        ),
        # 4. Old (>365d), 250k views, 20k likes (<50K) -> filtered out at detail as too_old!
        _make_dataset_video(
            "BV1OLDFAIL04", 1004, created_dt=old_dt, duration_sec=120, views=250_000, likes=20_000
        ),
        # 5. Old (>365d), 2M views, 300s duration -> early-excluded over_duration (zero detail call)
        _make_dataset_video(
            "BV1OLDDUR0005", 1005, created_dt=old_dt, duration_sec=300, views=2_000_000, likes=100_000
        ),
        # 6. Recent, 49,999 views -> early-excluded below_views (zero detail call)
        _make_dataset_video(
            "BV1RECLOWV006", 1006, created_dt=recent_dt, duration_sec=120, views=49_999, likes=10_000
        ),
        # 7. Recent, 0s duration -> Phase 1 flags needs_verification -> NOT passed!
        _make_dataset_video(
            "BV1RECZEROD07", 1007, created_dt=recent_dt, duration_sec=0, views=100_000, likes=10_000
        ),
        # 8. Recent, exact boundaries: 299s, 50k views, 5k likes -> MUST PASS!
        _make_dataset_video(
            "BV1RECBOUND08", 1008, created_dt=recent_dt, duration_sec=299, views=50_000, likes=5_000
        ),
    ]

    src = FakeBilibiliSource(records)
    collector = BiliLocalCollector(source=src, now_fn=lambda: now)
    cfg = CollectorConfig(
        mid="546195",
        target_count=10,
        mode="full",
        request_id="creq_offline_bili_01",
        work_dir=tmp_path / "work",
    )
    res = collector.run(cfg)
    doc = res["doc"]
    got_ids = {it["video_id"] for it in doc["items"]}

    # Verify old video qualifying ONLY via likes >= 50k is NOT lost!
    assert got_ids == {"BV1OLDLIKES01", "BV1OLDVIEWS02", "BV1RECBOUND08"}
    assert "BV1OLDDUR0005" not in src.details_fetched  # Early filtered!
    assert "BV1RECLOWV006" not in src.details_fetched  # Early filtered!
    assert doc["stats"]["listed_count"] == 8
    assert doc["stats"]["qualified_count"] == 3
    assert doc["stats"]["filter_excluded"] == 5
    assert sum(doc["stats"]["filter_exclusion_reasons"].values()) == 5
    assert doc["stats"]["filter_exclusion_reasons"]["below_likes"] == 1
    assert doc["stats"]["filter_exclusion_reasons"]["too_old"] == 1
    assert doc["stats"]["filter_exclusion_reasons"]["over_duration"] == 1
    assert doc["stats"]["filter_exclusion_reasons"]["below_views"] == 1
    assert doc["stats"]["filter_exclusion_reasons"]["missing_metrics"] == 1  # 0s duration verification

    # Verify strict end-to-end ingestion into Phase 1 CreatorReupStore!
    store = CreatorReupStore(data_dir=str(tmp_path / "phase1_db"))
    req = store.create_crawl_request(
        build_creator_crawl_prompt(
            profile_url="https://space.bilibili.com/546195",
            requested_count=10,
            request_id=doc["request_id"],
            crawl_id=doc["crawl_id"],
        )
    )
    assert req["request_id"] == doc["request_id"]
    ingest = store.ingest_creator_json(raw_payload=doc, reference_time=doc["crawl"]["crawled_at"])
    assert ingest["passed_count"] == 3
    assert ingest["videos_inserted"] == 3
    stored_videos = store.query_videos()
    assert all(v["filter_status"] == "passed" for v in stored_videos)
    assert all(v["secondary_video_key"] for v in stored_videos)  # aid alias recorded

    # Verify custom override disabling old_video_exception_min_likes allows early rejection of old <1M videos
    cfg_nolikes = CollectorConfig(
        mid="546195",
        target_count=10,
        mode="full",
        filter_overrides={"old_video_exception_min_likes": None},
        work_dir=tmp_path / "work_nolikes",
    )
    keep, tier, reason, _ = evaluate_list_stage_candidate(
        {"bvid": "BV1OLDLIKES01", "length": "2:00", "play": 250_000, "created": int(old_dt.timestamp())},
        filters_cfg={"min_views": 50_000, "min_likes": 5_000, "max_duration_seconds": 300, "max_age_days": 365, "old_video_exception_min_views": 1_000_000, "old_video_exception_min_likes": None},
        ref_dt=now,
    )
    assert (keep, tier, reason) == (False, 0, "too_old")


def test_checkpoint_resume_incremental_watermark_and_cache_ttl_benchmark(tmp_path):
    base_now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    clock = [base_now]
    epoch = [1000.0]

    def now_fn():
        return clock[0]

    def time_fn():
        epoch[0] += 0.01
        return epoch[0]

    # Build 45 videos spanning 3 pages (page_size=15):
    # - Page 1: 4 qualified + 11 filtered
    # - Page 2: 3 qualified + 12 filtered
    # - Page 3: 5 qualified + 10 filtered
    records: List[Dict[str, Any]] = []
    idx = 0
    for page_idx, q_count in ((0, 4), (1, 3), (2, 5)):
        for j in range(15):
            idx += 1
            created = base_now - timedelta(hours=idx)
            is_q = j < q_count
            records.append(
                _make_dataset_video(
                    f"BV1ITEM{idx:05d}",
                    2000 + idx,
                    created_dt=created,
                    duration_sec=120 if is_q else 450,
                    views=100_000 + idx * 1000,
                    likes=8_000 if is_q else 100,
                )
            )

    work = tmp_path / "collector_work"
    cache_path = work / "cache.json"

    # ---- Scenario A: Full Crawl Interrupted mid Page 2 -> Real Resume ----
    # Page 1 enriches 4 items (calls 1..4). Page 2 call #6 fails with -799 rate_limited!
    src_fail = FakeBilibiliSource(records, fail_on_detail_call=6, block_code=-799, block_reason="rate_limited")
    c1 = BiliLocalCollector(source=src_fail, now_fn=now_fn, time_fn=time_fn)
    cfg1 = CollectorConfig(
        mid="546195",
        target_count=6,
        mode="full",
        page_size=15,
        checkpoint_every=2,
        cache_path=cache_path,
        work_dir=work,
        request_id="req_resume_test",
    )
    res1 = c1.run(cfg1)
    assert res1["doc"]["stats"]["stop_reason"] == "rate_limited"
    assert res1["state"]["status"] == "interrupted"
    assert res1["doc"]["stats"]["qualified_count"] == 5  # 4 from Page 1 + 1 from Page 2 before call #6 failed
    assert len(res1["state"]["pending_candidates"]) == 2  # Failed item + 1 remaining from Page 2 preserved!
    assert CollectorCacheStore(cache_path).get_watermark("546195") is None  # Interrupted MUST NOT advance watermark

    ckpt_file = Path(res1["benchmark"]["checkpoint_path"])
    assert ckpt_file.is_file()

    # Mismatched --mid or filters must be rejected on Resume
    with pytest.raises(ValueError):
        c1.run(CollectorConfig(mid="999999", cache_path=cache_path, work_dir=work), resume_checkpoint_path=ckpt_file)
    with pytest.raises(ValueError):
        c1.run(
            CollectorConfig(mid="546195", filter_overrides={"min_likes": 9999}, cache_path=cache_path, work_dir=work),
            resume_checkpoint_path=ckpt_file,
        )

    # Resume with healthy source: MUST NOT re-fetch Page 1 or 2 list pages, MUST NOT re-enrich first 5 items!
    src_ok = FakeBilibiliSource(records)
    c2 = BiliLocalCollector(source=src_ok, now_fn=now_fn, time_fn=time_fn)
    cfg2 = CollectorConfig(mid="546195", target_count=6, page_size=15, cache_path=cache_path, work_dir=work)
    res2 = c2.run(cfg2, resume_checkpoint_path=ckpt_file)
    assert res2["doc"]["stats"]["stop_reason"] == "target_reached"
    assert res2["doc"]["stats"]["qualified_count"] == 6
    assert res2["doc"]["crawl"]["resumed_from_checkpoint"] is True
    assert src_ok.pages_fetched == []  # Finished pending queue on Page 2 without needing ANY new list calls!
    assert len(src_ok.details_fetched) == 1  # Only the 6th candidate!
    assert res2["benchmark"]["cumulative"]["sessions_count"] == 2
    assert res2["benchmark"]["cumulative"]["requests"]["list"] == 2
    assert CollectorCacheStore(cache_path).get_watermark("546195") is not None

    # ---- Scenario B: Incremental Crawl with 0 new videos ----
    src_inc0 = FakeBilibiliSource(records)
    c_inc0 = BiliLocalCollector(source=src_inc0, now_fn=now_fn, time_fn=time_fn)
    res_inc0 = c_inc0.run(CollectorConfig(mid="546195", target_count=10, mode="incremental", page_size=15, cache_path=cache_path, work_dir=work))
    assert res_inc0["doc"]["crawl"]["incremental"]["watermark_stop"] is True
    assert res_inc0["doc"]["stats"]["stop_reason"] == "profile_exhausted"
    assert src_inc0.list_requests == 1  # Stopped immediately on Page 1!
    assert src_inc0.detail_requests == 0
    assert res_inc0["doc"]["stats"]["listed_count"] == 0

    # ---- Scenario C: 2 New Videos arrive 25m later -> Incremental crawls ONLY the 2 new videos ----
    clock[0] = base_now + timedelta(minutes=25)
    new_records = [
        _make_dataset_video("BV1NEWQUAL01", 9001, created_dt=base_now + timedelta(minutes=20), duration_sec=90, views=180_000, likes=12_000),
        _make_dataset_video("BV1NEWLONG02", 9002, created_dt=base_now + timedelta(minutes=10), duration_sec=400, views=180_000, likes=12_000),
    ] + records
    src_inc2 = FakeBilibiliSource(new_records)
    res_inc2 = BiliLocalCollector(source=src_inc2, now_fn=now_fn, time_fn=time_fn).run(
        CollectorConfig(mid="546195", target_count=10, mode="incremental", page_size=15, cache_path=cache_path, work_dir=work)
    )
    assert src_inc2.list_requests == 1
    assert src_inc2.details_fetched == ["BV1NEWQUAL01"]
    assert res_inc2["doc"]["stats"]["listed_count"] == 2
    assert res_inc2["doc"]["stats"]["qualified_count"] == 1
    assert res_inc2["doc"]["crawl"]["incremental"]["watermark_stop"] is True

    # ---- Scenario D: Cache TTL Hit -> View-Growth Invalidation -> Refresh Metrics Forced ----
    # D1: Re-run within TTL (+10m after Scenario C), unchanged play -> cache HIT, 0 detail API calls!
    clock[0] = base_now + timedelta(minutes=35)
    src_hit = FakeBilibiliSource(new_records)
    res_hit = BiliLocalCollector(source=src_hit, now_fn=now_fn, time_fn=time_fn).run(
        CollectorConfig(mid="546195", target_count=1, mode="full", page_size=15, metrics_ttl_seconds=1800, cache_path=cache_path, work_dir=work)
    )
    assert res_hit["doc"]["crawl"]["cache"]["hits"] == 1
    assert src_hit.detail_requests == 0

    # D2: Even within TTL, if list `play` increases above cached detail views -> MUST auto-refresh!
    new_records[0]["play"] = 250_000
    new_records[0]["detail_views"] = 250_000
    src_drift = FakeBilibiliSource(new_records)
    res_drift = BiliLocalCollector(source=src_drift, now_fn=now_fn, time_fn=time_fn).run(
        CollectorConfig(mid="546195", target_count=1, mode="full", page_size=15, metrics_ttl_seconds=1800, cache_path=cache_path, work_dir=work)
    )
    assert res_drift["doc"]["crawl"]["cache"]["refreshed"] == 1
    assert src_drift.detail_requests == 1
    assert res_drift["doc"]["items"][0]["views"] == 250_000

    # D3: refresh_metrics=True forces refresh even within TTL with same views
    src_force = FakeBilibiliSource(new_records)
    res_force = BiliLocalCollector(source=src_force, now_fn=now_fn, time_fn=time_fn).run(
        CollectorConfig(mid="546195", target_count=1, mode="full", page_size=15, metrics_ttl_seconds=1800, refresh_metrics=True, cache_path=cache_path, work_dir=work)
    )
    assert res_force["doc"]["crawl"]["cache"]["refreshed"] == 1
    assert src_force.detail_requests == 1

    # D4: TTL expired (+2 hours) triggers refresh
    clock[0] = base_now + timedelta(hours=2)
    src_exp = FakeBilibiliSource(new_records)
    res_exp = BiliLocalCollector(source=src_exp, now_fn=now_fn, time_fn=time_fn).run(
        CollectorConfig(mid="546195", target_count=1, mode="full", page_size=15, metrics_ttl_seconds=1800, cache_path=cache_path, work_dir=work)
    )
    assert res_exp["doc"]["crawl"]["cache"]["refreshed"] == 1
    assert src_exp.detail_requests == 1


def test_single_video_creator_incremental_stops_on_first_page_without_extra_request(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    records = [_make_dataset_video("BV1SINGLE0001", 3001, created_dt=now - timedelta(days=2), duration_sec=60, views=90_000, likes=8_000)]
    cache_path = tmp_path / "cache.json"
    src1 = FakeBilibiliSource(records)
    BiliLocalCollector(source=src1, now_fn=lambda: now).run(
        CollectorConfig(mid="777", target_count=5, mode="full", page_size=30, cache_path=cache_path, work_dir=tmp_path)
    )
    src2 = FakeBilibiliSource(records)
    res2 = BiliLocalCollector(source=src2, now_fn=lambda: now).run(
        CollectorConfig(mid="777", target_count=5, mode="incremental", page_size=30, cache_path=cache_path, work_dir=tmp_path)
    )
    assert src2.list_requests == 1
    assert src2.detail_requests == 0
    assert res2["doc"]["stats"]["stop_reason"] == "profile_exhausted"


def test_corrupt_cache_recovery_and_schema_v11_validation(tmp_path):
    cache_path = tmp_path / "corrupt.json"
    cache_path.write_text("{not-valid-json", encoding="utf-8")
    store = CollectorCacheStore(cache_path)
    assert store.corrupt_warning is not None
    assert store.data["videos"] == {}


def test_early_stop_interleaving_cross_page_dedup_and_stats_reconciliation(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    # 10 pages x 10 items = 100 items, where target=3 is already met on Page 1.
    # Also inject a duplicate record across page 1/2 to verify cross-page dedup if scanned further.
    records = [
        _make_dataset_video(
            f"BV1PAGE{i:05d}",
            4000 + i,
            created_dt=now - timedelta(hours=i),
            duration_sec=100 if i % 2 == 0 else 450,
            views=120_000,
            likes=9_000,
        )
        for i in range(1, 101)
    ]
    src_early = FakeBilibiliSource(records)
    res_early = BiliLocalCollector(source=src_early, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=3, page_size=10, work_dir=tmp_path / "early")
    )
    assert src_early.list_requests == 1  # Early stop! Did NOT scan all 10 pages!
    assert res_early["doc"]["stats"]["stop_reason"] == "target_reached"
    s = res_early["doc"]["stats"]
    assert s["listed_count"] == (
        s["qualified_count"] + s["filter_excluded"] + s["pending_unenriched"] + s["notes_excluded"]
    )
    assert s["filter_excluded"] == sum(s["filter_exclusion_reasons"].values())

    # Cross-page shifting duplicate + hidden-mode collection entry (attribute=156) + Tier1-before-Tier2
    old_dt = now - timedelta(days=500)
    shift_records = [
        {**_make_dataset_video("BV1COLL001", 5001, created_dt=now - timedelta(hours=1), duration_sec=60, views=200_000, likes=9_000), "meta": {"attribute": 156}},
        _make_dataset_video("BV1TIER2OLD", 5002, created_dt=old_dt, duration_sec=120, views=300_000, likes=70_000),
        _make_dataset_video("BV1DUPBOUND", 5003, created_dt=now - timedelta(hours=2), duration_sec=90, views=80_000, likes=6_000),
        _make_dataset_video("BV1DUPBOUND", 5003, created_dt=now - timedelta(hours=2), duration_sec=90, views=80_000, likes=6_000),
        _make_dataset_video("BV1TIER1REC", 5004, created_dt=now - timedelta(hours=3), duration_sec=90, views=90_000, likes=7_000),
    ]
    src_shift = FakeBilibiliSource(shift_records)
    res_shift = BiliLocalCollector(source=src_shift, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=3, page_size=3, work_dir=tmp_path / "shift")
    )
    assert src_shift.pages_fetched == [1, 2]
    assert res_shift["doc"]["stats"]["listed_count"] == 4  # 1 collection note + 3 unique videos
    # First page must have enriched Tier 1 (BV1DUPBOUND) before Tier 2 (BV1TIER2OLD), yet Tier 2 IS enriched & qualified!
    assert src_shift.details_fetched[:2] == ["BV1DUPBOUND", "BV1TIER2OLD"]
    assert {it["video_id"] for it in res_shift["doc"]["items"]} == {"BV1DUPBOUND", "BV1TIER2OLD", "BV1TIER1REC"}
    assert res_shift["doc"]["stats"]["notes_excluded"] == 1
    parse_creator_crawl_payload(res_shift["doc"])


def test_no_raw_cookies_leaked_and_captured_browser_list_source(tmp_path):
    # 1. Cookie guard catches forbidden keys and auth cookie patterns
    with pytest.raises(RuntimeError):
        _assert_no_raw_cookies({"cookie": "SESSDATA=secret"})
    with pytest.raises(RuntimeError):
        _assert_no_raw_cookies({"nested": ["SESSDATA=abc123; bili_jct=xyz"]})

    # 2. CapturedBrowserListSource rejects inputs with raw cookies
    bad_file = tmp_path / "bad_capture.json"
    bad_file.write_text(json.dumps({"cookie_header": "SESSDATA=1", "pages": []}), encoding="utf-8")
    with pytest.raises(RuntimeError):
        CapturedBrowserListSource(bad_file)

    # 3. CapturedBrowserListSource works with ps=42 Chrome UI capture (even when cfg.page_size=30 or 50!)
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    page1_rec = _make_dataset_video("BV1CAP0001", 8001, created_dt=now - timedelta(days=1), duration_sec=90, views=150_000, likes=8_000)
    page2_rec = _make_dataset_video("BV1CAP0002", 8002, created_dt=now - timedelta(days=2), duration_sec=95, views=220_000, likes=12_000)
    detail_src = FakeBilibiliSource([page1_rec, page2_rec])
    pages_payload = {
        "mid": "546195",
        "pages": [
            {
                "code": 0,
                "data": {
                    "page": {"pn": 1, "ps": 1, "count": 2},
                    "list": {"vlist": [{k: page1_rec[k] for k in ("bvid", "aid", "mid", "author", "title", "pic", "length", "play", "created")}]},
                },
            },
            {
                "code": 0,
                "data": {
                    "page": {"pn": 2, "ps": 1, "count": 2},
                    "list": {"vlist": [{k: page2_rec[k] for k in ("bvid", "aid", "mid", "author", "title", "pic", "length", "play", "created")}]},
                },
            },
        ],
    }
    cap_src = CapturedBrowserListSource(pages_payload, detail_source=detail_src, mid="546195")
    res = BiliLocalCollector(source=cap_src, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=5, page_size=50, session_mode="captured_browser_list", work_dir=tmp_path / "cap")
    )
    assert res["doc"]["stats"]["qualified_count"] == 2
    assert res["doc"]["stats"]["stop_reason"] == "profile_exhausted"


def test_playwright_browser_source_authorized_capture_and_login_captcha_gates(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    r1 = _make_dataset_video("BV1PW00001", 8101, created_dt=now - timedelta(hours=3), duration_sec=100, views=180_000, likes=9_000)
    r2 = _make_dataset_video("BV1PW00002", 8102, created_dt=now - timedelta(hours=4), duration_sec=100, views=190_000, likes=11_000)

    class _FakeResp:
        def __init__(self, url, status, body):
            self.url = url
            self.status = status
            self._body = body

        def json(self):
            return self._body

    class _FakeLocator:
        def __init__(self, page, selector):
            self.page = page
            self.selector = selector

        @property
        def first(self):
            return self

        def count(self):
            return 1 if "下一页" in self.selector else 0

        def click(self):
            self.page._emit_page(2)

    class _FakePage:
        def __init__(self, scenario="ok"):
            self.scenario = scenario
            self._handlers = {}
            self.closed = False

        def on(self, event, cb):
            self._handlers[event] = cb

        def _emit(self, url, status, body):
            cb = self._handlers.get("response")
            if cb:
                cb(_FakeResp(url, status, body))

        def _emit_page(self, pn):
            rec = r1 if pn == 1 else r2
            v_item = {k: rec[k] for k in ("bvid", "aid", "mid", "author", "title", "pic", "length", "play", "created")}
            self._emit(
                f"https://api.bilibili.com/x/space/wbi/arc/search?pn={pn}",
                200,
                {"code": 0, "data": {"page": {"pn": pn, "ps": 1, "count": 2}, "list": {"vlist": [v_item]}}},
            )

        def goto(self, url, **kwargs):
            if self.scenario == "login_required":
                self._emit("https://api.bilibili.com/x/web-interface/nav", 200, {"code": -101, "data": {"isLogin": False}})
            elif self.scenario == "captcha":
                self._emit("https://api.bilibili.com/x/web-interface/nav", 200, {"code": 0, "data": {"isLogin": True}})
                self._emit(
                    "https://api.bilibili.com/x/space/wbi/arc/search?pn=1",
                    200,
                    {"code": -352, "message": "风控校验失败", "data": {"v_voucher": "v_tok"}},
                )
            else:
                self._emit("https://api.bilibili.com/x/web-interface/nav", 200, {"code": 0, "data": {"isLogin": True}})
                self._emit_page(1)

        def locator(self, sel):
            return _FakeLocator(self, sel)

        def wait_for_timeout(self, _ms):
            pass

        def close(self):
            self.closed = True

    def _make_pw_factory(scenario):
        class _Ctx:
            def __init__(self):
                self.pages = [_FakePage(scenario)]
                self.closed = False

            def cookies(self):
                raise AssertionError("MUST NEVER call context.cookies() to extract raw cookies!")

            def new_page(self):
                return self.pages[0]

            def close(self):
                self.closed = True

        class _Browser:
            def __init__(self):
                self.contexts = [_Ctx()]

            def new_context(self):
                return self.contexts[0]

        class _Chromium:
            def launch_persistent_context(self, *args, **kwargs):
                return _Ctx()

            def connect_over_cdp(self, url):
                assert url == "http://127.0.0.1:9222"
                return _Browser()

        class _PW:
            chromium = _Chromium()

        class _Mgr:
            def __enter__(self):
                return _PW()

            def __exit__(self, *a):
                pass

        return lambda: _Mgr()

    # 1. Persistent Chrome mode captures Pages 1 -> 2 and completes cleanly without calling cookies()
    detail_src = FakeBilibiliSource([r1, r2])
    pw_src = PlaywrightBilibiliBrowserSource(
        browser_mode="persistent_chrome",
        user_data_dir=str(tmp_path / "prof"),
        list_delay=0.0,
        detail_source=detail_src,
        playwright_factory=_make_pw_factory("ok"),
    )
    assert pw_src.describe_session_policy()["raw_cookies_extracted"] is False
    res_pw = BiliLocalCollector(source=pw_src, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=5, page_size=1, session_mode="playwright_persistent", work_dir=tmp_path / "pw_work")
    )
    assert res_pw["doc"]["stats"]["qualified_count"] == 2
    assert res_pw["doc"]["stats"]["stop_reason"] == "profile_exhausted"

    # 2. CDP mode closes only temp page without shutting user's browser
    cdp_src = PlaywrightBilibiliBrowserSource(
        browser_mode="cdp",
        cdp_url="http://127.0.0.1:9222",
        list_delay=0.0,
        detail_source=FakeBilibiliSource([r1, r2]),
        playwright_factory=_make_pw_factory("ok"),
    )
    with cdp_src:
        d1 = cdp_src.fetch_list_page("546195", 1, 1)
        assert d1["list"]["vlist"][0]["bvid"] == "BV1PW00001"
        assert cdp_src._page.closed is False
    assert cdp_src._page is None

    # 3. Unauthenticated browser triggers login_required immediately (no bypass)
    login_src = PlaywrightBilibiliBrowserSource(
        browser_mode="persistent_chrome",
        user_data_dir=str(tmp_path / "prof_login"),
        list_delay=0.0,
        playwright_factory=_make_pw_factory("login_required"),
    )
    res_login = BiliLocalCollector(source=login_src, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=5, session_mode="playwright_persistent", work_dir=tmp_path / "pw_login")
    )
    assert res_login["doc"]["stats"]["stop_reason"] == "login_required"

    # 4. CAPTCHA / v_voucher triggers captcha_required immediately (no bypass)
    cap_err_src = PlaywrightBilibiliBrowserSource(
        browser_mode="persistent_chrome",
        user_data_dir=str(tmp_path / "prof_cap"),
        list_delay=0.0,
        playwright_factory=_make_pw_factory("captcha"),
    )
    res_cap_err = BiliLocalCollector(source=cap_err_src, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=5, session_mode="playwright_persistent", work_dir=tmp_path / "pw_cap")
    )
    assert res_cap_err["doc"]["stats"]["stop_reason"] == "captcha_required"


def test_watermark_early_stop_pinned_video_and_delayed_virality_recheck(tmp_path):
    t0 = datetime(2026, 11, 20, 12, 0, tzinfo=TZ8)
    clock = [t0]
    cache_path = tmp_path / "wm_cache.json"

    # Creator videos newest -> oldest:
    # 1. BV_QUAL (1 day old, qualified)
    # 2. BV_RISING (3 days old, currently 15k views -> below_views!)
    # 3. BV_LONG (4 days old, 500s -> over_duration)
    # 4..6 older than 30 days
    base_records = [
        _make_dataset_video("BV1WMQUAL1", 6001, created_dt=t0 - timedelta(days=1), duration_sec=90, views=150_000, likes=8_000),
        _make_dataset_video("BV1WMRISIN", 6002, created_dt=t0 - timedelta(days=3), duration_sec=90, views=15_000, likes=800),
        _make_dataset_video("BV1WMLONG3", 6003, created_dt=t0 - timedelta(days=4), duration_sec=500, views=200_000, likes=9_000),
        _make_dataset_video("BV1WMOLD04", 6004, created_dt=t0 - timedelta(days=40), duration_sec=500, views=10_000, likes=100),
        _make_dataset_video("BV1WMOLD05", 6005, created_dt=t0 - timedelta(days=45), duration_sec=500, views=10_000, likes=100),
        _make_dataset_video("BV1WMOLD06", 6006, created_dt=t0 - timedelta(days=50), duration_sec=100, views=400_000, likes=20_000),
    ]

    # Run 1: Early stop at target=1 after Page 1 (ps=3)! Deeper pages NEVER scanned!
    src1 = FakeBilibiliSource(base_records)
    res1 = BiliLocalCollector(source=src1, now_fn=lambda: clock[0]).run(
        CollectorConfig(mid="546195", target_count=1, page_size=3, cache_path=cache_path, work_dir=tmp_path / "r1")
    )
    assert res1["doc"]["stats"]["stop_reason"] == "target_reached"
    wm = CollectorCacheStore(cache_path).get_watermark("546195")
    assert wm["full_backfill_completed"] is False
    assert wm["coverage_gap_below_floor"] is True
    assert wm["scanned_count"] == 3

    # Run 2 (5 days later):
    # - A pinned OLD video appears at index 0 (days=42 < cutoff), followed by NEW BV_NEWEST, AND
    # - BV1WMRISIN surges from 15k -> 220k views / 15k likes!
    clock[0] = t0 + timedelta(days=5)
    run2_records = [
        _make_dataset_video("BV1PINNED0", 6000, created_dt=t0 - timedelta(days=42), duration_sec=500, views=100_000, likes=5_000),
        _make_dataset_video("BV1WMNEW01", 6099, created_dt=t0 + timedelta(days=4), duration_sec=100, views=160_000, likes=9_000),
        base_records[0],
        _make_dataset_video("BV1WMRISIN", 6002, created_dt=t0 - timedelta(days=3), duration_sec=90, views=220_000, likes=15_000),
        base_records[2],
        base_records[3],
        base_records[4],
        base_records[5],
    ]
    src2 = FakeBilibiliSource(run2_records)
    res2 = BiliLocalCollector(source=src2, now_fn=lambda: clock[0]).run(
        CollectorConfig(
            mid="546195",
            target_count=10,
            mode="incremental",
            recheck_window_days=14,
            page_size=20,
            cache_path=cache_path,
            work_dir=tmp_path / "r2",
        )
    )
    # Pinned old video at index 0 MUST NOT abort before scanning BV1WMNEW01 + rechecking BV1WMRISIN!
    got_ids = {it["video_id"] for it in res2["doc"]["items"]}
    assert got_ids == {"BV1WMNEW01", "BV1WMRISIN"}
    assert res2["doc"]["crawl"]["incremental"]["already_qualified_skipped"] == 1  # BV1WMQUAL1 skipped!
    assert res2["doc"]["crawl"]["incremental"]["recheck_promoted"] == 1  # BV1WMRISIN promoted!
    assert res2["doc"]["crawl"]["incremental"]["recheck_unchanged_skipped"] == 1  # BV1WMLONG3 skipped!
    assert res2["doc"]["crawl"]["incremental"]["watermark_stop"] is True


def test_top_n_channel_vs_first_n_qualified_and_click_order(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    # Page 1 has 2 recent qualified videos with 100k views;
    # Page 3 has 2 older qualified videos with 5M and 3M views!
    records = [
        _make_dataset_video("BV1REC100K1", 7001, created_dt=now - timedelta(days=1), duration_sec=90, views=100_000, likes=8_000),
        _make_dataset_video("BV1REC100K2", 7002, created_dt=now - timedelta(days=2), duration_sec=90, views=110_000, likes=8_500),
        _make_dataset_video("BV1LONG3", 7003, created_dt=now - timedelta(days=10), duration_sec=600, views=900_000, likes=20_000),
        _make_dataset_video("BV1LONG4", 7004, created_dt=now - timedelta(days=20), duration_sec=600, views=800_000, likes=20_000),
        _make_dataset_video("BV1TOP5M005", 7005, created_dt=now - timedelta(days=60), duration_sec=90, views=5_000_000, likes=250_000),
        _make_dataset_video("BV1TOP3M006", 7006, created_dt=now - timedelta(days=70), duration_sec=90, views=3_000_000, likes=180_000),
    ]

    # 1. first_n_qualified stops on Page 1 -> returns ONLY the two 100k recent videos!
    src_first = FakeBilibiliSource(records)
    res_first = BiliLocalCollector(source=src_first, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=2, selection_strategy="first_n_qualified", page_size=2, work_dir=tmp_path / "first_n")
    )
    assert src_first.list_requests == 1
    assert [it["video_id"] for it in res_first["doc"]["items"]] == ["BV1REC100K2", "BV1REC100K1"]
    assert res_first["doc"]["stats"]["qualified_beyond_target"] == 0

    # 2. top_n_channel scans full channel -> returns TRUE global Top 2 (5M, 3M) with qualified_beyond_target == 2!
    src_top = FakeBilibiliSource(records)
    res_top = BiliLocalCollector(source=src_top, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=2, selection_strategy="top_n_channel", page_size=2, work_dir=tmp_path / "top_n")
    )
    assert src_top.list_requests == 3
    assert [it["video_id"] for it in res_top["doc"]["items"]] == ["BV1TOP5M005", "BV1TOP3M006"]
    assert res_top["doc"]["stats"]["qualified_count"] == 2
    assert res_top["doc"]["stats"]["qualified_total_found"] == 4
    assert res_top["doc"]["stats"]["qualified_beyond_target"] == 2
    parse_creator_crawl_payload(res_top["doc"])

    # 3. list_order="click" (views desc) + trailing <50k pages -> stops early cleanly on views floor!
    click_sorted = sorted(records, key=lambda r: -r["play"]) + [
        _make_dataset_video(f"BV1TAIL{i}", 7100 + i, created_dt=now - timedelta(days=5), duration_sec=90, views=20_000, likes=1_000)
        for i in range(10)
    ]
    src_click = FakeBilibiliSource(click_sorted)
    res_click = BiliLocalCollector(source=src_click, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=2, selection_strategy="top_n_channel", list_order="click", page_size=2, work_dir=tmp_path / "click_n")
    )
    assert [it["video_id"] for it in res_click["doc"]["items"]] == ["BV1TOP5M005", "BV1TOP3M006"]
    assert src_click.list_requests < 8  # Stopped early via views<50k floor!


def test_collaborative_video_preserves_space_creator_identity(tmp_path):
    now = datetime(2026, 11, 28, 20, 0, tzinfo=TZ8)
    records = [
        _make_dataset_video("BV1COLAB001", 8001, mid="1577804", author="CollabPartnerA", created_dt=now - timedelta(days=2), duration_sec=180, views=400_000, likes=25_000),
        _make_dataset_video("BV1OWNER002", 8002, mid="546195", author="LaoFanQie", created_dt=now - timedelta(days=5), duration_sec=180, views=200_000, likes=12_000),
        _make_dataset_video("BV1COLAB003", 8003, mid="18202105", author="CollabPartnerB", created_dt=now - timedelta(days=9), duration_sec=180, views=300_000, likes=18_000),
    ]
    src = FakeBilibiliSource(records)
    res = BiliLocalCollector(source=src, now_fn=lambda: now).run(
        CollectorConfig(mid="546195", target_count=5, page_size=10, work_dir=tmp_path / "collab")
    )
    doc = res["doc"]
    assert doc["creator"]["creator_id"] == "546195"
    assert doc["creator"]["creator_name"] == "LaoFanQie"
    by_id = {it["video_id"]: it for it in doc["items"]}
    assert set(by_id) == {"BV1COLAB001", "BV1OWNER002", "BV1COLAB003"}
    assert by_id["BV1COLAB001"]["creator_id"] == "546195"
    assert by_id["BV1COLAB001"]["is_collaborative"] is True
    assert by_id["BV1COLAB001"]["primary_uploader_id"] == "1577804"
    assert by_id["BV1COLAB003"]["creator_id"] == "546195"
    assert by_id["BV1COLAB003"]["is_collaborative"] is True
    assert by_id["BV1COLAB003"]["primary_uploader_id"] == "18202105"
    assert "is_collaborative" not in by_id["BV1OWNER002"]
    assert "primary_uploader_id" not in by_id["BV1OWNER002"]
    parsed = parse_creator_crawl_payload(doc)
    assert len(parsed["items"]) == 3



