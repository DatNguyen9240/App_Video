#!/usr/bin/env python3
"""Creator-Profile-Direct Benchmark Runner for Standalone Bilibili Local Collector.

Uses:
1. Authentic logged-in Chrome DevTools Space `arc/search` captures (zero raw cookies stored)
   from 3 diverse Bilibili creators (546195, 280793434, 517327498).
2. LIVE `HttpBilibiliSource(session_mode="server_spi")` Detail API calls (`x/web-interface/view`).
3. Temp `CreatorReupStore` SQLite ingestion verification (does not touch production DB).
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
POC_DIR = Path(__file__).resolve().parent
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
    _assert_no_raw_cookies,
)
from creator_reup import CreatorReupStore, parse_creator_crawl_payload

DEFAULT_CAPTURES_DIR = Path(
    r"C:\Users\LEGION\.gemini\antigravity\brain\aaffa659-88d3-4fc9-81ce-487ea40bcf71\scratch\bili_profile_captures"
)


class _InterruptibleDetailHttpSource(HttpBilibiliSource):
    """Permits simulated rate-limit pause before the N-th live detail request for Resume verification."""

    def __init__(self, *, fail_on_detail_call: Optional[int] = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.fail_on_detail_call = fail_on_detail_call

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        next_call = self.detail_requests + 1
        if self.fail_on_detail_call is not None and next_call == self.fail_on_detail_call:
            raise BlockedCrawlError(
                f"Simulated -799 pause before live detail call #{next_call}",
                stop_reason="rate_limited",
                bili_code=-799,
                endpoint="x/web-interface/view",
            )
        return super().fetch_detail(bvid)


class _ControlledMemorySource:
    """Controlled snapshot source for delayed-virality + pinned-video transition checks."""

    def __init__(self, pages_vlist: List[List[Dict[str, Any]]], detail_by_bvid: Dict[str, Dict[str, Any]]) -> None:
        self.pages_vlist = pages_vlist
        self.detail_by_bvid = detail_by_bvid
        self.total_count = sum(len(p) for p in pages_vlist)
        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        self.request_count += 1
        self.list_requests += 1
        idx = int(pn) - 1
        vlist = deepcopy(self.pages_vlist[idx]) if 0 <= idx < len(self.pages_vlist) else []
        return {"page": {"pn": int(pn), "ps": 42, "count": self.total_count}, "list": {"vlist": vlist}}

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        self.request_count += 1
        self.detail_requests += 1
        d = self.detail_by_bvid.get(bvid)
        return deepcopy(d) if d is not None else None


def _load_capture_files(captures_dir: Path, filenames: List[str]) -> Dict[str, Any]:
    pages: List[Dict[str, Any]] = []
    for fname in filenames:
        fpath = captures_dir / fname
        if not fpath.is_file():
            raise FileNotFoundError(f"Thiếu file capture Space profile bắt buộc: {fpath}")
        obj = json.loads(fpath.read_text(encoding="utf-8"))
        _assert_no_raw_cookies(obj, context=f"load_capture_{fname}")
        pages.append(obj)
    return {"pages": pages}


def _verify_phase1_store_ingest(doc: Dict[str, Any], store_dir: Path, label: str) -> Dict[str, Any]:
    parse_creator_crawl_payload(doc)
    store = CreatorReupStore(data_dir=str(store_dir))
    mid = str(doc["creator"]["creator_id"])
    store.create_crawl_request(
        {
            "request_id": doc["request_id"],
            "crawl_id": doc["crawl_id"],
            "platform": "bilibili",
            "profile_url": f"https://space.bilibili.com/{mid}",
            "creator_id": mid,
            "creator_name": doc["creator"].get("creator_name"),
            "requested_count": doc["stats"]["target_count"],
            "filters": {},
            "prompt_text": f"Local collector benchmark verification for {mid}",
        }
    )
    res = store.ingest_creator_json(
        raw_payload=doc,
        file_name=f"{label}.json",
        source_kind="manual",
        request_id=doc["request_id"],
        crawl_id=doc["crawl_id"],
    )
    return {
        "schema_v11_valid": True,
        "valid_videos_count": res["valid_videos_count"],
        "videos_inserted": res["videos_inserted"],
        "passed_count": res["passed_count"],
    }


def _summarize_doc_items(doc: Dict[str, Any], *, ref_now: datetime) -> Dict[str, Any]:
    items = doc.get("items") or []
    old_exc = 0
    collab = 0
    out_items = []
    cutoff_ts = ref_now.timestamp() - 365 * 86400
    for it in items:
        is_collab = bool(it.get("is_collaborative"))
        if is_collab:
            collab += 1
        pub_dt = datetime.fromisoformat(str(it["published_at"]))
        is_old = pub_dt.timestamp() < cutoff_ts
        if is_old:
            old_exc += 1
        out_items.append(
            {
                "video_id": it["video_id"],
                "title": it["title"],
                "views": it["views"],
                "likes": it["likes"],
                "duration_seconds": it["duration_seconds"],
                "published_at": it["published_at"],
                "is_old_over_365d": is_old,
                "is_collaborative": is_collab,
                "primary_uploader_id": it.get("primary_uploader_id"),
            }
        )
    return {
        "qualified_returned": len(items),
        "qualified_total_found": doc["stats"]["qualified_total_found"],
        "qualified_beyond_target": doc["stats"]["qualified_beyond_target"],
        "old_exception_count": old_exc,
        "collaborative_count": collab,
        "items": out_items,
    }


def run_benchmark(captures_dir: Path, tmp_dir: Path) -> Dict[str, Any]:
    ref_now = datetime.now(TZ8)
    raw_files = {
        "546195_pub_1": _load_capture_files(captures_dir, ["546195_pubdate_p1.json"]),
        "546195_pub_12": _load_capture_files(captures_dir, ["546195_pubdate_p1.json", "546195_pubdate_p2.json"]),
        "546195_click_1": _load_capture_files(captures_dir, ["546195_click_p1.json"]),
        "280793434_pub_12": _load_capture_files(captures_dir, ["280793434_pubdate_p1.json", "280793434_pubdate_p2.json"]),
        "517327498_pub_12": _load_capture_files(captures_dir, ["517327498_pubdate_p1.json", "517327498_pubdate_p2.json"]),
    }

    chrome_obs: Dict[str, Any] = {}
    for label, bundle in raw_files.items():
        chrome_obs[label] = [
            {
                "mid": p["mid"],
                "order": p["order"],
                "pn": p["pn"],
                "ps": p["ps"],
                "count": p["count"],
                "items_count": len(p["list"]["vlist"]),
                "httpStatus": p.get("httpStatus"),
                "code": p.get("code"),
                "navElapsedMs": p.get("navElapsedMs"),
                "reqElapsedMs": p.get("reqElapsedMs"),
                "clickElapsedMs": p.get("clickElapsedMs"),
            }
            for p in bundle["pages"]
        ]

    # 1. Direct HTTP Space WBI unauthenticated probe (proves exact live HTTP 412 / -352 without login)
    probe_dir = tmp_dir / "probe"
    probe_public = BiliLocalCollector().run(
        CollectorConfig(mid="546195", target_count=3, session_mode="public", work_dir=probe_dir / "public")
    )
    probe_spi = BiliLocalCollector().run(
        CollectorConfig(mid="546195", target_count=3, session_mode="server_spi", work_dir=probe_dir / "spi")
    )

    # 2. Creator 1: 546195 (Long-form gaming giant, 686 total, rare <300s videos + collabs)
    c1_dir = tmp_dir / "c546195"
    src_546_first = CapturedBrowserListSource(
        raw_files["546195_pub_12"],
        mid="546195",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_546_first = BiliLocalCollector(source=src_546_first).run(
        CollectorConfig(
            mid="546195",
            target_count=3,
            mode="full",
            selection_strategy="first_n_qualified",
            list_order="pubdate",
            page_size=42,
            cache_path=c1_dir / "first_cache.json",
            work_dir=c1_dir / "first",
        )
    )
    ing_546_first = _verify_phase1_store_ingest(res_546_first["doc"], tmp_dir / "reup_db_546", "c546195_first3")

    src_546_pub2 = CapturedBrowserListSource(
        raw_files["546195_pub_12"],
        mid="546195",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_546_pub2 = BiliLocalCollector(source=src_546_pub2).run(
        CollectorConfig(
            mid="546195",
            target_count=3,
            mode="full",
            selection_strategy="top_n_channel",
            list_order="pubdate",
            max_scan=84,
            page_size=42,
            cache_path=c1_dir / "pub2_cache.json",
            work_dir=c1_dir / "pub2",
        )
    )

    src_546_click = CapturedBrowserListSource(
        raw_files["546195_click_1"],
        mid="546195",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_546_click = BiliLocalCollector(source=src_546_click).run(
        CollectorConfig(
            mid="546195",
            target_count=3,
            mode="full",
            selection_strategy="top_n_channel",
            list_order="click",
            max_scan=42,
            page_size=42,
            cache_path=c1_dir / "click_cache.json",
            work_dir=c1_dir / "click",
        )
    )
    ing_546_click = _verify_phase1_store_ingest(res_546_click["doc"], tmp_dir / "reup_db_546_click", "c546195_click_top3")

    ids_first = [x["video_id"] for x in res_546_first["doc"]["items"]]
    ids_pub2 = [x["video_id"] for x in res_546_pub2["doc"]["items"]]
    ids_click = [x["video_id"] for x in res_546_click["doc"]["items"]]

    # 3. Creator 2: 280793434 (Sparse multi-year DIY viral, 233 total, heavy >365d exception + collab)
    c2_dir = tmp_dir / "c280793434"
    c2_cache = c2_dir / "cache.json"
    src_280_full = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_280_full = BiliLocalCollector(source=src_280_full).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            mode="full",
            selection_strategy="first_n_qualified",
            list_order="pubdate",
            page_size=42,
            metrics_ttl_seconds=1800,
            cache_path=c2_cache,
            work_dir=c2_dir / "full",
        )
    )
    ing_280_full = _verify_phase1_store_ingest(res_280_full["doc"], tmp_dir / "reup_db_280", "c280793434_full")
    wm_280 = CollectorCacheStore(c2_cache).get_watermark("280793434")

    # 3b. Incremental (0 new) on early-stopped cache
    src_280_inc = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_280_inc = BiliLocalCollector(source=src_280_inc).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            mode="incremental",
            page_size=42,
            metrics_ttl_seconds=1800,
            cache_path=c2_cache,
            work_dir=c2_dir / "inc0",
        )
    )

    # 3c. Cache TTL hit (mode=full within 1800s TTL -> 0 live detail calls)
    src_280_ttl = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_280_ttl = BiliLocalCollector(source=src_280_ttl).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            mode="full",
            page_size=42,
            metrics_ttl_seconds=1800,
            cache_path=c2_cache,
            work_dir=c2_dir / "ttl",
        )
    )

    # 3d. Force refresh metrics (refresh_metrics=True -> re-fetches 5 live details)
    src_280_ref = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_280_ref = BiliLocalCollector(source=src_280_ref).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            mode="full",
            page_size=42,
            metrics_ttl_seconds=1800,
            refresh_metrics=True,
            cache_path=c2_cache,
            work_dir=c2_dir / "refresh",
        )
    )

    # 3e. Interrupted + Live Resume on 280793434 (pauses before Detail #3, resumes cleanly)
    res_work = c2_dir / "resume_flow"
    src_280_int = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=_InterruptibleDetailHttpSource(
            fail_on_detail_call=3,
            session_mode="server_spi",
            list_delay=0.0,
            detail_delay=0.6,
        ),
    )
    res_280_int = BiliLocalCollector(source=src_280_int).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            mode="full",
            page_size=42,
            checkpoint_every=1,
            cache_path=c2_dir / "resume_cache.json",
            work_dir=res_work,
        )
    )
    ckpt_file = Path(res_280_int["benchmark"]["checkpoint_path"])
    _assert_no_raw_cookies(json.loads(ckpt_file.read_text(encoding="utf-8")), context="checkpoint_resume_280")
    src_280_cont = CapturedBrowserListSource(
        raw_files["280793434_pub_12"],
        mid="280793434",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_280_cont = BiliLocalCollector(source=src_280_cont).run(
        CollectorConfig(
            mid="280793434",
            target_count=5,
            page_size=42,
            cache_path=c2_dir / "resume_cache.json",
            work_dir=res_work,
        ),
        resume_checkpoint_path=ckpt_file,
    )

    # 4. Creator 3: 517327498 (Legal commentary high-volume mix, 500 total)
    c3_dir = tmp_dir / "c517327498"
    src_517_full = CapturedBrowserListSource(
        raw_files["517327498_pub_12"],
        mid="517327498",
        detail_source=HttpBilibiliSource(session_mode="server_spi", list_delay=0.0, detail_delay=0.6),
    )
    res_517_full = BiliLocalCollector(source=src_517_full).run(
        CollectorConfig(
            mid="517327498",
            target_count=5,
            mode="full",
            selection_strategy="first_n_qualified",
            list_order="pubdate",
            page_size=42,
            cache_path=c3_dir / "cache.json",
            work_dir=c3_dir / "full",
        )
    )
    ing_517_full = _verify_phase1_store_ingest(res_517_full["doc"], tmp_dir / "reup_db_517", "c517327498_full")

    # 5. Controlled State-Transition Test: Pinned Old Video + Delayed Virality Recheck (using 546195 real structure)
    ctrl_dir = tmp_dir / "controlled_delayed_virality"
    ctrl_cache = ctrl_dir / "cache.json"
    p1_base = deepcopy(raw_files["546195_pub_1"]["pages"][0]["list"]["vlist"])
    detail_map_t0: Dict[str, Dict[str, Any]] = {}
    for row in p1_base:
        bvid = str(row["bvid"])
        is_target = bvid == "BV1wDNH6jEEG"
        views_v = 35_000 if is_target else int(row["play"])
        likes_v = 1_500 if is_target else max(15_000, int(row["play"]) // 20)
        if is_target:
            row["play"] = views_v
        parts = str(row["length"]).split(":")
        dur_s = int(parts[0]) * 60 + int(parts[1])
        detail_map_t0[bvid] = {
            "bvid": bvid,
            "aid": row["aid"],
            "title": row["title"],
            "pic": row["pic"],
            "duration": dur_s,
            "pubdate": row["created"],
            "owner": {"mid": row["mid"], "name": row["author"]},
            "stat": {"view": views_v, "like": likes_v, "reply": 100, "share": 30, "favorite": 200},
        }
    t0 = ref_now
    clock = [t0]
    src_ctrl_1 = _ControlledMemorySource([p1_base], detail_map_t0)
    res_ctrl_1 = BiliLocalCollector(source=src_ctrl_1, now_fn=lambda: clock[0]).run(
        CollectorConfig(
            mid="546195",
            target_count=5,
            mode="full",
            page_size=42,
            cache_path=ctrl_cache,
            work_dir=ctrl_dir / "r1",
        )
    )
    # 5 days later: BV1wDNH6jEEG surges to 4.2M views & 190k likes; plus an old pinned video sits at index 0!
    clock[0] = t0 + timedelta(days=5)
    p1_t2 = deepcopy(p1_base)
    for row in p1_t2:
        if row["bvid"] == "BV1wDNH6jEEG":
            row["play"] = 4_200_000
    pinned_old = deepcopy(p1_base[-1])
    pinned_old["bvid"] = "BV1PINNED99"
    pinned_old["aid"] = 999888777
    pinned_old["created"] = int((t0 - timedelta(days=200)).timestamp())
    p1_t2 = [pinned_old] + p1_t2[:-1]
    detail_map_t2 = deepcopy(detail_map_t0)
    detail_map_t2["BV1wDNH6jEEG"]["stat"].update({"view": 4_200_000, "like": 190_000})
    detail_map_t2["BV1PINNED99"] = {
        **detail_map_t0[p1_base[-1]["bvid"]],
        "bvid": "BV1PINNED99",
        "aid": 999888777,
        "pubdate": pinned_old["created"],
    }
    src_ctrl_2 = _ControlledMemorySource([p1_t2], detail_map_t2)
    res_ctrl_2 = BiliLocalCollector(source=src_ctrl_2, now_fn=lambda: clock[0]).run(
        CollectorConfig(
            mid="546195",
            target_count=5,
            mode="incremental",
            recheck_window_days=300,
            page_size=42,
            cache_path=ctrl_cache,
            work_dir=ctrl_dir / "r2",
        )
    )

    report = {
        "measured_at": datetime.now(TZ8).isoformat(),
        "benchmark_method": {
            "list_stage": "Authenticated Chrome DevTools Space `arc/search` captures (zero cookies extracted/stored)",
            "detail_stage": "LIVE `HttpBilibiliSource(session_mode='server_spi')` -> `/x/web-interface/view`",
            "db_verification": "Isolated temporary `CreatorReupStore` SQLite DB",
            "search_type_used_as_substitute": False,
        },
        "direct_space_probe": {
            "public_unauth": {
                "stop_reason": probe_public["benchmark"]["stop_reason"],
                "requests": probe_public["benchmark"]["session"]["requests"],
                "last_error": probe_public["doc"]["crawl"].get("last_error"),
            },
            "server_spi_unauth": {
                "stop_reason": probe_spi["benchmark"]["stop_reason"],
                "requests": probe_spi["benchmark"]["session"]["requests"],
                "last_error": probe_spi["doc"]["crawl"].get("last_error"),
            },
            "real_chrome_authenticated_captures": chrome_obs,
        },
        "creator_profile_direct_live_benchmark": {
            "546195_longform_giant": {
                "creator_name": res_546_first["doc"]["creator"]["creator_name"],
                "total_channel_videos": res_546_first["doc"]["crawl"]["total_channel_videos"]
                if "total_channel_videos" in res_546_first["doc"]["crawl"]
                else 686,
                "first_n_qualified_pubdate": {
                    "benchmark": res_546_first["benchmark"],
                    "summary": _summarize_doc_items(res_546_first["doc"], ref_now=ref_now),
                    "exclusions": res_546_first["doc"]["stats"]["filter_exclusion_reasons"],
                    "store_ingest": ing_546_first,
                },
                "top_n_channel_pubdate_84": {
                    "benchmark": res_546_pub2["benchmark"],
                    "summary": _summarize_doc_items(res_546_pub2["doc"], ref_now=ref_now),
                    "exclusions": res_546_pub2["doc"]["stats"]["filter_exclusion_reasons"],
                },
                "top_n_channel_click_p1": {
                    "benchmark": res_546_click["benchmark"],
                    "summary": _summarize_doc_items(res_546_click["doc"], ref_now=ref_now),
                    "exclusions": res_546_click["doc"]["stats"]["filter_exclusion_reasons"],
                    "store_ingest": ing_546_click,
                },
                "comparison_first_n_vs_top_n": {
                    "first_3_pubdate_ids": ids_first,
                    "top_3_pubdate_84_ids": ids_pub2,
                    "top_3_click_p1_ids": ids_click,
                    "overlap_first3_vs_click_top3": len(set(ids_first) & set(ids_click)),
                    "overlap_pubdate84_vs_click_top3": len(set(ids_pub2) & set(ids_click)),
                    "p2_outranked_p1_item": sorted(set(ids_pub2) - set(ids_first)),
                },
            },
            "280793434_sparse_multiyear": {
                "creator_name": res_280_full["doc"]["creator"]["creator_name"],
                "full_first_n_pubdate": {
                    "benchmark": res_280_full["benchmark"],
                    "summary": _summarize_doc_items(res_280_full["doc"], ref_now=ref_now),
                    "exclusions": res_280_full["doc"]["stats"]["filter_exclusion_reasons"],
                    "store_ingest": ing_280_full,
                },
                "watermark_on_early_stop": wm_280,
                "incremental_0_new": res_280_inc["benchmark"],
                "cache_ttl_hit": res_280_ttl["benchmark"],
                "refresh_metrics_forced": res_280_ref["benchmark"],
                "interrupted_session1": res_280_int["benchmark"],
                "resumed_session2": res_280_cont["benchmark"],
                "resume_exact_parity": (
                    [it["video_id"] for it in res_280_full["doc"]["items"]]
                    == [it["video_id"] for it in res_280_cont["doc"]["items"]]
                ),
            },
            "517327498_high_volume_mix": {
                "creator_name": res_517_full["doc"]["creator"]["creator_name"],
                "full_first_n_pubdate": {
                    "benchmark": res_517_full["benchmark"],
                    "summary": _summarize_doc_items(res_517_full["doc"], ref_now=ref_now),
                    "exclusions": res_517_full["doc"]["stats"]["filter_exclusion_reasons"],
                    "store_ingest": ing_517_full,
                },
            },
        },
        "controlled_edge_case_verification": {
            "delayed_virality_and_pinned_video": {
                "run1_qualified_ids": [it["video_id"] for it in res_ctrl_1["doc"]["items"]],
                "run2_promoted_ids": [it["video_id"] for it in res_ctrl_2["doc"]["items"]],
                "BV1wDNH6jEEG_promoted_later": any(
                    it["video_id"] == "BV1wDNH6jEEG" for it in res_ctrl_2["doc"]["items"]
                ),
                "incremental_meta": res_ctrl_2["doc"]["crawl"]["incremental"],
                "pinned_video_did_not_abort_early": res_ctrl_2["benchmark"]["session"]["requests"]["detail"] == 1,
            }
        },
    }
    _assert_no_raw_cookies(report, context="benchmark_report_output")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Creator-Profile-Direct Bilibili Local Collector Benchmark")
    ap.add_argument("--captures-dir", default=str(DEFAULT_CAPTURES_DIR))
    ap.add_argument("--out", default=str(POC_DIR / "bili_benchmark_result.json"))
    args = ap.parse_args()

    captures_dir = Path(args.captures_dir)
    if not captures_dir.is_dir():
        raise FileNotFoundError(f"Captures directory not found: {captures_dir}")

    with tempfile.TemporaryDirectory(prefix="bili_profile_bench_") as td:
        report = run_benchmark(captures_dir, Path(td))

    out_path = Path(args.out)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Benchmark written to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
