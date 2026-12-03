"""Bridge between Bilibili Local Collector POC and CreatorReupStore."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

from .cookie_parser import cookies_to_header_string, parse_cookies_for_playwright
from .models import (
    CREATOR_BLOCKED_STOP_REASONS,
    DEFAULT_CREATOR_FILTERS,
    parse_profile_identifier,
    resolve_bilibili_profile_url,
)
from .playwright_session import PlaywrightSessionManager
from .prompt_builder import build_creator_crawl_prompt
from .storage import CreatorReupStore

if TYPE_CHECKING:
    from poc.bili_local_collector import BilibiliSource

_ROOT_DIR = Path(__file__).resolve().parents[2]
_POC_DIR = _ROOT_DIR / "poc"
for _p in (str(_ROOT_DIR), str(_POC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


ALLOWED_BILI_SESSION_MODES = (
    "playwright_persistent",
    "playwright_cdp",
    "cookies_file",
    "server_spi",
    "public",
    "captured_browser_list",
)


def _merge_bili_filters(filters: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    base = dict(DEFAULT_CREATOR_FILTERS["bilibili"])
    if isinstance(filters, dict):
        bili_sub = filters.get("bilibili") if isinstance(filters.get("bilibili"), dict) else filters
        for key in base:
            if key in bili_sub and bili_sub[key] is not None:
                base[key] = bili_sub[key]
    return base


def run_bilibili_local_crawl(
    store: CreatorReupStore,
    *,
    profile_url: str,
    requested_count: int = 20,
    filters: Optional[Dict[str, Any]] = None,
    session_mode: str = "playwright_persistent",
    mode: str = "full",
    selection_strategy: str = "first_n_qualified",
    list_order: str = "pubdate",
    max_scan: Optional[int] = None,
    resume_checkpoint_path: Optional[str] = None,
    cookies_file: Optional[str] = None,
    cookies_text: str = "",
    browser_user_data_dir: Optional[str] = None,
    cdp_url: Optional[str] = None,
    headless: bool = False,
    login_wait_seconds: float = 0.0,
    metrics_ttl_seconds: int = 1800,
    refresh_metrics: bool = False,
    request_id: Optional[str] = None,
    source: Optional["BilibiliSource"] = None,
    playwright_factory: Optional[Callable[[], Any]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run BiliLocalCollector on residential IP and auto-import Schema 1.1 output into CreatorReupStore."""
    from poc.bili_local_collector import BiliLocalCollector, CollectorConfig, HttpBilibiliSource

    raw_url = str(profile_url or "").strip()
    if not raw_url:
        raise ValueError("profile_url không được để trống.")

    canonical_url = resolve_bilibili_profile_url(raw_url)
    parsed = parse_profile_identifier(canonical_url, "bilibili")
    mid = str(parsed.get("creator_id") or "").strip()
    if not mid:
        raise ValueError(f"Không trích xuất được Bilibili mid từ URL: {raw_url}")

    clean_session_mode = str(session_mode or "playwright_persistent").strip()
    if clean_session_mode not in ALLOWED_BILI_SESSION_MODES:
        raise ValueError(f"session_mode không hợp lệ: {clean_session_mode}")

    clean_mode = "incremental" if str(mode or "").strip().lower() == "incremental" else "full"
    bili_filters = _merge_bili_filters(filters)
    count = max(1, min(int(requested_count or 20), 200))

    req = store.get_crawl_request(request_id) if request_id else None
    if req is None:
        req_spec = build_creator_crawl_prompt(
            platform="bilibili",
            profile_url=canonical_url,
            requested_count=count,
            filter_overrides={"bilibili": bili_filters},
        )
        req = store.create_crawl_request(req_spec)

    bili_work_dir = Path(store.data_dir) / "bili_local"
    bili_work_dir.mkdir(parents=True, exist_ok=True)
    out_path = bili_work_dir / f"bili_{mid}_{req['crawl_id']}.json"
    cache_path = bili_work_dir / f"cache_{mid}.json"
    checkpoint_path = (
        Path(resume_checkpoint_path)
        if resume_checkpoint_path
        else bili_work_dir / f"ckpt_{mid}_{req['crawl_id']}.json"
    )
    default_browser_dir = str(bili_work_dir / "chrome_profile")

    cfg = CollectorConfig(
        mid=mid,
        target_count=count,
        mode=clean_mode,
        selection_strategy=selection_strategy,
        list_order=list_order,
        max_scan=max_scan,
        session_mode=clean_session_mode,
        cookies_file=cookies_file,
        browser_user_data_dir=browser_user_data_dir or default_browser_dir,
        cdp_url=cdp_url,
        headless=bool(headless),
        login_wait_seconds=float(login_wait_seconds or 0.0),
        metrics_ttl_seconds=int(metrics_ttl_seconds or 1800),
        refresh_metrics=bool(refresh_metrics),
        filter_overrides=bili_filters,
        request_id=req["request_id"],
        crawl_id=req["crawl_id"],
        cache_path=cache_path,
        out_path=out_path,
        checkpoint_path=checkpoint_path,
        work_dir=bili_work_dir,
    )

    if progress_cb:
        progress_cb({"stage": "crawling", "mid": mid, "request_id": req["request_id"], "crawl_id": req["crawl_id"]})

    active_source = source
    pw_ctx_mgr = None
    if active_source is None and str(cookies_text or "").strip():
        parsed_cookies = parse_cookies_for_playwright(
            cookies_text,
            platform="bilibili",
            target_url=canonical_url,
            require_auth_key=True,
        )
        # Inject cookies into an isolated Playwright context for the crawl and sync cookie header for WBI calls
        pw_ctx_mgr = PlaywrightSessionManager(
            cookies=parsed_cookies["cookies"],
            platform="bilibili",
            headless=bool(headless),
            playwright_factory=playwright_factory,
        )
        pw_ctx_mgr.__enter__()
        cfg = CollectorConfig(
            mid=mid,
            target_count=count,
            mode=clean_mode,
            selection_strategy=selection_strategy,
            list_order=list_order,
            max_scan=max_scan,
            session_mode="cookie_header",
            cookies_file=cookies_file,
            browser_user_data_dir=browser_user_data_dir or default_browser_dir,
            cdp_url=cdp_url,
            headless=bool(headless),
            login_wait_seconds=float(login_wait_seconds or 0.0),
            metrics_ttl_seconds=int(metrics_ttl_seconds or 1800),
            refresh_metrics=bool(refresh_metrics),
            filter_overrides=bili_filters,
            request_id=req["request_id"],
            crawl_id=req["crawl_id"],
            cache_path=cache_path,
            out_path=out_path,
            checkpoint_path=checkpoint_path,
            work_dir=bili_work_dir,
        )
        active_source = HttpBilibiliSource(
            session_mode="cookie_header",
            cookie_header=cookies_to_header_string(parsed_cookies["cookies"]),
        )

    try:
        collector = BiliLocalCollector(source=active_source)
        run_result = collector.run(
            cfg,
            resume_checkpoint_path=Path(resume_checkpoint_path) if resume_checkpoint_path else None,
        )
    finally:
        if pw_ctx_mgr is not None:
            pw_ctx_mgr.__exit__(None, None, None)
    payload = run_result.get("doc") or run_result.get("payload") or {}
    benchmark = run_result.get("benchmark") or {}
    stop_reason = str(((payload.get("crawl") or {}).get("stop_reason")) or benchmark.get("stop_reason") or "")

    ingest_result: Optional[Dict[str, Any]] = None
    actual_out_path = Path(benchmark.get("out_path") or out_path)
    if actual_out_path.exists():
        raw_text = actual_out_path.read_text(encoding="utf-8")
        ingest_result = store.ingest_creator_json(
            raw_payload=raw_text,
            file_name=actual_out_path.name,
            file_id=f"bili_local:{req['crawl_id']}",
            source_kind="bili_local_collector",
            request_id=req["request_id"],
            crawl_id=req["crawl_id"],
            filter_overrides={"bilibili": bili_filters},
        )

    return {
        "request": store.get_crawl_request(req["request_id"]) or req,
        "mid": mid,
        "canonical_profile_url": canonical_url,
        "stop_reason": stop_reason,
        "blocked": stop_reason in CREATOR_BLOCKED_STOP_REASONS,
        "output_path": str(actual_out_path),
        "checkpoint_path": str(benchmark.get("checkpoint_path") or run_result.get("checkpoint_path") or checkpoint_path),
        "stats": payload.get("stats") or benchmark.get("cumulative") or {},
        "ingest": ingest_result,
        "summary": store.get_summary(),
    }
