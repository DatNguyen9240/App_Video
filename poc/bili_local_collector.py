#!/usr/bin/env python3
"""
Standalone Bilibili Local Collector (Architect-Reviewed POC Module)
==================================================================

Designed as an independent local collection module with future App_Video integration
capability while keeping Creator Crawler Phase 1, Worker/D1, UI, and Threads V3.3
strictly untouched.

Key Architect Upgrades over initial draft:
1. Permitted Data Access Only (No Anti-Bot Bypass, No Forged Identity Cookies):
   - Eliminates client-fabricated `buvid3=<uuid4>infoc` and synthetic `dm_img_list`
     anti-bot telemetry spoofing.
   - Uses passive HTTP CookieJar by default (`public`), or explicit user-supplied
     Netscape `cookies.txt` (`cookies_file`) / memory-only cookie header, or optional
     server-issued anonymous SPI (`server_spi` via `/x/frontend/finger/spi`).
   - Immediately stops and checkpoints on HTTP 412/429 or Bilibili codes
     `-352`, `-401`, `-101`, `-799` -> mapped to canonical `CREATOR_STOP_REASONS`.
2. Zero False-Negative Early Filtering (Old-Video Exception Fixed):
   - `list_stage_pass` retains out-of-window videos when `views >= min_views` and
     `old_video_exception_min_likes` is active (Tier 2 candidates), because `likes`
     is unavailable in the Bilibili list payload and a video with <1M views can still
     qualify via `likes >= 50,000`.
3. True Checkpoint & Resume:
   - Atomically saves full pagination cursor, deduplicated `listed_bvids`, remaining
     page candidates, `enriched_bvids`, `qualified_items`, reconciled exclusion counters,
     filters hash, and partial Schema v1.1 output every batch and on interrupt/block.
   - `--resume <checkpoint>` strictly validates creator & filter compatibility and
     continues seamlessly without repeating list pages or already enriched items.
4. Incremental Crawl & Watermark:
   - Stores per-creator (`mid`) `high_water_pubdate` + `high_water_bvids` tie-breakers
     ONLY after clean completion (never advancing watermark on interrupted runs).
   - Incremental mode stops pagination once `watermark_confirm_streak` consecutive
     items at/below the watermark are seen, while reporting valid Schema v1.1
     `stop_reason` (`profile_exhausted`) + `crawl.incremental` diagnostics.
5. Complete Cache, TTL & Refresh Metrics:
   - Structured cache JSON with atomic writes and separate namespaces:
     `videos` (metadata), `detail_metrics` (with `metrics_crawled_at` TTL), and
     `watermarks` (per creator).
   - Configurable `--metrics-ttl` (default 1800s), automatic invalidation whenever
     fresh list `views` differs from cached `views`, and explicit `--refresh-metrics`.
6. Interleaved Page-by-Page Pagination & Early Stop:
   - Processes each list page (filtering -> Tier 1/Tier 2 candidate enrich) before
     fetching the next page, stopping immediately upon `target_reached` or
     `max_scan` or watermark confirmation — slashing list & detail calls dramatically.
7. Single Source of Truth with Creator Crawler Phase 1:
   - Directly reuses `creator_reup.filters.resolve_filter_config`,
     `creator_reup.filters.evaluate_video_filters`, `creator_reup.filters.sort_and_filter_videos`,
     `creator_reup.models`, and `creator_reup.parser.parse_creator_crawl_payload`.
"""

from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Set, Tuple

# Locate App_Video/src cleanly regardless of invocation CWD
_POC_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _POC_DIR.parent
_SRC_DIR = _ROOT_DIR / "src"
for _p in (str(_ROOT_DIR), str(_SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from creator_reup.filters import evaluate_video_filters, resolve_filter_config, sort_and_filter_videos
from creator_reup.models import (
    CREATOR_BLOCKED_STOP_REASONS,
    CREATOR_SCHEMA_VERSION,
    CREATOR_STOP_REASONS,
    canonicalize_video_url,
    coerce_exact_int,
    normalize_bilibili_secondary_id,
    parse_duration_seconds,
    parse_published_at,
    utc_now_iso,
)
from creator_reup.parser import parse_creator_crawl_payload


TZ8 = timezone(timedelta(hours=8))
COLLECTOR_CACHE_SCHEMA_VERSION = 2
COLLECTOR_CHECKPOINT_VERSION = 2

MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27,
    43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37,
    48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25,
    54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

ALLOWED_SESSION_MODES = (
    "public",
    "server_spi",
    "cookies_file",
    "cookie_header",
    "playwright_persistent",
    "playwright_cdp",
    "captured_browser_list",
)
ALLOWED_LIST_ORDERS = ("pubdate", "click")
ALLOWED_SELECTION_STRATEGIES = ("first_n_qualified", "top_n_channel")
EXCLUSION_BUCKET_ORDER = (
    "over_duration",
    "below_views",
    "below_likes",
    "too_old",
    "missing_metrics",
    "note",
)

_FORBIDDEN_COOKIE_KEYS = frozenset({
    "cookie",
    "cookies",
    "cookie_header",
    "raw_cookie",
    "raw_cookies",
    "sessdata",
    "bili_jct",
    "dedeuserid",
    "browser_cookies",
    "custom_cookies",
    "cookies_text",
})


def _assert_no_raw_cookies(payload: Any, *, context: str = "disk_write") -> None:
    """Fail-closed guard guaranteeing raw cookies/tokens never hit DB, cache, checkpoint, log, or JSON."""
    stack = [("$", payload)]
    while stack:
        path, cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                kl = str(k).strip().lower()
                if kl in _FORBIDDEN_COOKIE_KEYS:
                    raise RuntimeError(f"Security violation ({context}): forbidden cookie key {k!r} at {path}")
                stack.append((f"{path}.{k}", v))
        elif isinstance(cur, list):
            for idx, item in enumerate(cur):
                stack.append((f"{path}[{idx}]", item))
        elif isinstance(cur, str):
            low = cur.lower()
            if "sessdata=" in low or "bili_jct=" in low or "dedeuserid=" in low:
                raise RuntimeError(f"Security violation ({context}): raw Bilibili auth cookie detected at {path}")


def _atomic_write_json(
    path: Path,
    payload: Any,
    *,
    indent: Optional[int] = 2,
    check_no_cookies: bool = True,
) -> None:
    """Write JSON atomically via same-directory temp file + os.replace."""
    if check_no_cookies:
        _assert_no_raw_cookies(payload, context=path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=indent)
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _empty_exclusion_reasons() -> Dict[str, int]:
    return {k: 0 for k in EXCLUSION_BUCKET_ORDER}


def _now_tz8() -> datetime:
    return datetime.now(TZ8).replace(microsecond=0)


def _parse_iso_dt(value: Any, *, default_tz: timezone = TZ8) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=default_tz)
    iso, _ = parse_published_at(value, platform="bilibili")
    if iso:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=default_tz)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=default_tz)
    except ValueError:
        return None


def _normalize_thumb_url(url: Any) -> Optional[str]:
    s = str(url or "").strip()
    if not s:
        return None
    if s.startswith("//"):
        return "https:" + s
    if s.startswith("http://"):
        return "https://" + s[len("http://"):]
    return s


def _compute_filters_signature(mid: str, filters_cfg: Dict[str, Any]) -> str:
    canonical = json.dumps({"mid": str(mid), "filters": filters_cfg}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class BlockedCrawlError(Exception):
    """Raised on HTTP 412/429 or Bilibili anti-bot/login error codes without bypassing."""

    def __init__(
        self,
        message: str,
        *,
        stop_reason: str = "access_blocked",
        http_status: Optional[int] = None,
        bili_code: Optional[int] = None,
        endpoint: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        if stop_reason not in CREATOR_BLOCKED_STOP_REASONS:
            stop_reason = "access_blocked"
        self.stop_reason = stop_reason
        self.http_status = http_status
        self.bili_code = bili_code
        self.endpoint = endpoint

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stop_reason": self.stop_reason,
            "http_status": self.http_status,
            "bili_code": self.bili_code,
            "endpoint": self.endpoint,
            "message": str(self),
        }


def classify_bilibili_error(
    *,
    http_status: Optional[int] = None,
    bili_code: Optional[int] = None,
    bili_message: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, str]]:
    """Map HTTP or Bilibili API failure codes deterministically to canonical CREATOR_STOP_REASONS.

    Never retries or attempts anti-bot evasion.
    """
    msg_low = str(bili_message or "").lower()
    v_voucher = ""
    if isinstance(payload, dict):
        data_obj = payload.get("data")
        if isinstance(data_obj, dict):
            v_voucher = str(data_obj.get("v_voucher") or "").strip()

    if http_status == 429 or bili_code in (-799, -509, 429):
        return "rate_limited", f"Rate limited (http={http_status}, code={bili_code}): {bili_message}".strip()
    if bili_code in (-101, -111):
        return "login_required", f"Login required (code={bili_code}): {bili_message}".strip()
    if v_voucher or "captcha" in msg_low or "verify" in msg_low or "geetest" in msg_low:
        return "captcha_required", f"Captcha/challenge required (http={http_status}, code={bili_code}): {bili_message}".strip()
    if http_status in (412, 403, 401) or bili_code in (-352, -401, -403, 412):
        return "access_blocked", f"Access blocked by server risk control (http={http_status}, code={bili_code}): {bili_message}".strip()
    return None


def _load_netscape_cookies_for_bilibili(cookies_file: Path) -> http.cookiejar.CookieJar:
    """Load only bilibili.com cookies from a Netscape cookies.txt file in memory."""
    if not cookies_file.is_file():
        raise FileNotFoundError(f"Không tìm thấy cookies file: {cookies_file}")
    raw_jar = http.cookiejar.MozillaCookieJar()
    raw_jar.load(str(cookies_file), ignore_discard=True, ignore_expires=True)
    filtered = http.cookiejar.CookieJar()
    for cookie in raw_jar:
        dom = str(cookie.domain or "").lower().lstrip(".")
        if dom == "bilibili.com" or dom.endswith(".bilibili.com"):
            filtered.set_cookie(cookie)
    return filtered


class BilibiliSource(Protocol):
    """Protocol allowing clean swapping between HTTP source and offline test doubles."""

    request_count: int
    nav_requests: int
    spi_requests: int
    list_requests: int
    detail_requests: int

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        ...

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        ...


class HttpBilibiliSource:
    """Permitted Bilibili Web API client with strict no-bypass & no-forged-cookie policy."""

    def __init__(
        self,
        *,
        session_mode: str = "server_spi",
        cookies_file: Optional[str] = None,
        cookie_header: Optional[str] = None,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 20.0,
        list_delay: float = 0.8,
        detail_delay: float = 1.5,
        time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        opener_builder: Optional[Callable[[http.cookiejar.CookieJar], urllib.request.OpenerDirector]] = None,
    ) -> None:
        if session_mode not in ALLOWED_SESSION_MODES:
            raise ValueError(f"session_mode không hợp lệ: {session_mode!r}. Cho phép: {ALLOWED_SESSION_MODES}")
        self.session_mode = session_mode
        self.user_agent = user_agent
        self.timeout = float(timeout)
        self.list_delay = max(0.0, float(list_delay))
        self.detail_delay = max(0.0, float(detail_delay))
        self._time = time_fn
        self._sleep = sleep_fn

        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0

        self._mixin_key: Optional[str] = None
        self._spi_bootstrapped = False
        self._last_list_ts: Optional[float] = None
        self._last_detail_ts: Optional[float] = None
        self._cookie_header_ephemeral: Optional[str] = None

        if session_mode == "cookies_file":
            if not cookies_file:
                raise ValueError("session_mode='cookies_file' yêu cầu cookies_file.")
            self._jar = _load_netscape_cookies_for_bilibili(Path(cookies_file))
        elif session_mode == "cookie_header":
            clean_hdr = str(cookie_header or "").strip()
            if not clean_hdr:
                raise ValueError("session_mode='cookie_header' yêu cầu cookie_header.")
            self._jar = http.cookiejar.CookieJar()
            self._cookie_header_ephemeral = clean_hdr
        else:
            # Passive server-cookie jar only: NEVER synthesize fake buvid3 UUIDs.
            self._jar = http.cookiejar.CookieJar()

        if opener_builder is not None:
            self._opener = opener_builder(self._jar)
        else:
            self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))

    def describe_session_policy(self) -> Dict[str, Any]:
        """Return safe non-secret summary of session policy (never leaks cookie values)."""
        cookie_names = sorted({c.name for c in self._jar})
        return {
            "session_mode": self.session_mode,
            "forged_cookies_used": False,
            "telemetry_spoofing_used": False,
            "cookie_names_present": cookie_names,
            "has_ephemeral_cookie_header": bool(self._cookie_header_ephemeral),
        }

    def _pace(self, last_ts: Optional[float], min_delay: float) -> None:
        if last_ts is None or min_delay <= 0:
            return
        elapsed = self._time() - last_ts
        remaining = min_delay - elapsed
        if remaining > 0:
            self._sleep(remaining)

    def _get_json(self, url: str, *, referer: Optional[str] = None, origin: Optional[str] = None) -> Dict[str, Any]:
        endpoint = url.split("?", 1)[0]
        headers: Dict[str, str] = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if referer:
            headers["Referer"] = referer
        if origin:
            headers["Origin"] = origin
        if self._cookie_header_ephemeral:
            headers["Cookie"] = self._cookie_header_ephemeral

        req = urllib.request.Request(url, headers=headers)
        self.request_count += 1
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            classified = classify_bilibili_error(http_status=exc.code, bili_message=str(exc.reason or exc))
            if classified:
                stop_reason, msg = classified
                raise BlockedCrawlError(
                    msg,
                    stop_reason=stop_reason,
                    http_status=exc.code,
                    endpoint=endpoint,
                ) from exc
            raise

    def _maybe_bootstrap_server_spi(self) -> None:
        """Optionally obtain genuine server-issued visitor cookies via official finger/spi."""
        if self.session_mode != "server_spi" or self._spi_bootstrapped:
            return
        self._spi_bootstrapped = True
        self.spi_requests += 1
        d = self._get_json(
            "https://api.bilibili.com/x/frontend/finger/spi",
            referer="https://www.bilibili.com/",
            origin="https://www.bilibili.com",
        )
        classified = classify_bilibili_error(
            bili_code=d.get("code"),
            bili_message=str(d.get("message") or ""),
            payload=d,
        )
        if classified:
            stop_reason, msg = classified
            raise BlockedCrawlError(msg, stop_reason=stop_reason, bili_code=d.get("code"), endpoint="finger/spi")
        if d.get("code") == 0 and isinstance(d.get("data"), dict):
            now_epoch = int(self._time())
            for cookie_name, field_key in (("buvid3", "b_3"), ("buvid4", "b_4")):
                val = str(d["data"].get(field_key) or "").strip()
                if val:
                    self._jar.set_cookie(
                        http.cookiejar.Cookie(
                            version=0,
                            name=cookie_name,
                            value=val,
                            port=None,
                            port_specified=False,
                            domain=".bilibili.com",
                            domain_specified=True,
                            domain_initial_dot=True,
                            path="/",
                            path_specified=True,
                            secure=True,
                            expires=now_epoch + 86400 * 30,
                            discard=False,
                            comment=None,
                            comment_url=None,
                            rest={},
                        )
                    )

    def _get_mixin_key(self) -> str:
        if self._mixin_key:
            return self._mixin_key
        self.nav_requests += 1
        d = self._get_json(
            "https://api.bilibili.com/x/web-interface/nav",
            referer="https://www.bilibili.com/",
        )
        wbi_img = (d.get("data") or {}).get("wbi_img") if isinstance(d.get("data"), dict) else None
        if not isinstance(wbi_img, dict) or not wbi_img.get("img_url") or not wbi_img.get("sub_url"):
            classified = classify_bilibili_error(
                bili_code=d.get("code"),
                bili_message=str(d.get("message") or "missing wbi_img"),
                payload=d,
            )
            if classified:
                stop_reason, msg = classified
                raise BlockedCrawlError(msg, stop_reason=stop_reason, bili_code=d.get("code"), endpoint="nav")
            raise RuntimeError(f"nav endpoint did not return wbi_img (code={d.get('code')})")
        img_key = str(wbi_img["img_url"]).rsplit("/", 1)[-1].split(".", 1)[0]
        sub_key = str(wbi_img["sub_url"]).rsplit("/", 1)[-1].split(".", 1)[0]
        raw = img_key + sub_key
        if len(raw) < 64:
            raise RuntimeError(f"Unexpected WBI key length ({len(raw)})")
        self._mixin_key = "".join(raw[i] for i in MIXIN_TAB)[:32]
        return self._mixin_key

    def _sign_wbi(self, params: Dict[str, Any]) -> str:
        mixin = self._get_mixin_key()
        signed = dict(params)
        signed["wts"] = int(self._time())
        clean_items = [
            (k, "".join(ch for ch in str(signed[k]) if ch not in "!'()*"))
            for k in sorted(signed.keys())
        ]
        encoded = urllib.parse.urlencode(clean_items)
        signed["w_rid"] = hashlib.md5((encoded + mixin).encode("utf-8")).hexdigest()
        return urllib.parse.urlencode(signed)

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        self._maybe_bootstrap_server_spi()
        self._pace(self._last_list_ts, self.list_delay)
        query = self._sign_wbi(
            {
                "keyword": "",
                "mid": str(mid),
                "order": "pubdate",
                "order_avoided": "true",
                "platform": "web",
                "pn": int(pn),
                "ps": int(ps),
                "tid": 0,
                "web_location": "333.1387",
                "special_type": "",
                "index": 0,
            }
        )
        self._last_list_ts = self._time()
        self.list_requests += 1
        d = self._get_json(
            f"https://api.bilibili.com/x/space/wbi/arc/search?{query}",
            referer=f"https://space.bilibili.com/{mid}/video",
            origin="https://space.bilibili.com",
        )
        classified = classify_bilibili_error(
            bili_code=d.get("code"),
            bili_message=str(d.get("message") or ""),
            payload=d,
        )
        if classified:
            stop_reason, msg = classified
            raise BlockedCrawlError(
                msg,
                stop_reason=stop_reason,
                bili_code=d.get("code"),
                endpoint="x/space/wbi/arc/search",
            )
        if d.get("code") != 0 or not isinstance(d.get("data"), dict):
            raise RuntimeError(f"arc/search error code={d.get('code')}: {d.get('message')}")
        return d["data"]

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        self._maybe_bootstrap_server_spi()
        self._pace(self._last_detail_ts, self.detail_delay)
        self._last_detail_ts = self._time()
        self.detail_requests += 1
        d = self._get_json(
            f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(str(bvid))}",
            referer=f"https://www.bilibili.com/video/{bvid}",
            origin="https://www.bilibili.com",
        )
        classified = classify_bilibili_error(
            bili_code=d.get("code"),
            bili_message=str(d.get("message") or ""),
            payload=d,
        )
        if classified:
            stop_reason, msg = classified
            raise BlockedCrawlError(
                msg,
                stop_reason=stop_reason,
                bili_code=d.get("code"),
                endpoint="x/web-interface/view",
            )
        if d.get("code") != 0 or not isinstance(d.get("data"), dict):
            return None
        return d["data"]


class CapturedBrowserListSource:
    """List feed from an authorized Chrome Space capture + live Detail enrichment via server_spi.

    Cleanly decouples browser list collection (requiring user's logged-in Chrome session,
    zero raw cookies extracted) from deterministic Local Collector filter/enrich/cache/checkpoint.
    """

    def __init__(
        self,
        captured_pages: Any,
        *,
        detail_source: Optional[BilibiliSource] = None,
        detail_delay: float = 1.0,
        mid: Optional[str] = None,
    ) -> None:
        if isinstance(captured_pages, (str, Path)):
            raw_obj = json.loads(Path(captured_pages).read_text(encoding="utf-8"))
        else:
            raw_obj = captured_pages
        _assert_no_raw_cookies(raw_obj, context="captured_browser_list")

        pages_in = raw_obj.get("pages") if isinstance(raw_obj, dict) and isinstance(raw_obj.get("pages"), list) else raw_obj
        if isinstance(pages_in, dict):
            pages_in = [pages_in]
        if not isinstance(pages_in, list) or not pages_in:
            raise ValueError("captured_pages phải là list hoặc object chứa danh sách trang arc/search.")

        self._pages_by_pn: Dict[int, Dict[str, Any]] = {}
        self._expected_mid = str(mid).strip() if mid else None
        for idx, raw_p in enumerate(pages_in, 1):
            if not isinstance(raw_p, dict):
                continue
            payload = raw_p.get("data") if isinstance(raw_p.get("data"), dict) else raw_p
            if not isinstance(payload.get("list"), dict) or not isinstance(payload.get("page"), dict):
                raise ValueError(f"Trang captured #{idx} thiếu cấu trúc page/list.vlist chuẩn của arc/search.")
            pn_num = coerce_exact_int(payload["page"].get("pn")) or idx
            self._pages_by_pn[pn_num] = deepcopy(payload)

        self._detail_src = detail_source or HttpBilibiliSource(
            session_mode="server_spi",
            list_delay=0.0,
            detail_delay=detail_delay,
        )
        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0

    def _sync_counters(self) -> None:
        self.request_count = self.list_requests + int(getattr(self._detail_src, "request_count", 0))
        self.spi_requests = int(getattr(self._detail_src, "spi_requests", 0))
        self.detail_requests = int(getattr(self._detail_src, "detail_requests", 0))

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        target_mid = str(mid).strip()
        if self._expected_mid and target_mid != self._expected_mid:
            raise ValueError(f"Captured list belongs to mid={self._expected_mid}, not {target_mid}.")
        self.list_requests += 1
        page_data = self._pages_by_pn.get(int(pn))
        if page_data is None:
            first_page = next(iter(self._pages_by_pn.values()))
            remote_count = coerce_exact_int((first_page.get("page") or {}).get("count")) or 0
            actual_ps = coerce_exact_int((first_page.get("page") or {}).get("ps")) or ps
            self._sync_counters()
            return {"page": {"pn": int(pn), "ps": actual_ps, "count": remote_count}, "list": {"vlist": []}}
        self._sync_counters()
        return deepcopy(page_data)

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        try:
            return self._detail_src.fetch_detail(bvid)
        finally:
            self._sync_counters()


class PlaywrightBilibiliBrowserSource:
    """Authorized browser-session Bilibili collector using persistent Chrome profile or explicit CDP.

    Never reads/extracts/stores raw cookies (SESSDATA, bili_jct, etc.), never injects fake
    telemetry or bypasses CAPTCHA/login gates. Passively listens to Bilibili's own authenticated
    `x/space/wbi/arc/search` API responses while navigating `space.bilibili.com/<mid>/upload/video`.
    """

    def __init__(
        self,
        *,
        browser_mode: str = "persistent_chrome",
        user_data_dir: Optional[str] = None,
        cdp_url: Optional[str] = None,
        browser_channel: str = "chrome",
        headless: bool = False,
        list_order: str = "pubdate",
        list_delay: float = 1.0,
        detail_delay: float = 1.5,
        login_wait_seconds: float = 0.0,
        detail_source: Optional[BilibiliSource] = None,
        playwright_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        if browser_mode not in ("persistent_chrome", "cdp"):
            raise ValueError(f"browser_mode không hợp lệ: {browser_mode!r}")
        if browser_mode == "cdp" and not str(cdp_url or "").strip():
            raise ValueError("browser_mode='cdp' yêu cầu truyền cdp_url rõ ràng (không dò quét port ngầm).")
        if list_order not in ALLOWED_LIST_ORDERS:
            raise ValueError(f"list_order không hợp lệ: {list_order!r}")

        self.browser_mode = browser_mode
        self.user_data_dir = Path(user_data_dir) if user_data_dir else (_ROOT_DIR / "data" / "browser_profiles" / "bilibili")
        self.cdp_url = str(cdp_url or "").strip() or None
        self.browser_channel = browser_channel
        self.headless = headless
        self.list_order = list_order
        self.list_delay = max(0.0, float(list_delay))
        self.login_wait_seconds = max(0.0, float(login_wait_seconds))
        self._detail_src = detail_source or HttpBilibiliSource(
            session_mode="server_spi",
            list_delay=0.0,
            detail_delay=detail_delay,
        )
        self._pw_factory = playwright_factory
        self._pw_ctx_mgr: Any = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._active_mid: Optional[str] = None
        self._captured_pages: Dict[int, Dict[str, Any]] = {}
        self._last_nav_info: Optional[Dict[str, Any]] = None
        self._pending_block: Optional[BlockedCrawlError] = None

        self.request_count = 0
        self.nav_requests = 0
        self.spi_requests = 0
        self.list_requests = 0
        self.detail_requests = 0

    def describe_session_policy(self) -> Dict[str, Any]:
        return {
            "session_mode": f"browser_{self.browser_mode}",
            "forged_cookies_used": False,
            "telemetry_spoofing_used": False,
            "raw_cookies_extracted": False,
            "user_data_dir": str(self.user_data_dir) if self.browser_mode == "persistent_chrome" else None,
        }

    def _sync_counters(self) -> None:
        self.spi_requests = int(getattr(self._detail_src, "spi_requests", 0))
        self.detail_requests = int(getattr(self._detail_src, "detail_requests", 0))
        self.request_count = self.list_requests + self.nav_requests + int(getattr(self._detail_src, "request_count", 0))

    def _ensure_browser(self) -> None:
        if self._page is not None:
            return
        if self._pw_factory is None:
            from playwright.sync_api import sync_playwright
            self._pw_factory = sync_playwright
        self._pw_ctx_mgr = self._pw_factory()
        self._pw = self._pw_ctx_mgr.__enter__()
        if self.browser_mode == "cdp":
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
            self._context = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
            self._page = self._context.new_page()
        else:
            self.user_data_dir.mkdir(parents=True, exist_ok=True)
            self._context = self._pw.chromium.launch_persistent_context(
                str(self.user_data_dir),
                channel=self.browser_channel,
                headless=self.headless,
                viewport={"width": 1280, "height": 800},
            )
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

        self._page.on("response", self._handle_response)

    def _handle_response(self, resp: Any) -> None:
        url = str(getattr(resp, "url", "") or "")
        status = int(getattr(resp, "status", 0) or 0)
        if "/x/web-interface/nav" in url:
            self.nav_requests += 1
            try:
                body = resp.json()
            except Exception:
                return
            if isinstance(body, dict):
                self._last_nav_info = {
                    "code": body.get("code"),
                    "isLogin": (body.get("data") or {}).get("isLogin") if isinstance(body.get("data"), dict) else False,
                }
            return

        if "/x/space/wbi/arc/search" not in url:
            return

        body = None
        if status == 200:
            try:
                body = resp.json()
            except Exception:
                body = None
        classified = classify_bilibili_error(
            http_status=status if status >= 400 else None,
            bili_code=body.get("code") if isinstance(body, dict) else None,
            bili_message=str((body or {}).get("message") or ""),
            payload=body if isinstance(body, dict) else None,
        )
        if classified:
            stop_reason, msg = classified
            self._pending_block = BlockedCrawlError(
                msg,
                stop_reason=stop_reason,
                http_status=status if status >= 400 else None,
                bili_code=body.get("code") if isinstance(body, dict) else None,
                endpoint="x/space/wbi/arc/search",
            )
            return

        if isinstance(body, dict) and body.get("code") == 0 and isinstance(body.get("data"), dict):
            data = body["data"]
            pn_val = coerce_exact_int((data.get("page") or {}).get("pn")) or 1
            self._captured_pages[pn_val] = data

    def _check_auth_and_blocks(self) -> None:
        if self._pending_block is not None:
            blk = self._pending_block
            self._pending_block = None
            raise blk
        if self._last_nav_info is not None and (
            self._last_nav_info.get("code") == -101 or self._last_nav_info.get("isLogin") is False
        ):
            raise BlockedCrawlError(
                "Phiên Chrome chưa đăng nhập Bilibili (nav isLogin=false). Vui lòng đăng nhập trong cửa sổ Chrome rồi chạy lại/--resume.",
                stop_reason="login_required",
                bili_code=-101,
                endpoint="x/web-interface/nav",
            )

    def fetch_list_page(self, mid: str, pn: int, ps: int) -> Dict[str, Any]:
        target_mid = str(mid).strip()
        pn_int = int(pn)
        self._ensure_browser()

        if self._active_mid != target_mid:
            self._active_mid = target_mid
            self._captured_pages.clear()
            self._last_nav_info = None
            self._pending_block = None
            self.list_requests += 1
            url = f"https://space.bilibili.com/{target_mid}/upload/video"
            self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
            deadline = time.time() + max(15.0, self.login_wait_seconds)
            while time.time() < deadline:
                if self._pending_block is not None:
                    break
                if 1 in self._captured_pages and (
                    self._last_nav_info is None or self._last_nav_info.get("isLogin") is not False
                ):
                    break
                if (
                    self.login_wait_seconds <= 0
                    and self._last_nav_info is not None
                    and self._last_nav_info.get("isLogin") is False
                ):
                    break
                self._page.wait_for_timeout(400)
            self._check_auth_and_blocks()

            if self.list_order == "click":
                self._captured_pages.clear()
                click_tab = self._page.locator("text=最多播放").first
                if click_tab.count() > 0:
                    click_tab.click()
                    self._page.wait_for_timeout(max(600, int(self.list_delay * 1000)))
                    self._check_auth_and_blocks()

        if pn_int not in self._captured_pages and pn_int > 1:
            if self.list_delay > 0:
                time.sleep(self.list_delay)
            self.list_requests += 1
            next_btn = self._page.locator("button:has-text('下一页'), .vui_pagenation--btn-side:has-text('下一页')").first
            if next_btn.count() == 0:
                # Try explicit page number button in Bilibili Space pagination
                page_btn = self._page.locator(f".vui_pagenation--btn:text-is('{pn_int}')").first
                if page_btn.count() == 0:
                    self._sync_counters()
                    return {"page": {"pn": pn_int, "ps": ps, "count": 0}, "list": {"vlist": []}}
                page_btn.click()
            else:
                next_btn.click()

            deadline = time.time() + 15.0
            while time.time() < deadline:
                self._check_auth_and_blocks()
                if pn_int in self._captured_pages:
                    break
                self._page.wait_for_timeout(300)

        self._check_auth_and_blocks()
        self._sync_counters()
        if pn_int not in self._captured_pages:
            raise BlockedCrawlError(
                f"Không nhận được phản hồi hợp lệ cho trang {pn_int} trên space.bilibili.com/{target_mid} (có thể bị giới hạn hoặc yêu cầu xác minh).",
                stop_reason="access_blocked",
                endpoint="x/space/wbi/arc/search",
            )
        return deepcopy(self._captured_pages[pn_int])

    def fetch_detail(self, bvid: str) -> Optional[Dict[str, Any]]:
        try:
            return self._detail_src.fetch_detail(bvid)
        finally:
            self._sync_counters()

    def close(self) -> None:
        try:
            if self._page is not None and self.browser_mode == "cdp":
                self._page.close()
        except Exception:
            pass
        try:
            if self._context is not None and self.browser_mode == "persistent_chrome":
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw_ctx_mgr is not None:
                self._pw_ctx_mgr.__exit__(None, None, None)
        except Exception:
            pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None
        self._pw_ctx_mgr = None

    def __enter__(self) -> "PlaywrightBilibiliBrowserSource":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class CollectorCacheStore:
    """Atomic JSON cache storing immutable metadata, TTL-bounded detail metrics, and watermarks."""

    def __init__(self, cache_path: Path) -> None:
        self.path = Path(cache_path)
        self.corrupt_warning: Optional[str] = None
        self.data = self._load()

    def _default_data(self) -> Dict[str, Any]:
        return {
            "schema_version": COLLECTOR_CACHE_SCHEMA_VERSION,
            "videos": {},
            "detail_metrics": {},
            "watermarks": {},
        }

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return self._default_data()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.corrupt_warning = f"Cache corrupt ({exc}); initialized empty cache cleanly."
            return self._default_data()

        if not isinstance(raw, dict):
            self.corrupt_warning = "Cache payload was not a dict; initialized empty cache cleanly."
            return self._default_data()

        # Backward-compat upgrade from legacy flat `{bvid: {...}}` POC cache!
        if "schema_version" not in raw and "videos" not in raw:
            upgraded = self._default_data()
            for k, v in raw.items():
                if isinstance(k, str) and k.startswith("BV") and isinstance(v, dict):
                    upgraded["videos"][k] = dict(v)
            return upgraded

        out = self._default_data()
        for ns in ("videos", "detail_metrics", "watermarks"):
            if isinstance(raw.get(ns), dict):
                out[ns] = dict(raw[ns])
        return out

    def save(self) -> None:
        _atomic_write_json(self.path, self.data, indent=None)

    def upsert_video_metadata(self, bvid: str, list_item: Dict[str, Any], *, now_iso: str) -> None:
        dur = parse_duration_seconds(list_item.get("length"))
        if dur is None:
            dur = parse_duration_seconds(list_item.get("duration_seconds"))
        self.data["videos"][bvid] = {
            "bvid": bvid,
            "aid": str(list_item.get("aid") or "").strip() or None,
            "mid": str(list_item.get("mid") or "").strip() or None,
            "author": str(list_item.get("author") or "").strip() or None,
            "title": str(list_item.get("title") or "").strip() or None,
            "pic": _normalize_thumb_url(list_item.get("pic")),
            "duration_seconds": dur,
            "pubdate": coerce_exact_int(list_item.get("created")),
            "cached_at": now_iso,
        }

    def get_valid_detail_metrics(
        self,
        bvid: str,
        *,
        now_dt: datetime,
        ttl_seconds: int,
        list_views: Optional[int],
        refresh_metrics: bool,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """Return `(cached_detail_or_none, cache_status_reason)` respecting TTL and drift invalidation."""
        if refresh_metrics:
            return None, "refresh_forced"
        entry = self.data["detail_metrics"].get(bvid)
        if not isinstance(entry, dict):
            return None, "cache_miss"
        if ttl_seconds <= 0:
            return None, "ttl_disabled"
        crawled_at_dt = _parse_iso_dt(entry.get("metrics_crawled_at"))
        if crawled_at_dt is None:
            return None, "missing_crawled_at"
        age_sec = (now_dt - crawled_at_dt).total_seconds()
        if age_sec > ttl_seconds or age_sec < -300:
            return None, "ttl_expired"
        cached_views = coerce_exact_int((entry.get("stat") or {}).get("view"))
        if list_views is not None and cached_views is not None and list_views > cached_views:
            return None, "views_changed"
        return deepcopy(entry), "cache_hit"

    def store_detail_metrics(self, bvid: str, detail_data: Dict[str, Any], *, crawled_at: str) -> None:
        stat = detail_data.get("stat") or {}
        owner = detail_data.get("owner") or {}
        self.data["detail_metrics"][bvid] = {
            "bvid": bvid,
            "aid": detail_data.get("aid"),
            "title": detail_data.get("title"),
            "pic": _normalize_thumb_url(detail_data.get("pic")),
            "duration": coerce_exact_int(detail_data.get("duration")),
            "pubdate": coerce_exact_int(detail_data.get("pubdate")),
            "owner": {
                "mid": owner.get("mid"),
                "name": owner.get("name"),
            },
            "stat": {
                "view": coerce_exact_int(stat.get("view")),
                "like": coerce_exact_int(stat.get("like")),
                "reply": coerce_exact_int(stat.get("reply")),
                "share": coerce_exact_int(stat.get("share")),
                "favorite": coerce_exact_int(stat.get("favorite")),
            },
            "metrics_crawled_at": crawled_at,
        }

    def get_watermark(self, mid: str) -> Optional[Dict[str, Any]]:
        wm = self.data["watermarks"].get(str(mid))
        return deepcopy(wm) if isinstance(wm, dict) else None

    def update_watermark(
        self,
        mid: str,
        *,
        high_water_pubdate: Optional[int],
        high_water_bvids: Sequence[str],
        stop_reason: str,
        mode: str,
        completed_at: str,
        scanned_floor_pubdate: Optional[int] = None,
        scanned_floor_bvid: Optional[str] = None,
        scanned_count: Optional[int] = None,
        full_backfill_completed: Optional[bool] = None,
        known_updates: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        if high_water_pubdate is None:
            return
        prev = self.data["watermarks"].get(str(mid))
        prev = prev if isinstance(prev, dict) else {}
        merged_known = dict(prev.get("known_video_states") or {})
        if isinstance(known_updates, dict):
            merged_known.update(known_updates)

        prev_full = bool(prev.get("full_backfill_completed", False))
        effective_full = (
            bool(full_backfill_completed)
            if full_backfill_completed is not None
            else (prev_full or stop_reason == "profile_exhausted")
        )
        # Keep high_water monotonic if incremental didn't observe newer timestamp
        prev_hw = coerce_exact_int(prev.get("high_water_pubdate")) or 0
        final_hw = max(prev_hw, int(high_water_pubdate))
        if final_hw == int(high_water_pubdate) and final_hw == prev_hw:
            final_bvids = list(dict.fromkeys([*(prev.get("high_water_bvids") or []), *(str(b) for b in high_water_bvids if b)]))
        elif final_hw == int(high_water_pubdate):
            final_bvids = list(dict.fromkeys(str(b) for b in high_water_bvids if b))
        else:
            final_bvids = list(prev.get("high_water_bvids") or [])

        self.data["watermarks"][str(mid)] = {
            "mid": str(mid),
            "high_water_pubdate": final_hw,
            "high_water_bvids": final_bvids,
            "scanned_floor_pubdate": scanned_floor_pubdate if scanned_floor_pubdate is not None else prev.get("scanned_floor_pubdate"),
            "scanned_floor_bvid": scanned_floor_bvid or prev.get("scanned_floor_bvid"),
            "scanned_count": scanned_count if scanned_count is not None else prev.get("scanned_count"),
            "full_backfill_completed": effective_full,
            "coverage_gap_below_floor": not effective_full,
            "last_completed_at": completed_at,
            "last_stop_reason": stop_reason,
            "last_mode": mode,
            "known_video_states": merged_known,
        }


def evaluate_list_stage_candidate(
    list_item: Dict[str, Any],
    *,
    filters_cfg: Dict[str, Any],
    ref_dt: datetime,
) -> Tuple[bool, int, str, Dict[str, Any]]:
    """Conservative list-stage filter with ZERO false negatives on Bilibili old-video exception.

    Returns `(keep_as_candidate, priority_tier, reason_bucket, extracted_meta)`:
      - `priority_tier == 1`: in_window OR old_video views exception already met (`views >= 1M`).
      - `priority_tier == 2`: older than `max_age_days` AND `views >= min_views` AND
        `old_video_exception_min_likes` is active (must NOT reject early because `likes`
        only exists in Detail API!).
      - `priority_tier == 0`: rejected early (guaranteed to fail Phase 1 `evaluate_video_filters`),
        or `invalid_entry` (`note` bucket).
    """
    bvid = str(list_item.get("bvid") or "").strip()
    if not bvid:
        return False, 0, "note", {}

    meta_attr = (list_item.get("meta") or {}).get("attribute") if isinstance(list_item.get("meta"), dict) else None
    if meta_attr == 156:
        # Hidden collection container entry (not a standalone video)
        return False, 0, "note", {"bvid": bvid}

    dur = parse_duration_seconds(list_item.get("length"))
    if dur is None:
        dur = parse_duration_seconds(list_item.get("duration_seconds"))
    views = coerce_exact_int(list_item.get("play"))
    created_raw = coerce_exact_int(list_item.get("created"))
    pub_iso, _ = parse_published_at(created_raw, platform="bilibili")
    pub_dt = _parse_iso_dt(pub_iso) if pub_iso else None

    extracted = {
        "bvid": bvid,
        "aid": str(list_item.get("aid") or "").strip() or None,
        "title": str(list_item.get("title") or "").strip() or bvid,
        "pic": _normalize_thumb_url(list_item.get("pic")),
        "author": str(list_item.get("author") or "").strip() or None,
        "duration_seconds": dur,
        "views": views,
        "pubdate": created_raw,
        "published_at": pub_iso,
    }

    # 1. Duration rule: strictly < max_duration_seconds, no exception.
    max_dur = int(filters_cfg.get("max_duration_seconds") or 300)
    if dur is not None and dur >= max_dur:
        return False, 0, "over_duration", extracted

    # 2. Views rule: base min_views is mandatory even when old-video exception applies.
    min_views = int(filters_cfg.get("min_views") or 0)
    if views is not None and views < min_views:
        return False, 0, "below_views", extracted

    # 3. Missing crucial fields or future skew -> let Detail API confirm rather than dropping early.
    if dur is None or views is None or pub_dt is None:
        return True, 1, "needs_detail", extracted

    age_delta = ref_dt - pub_dt
    if age_delta < -timedelta(minutes=15):
        # Let detail confirm canonical pubdate (Phase 1 handles future_published_at consistently)
        return True, 1, "needs_detail", extracted

    max_age_days = int(filters_cfg.get("max_age_days") or 365)
    if age_delta <= timedelta(days=max_age_days):
        return True, 1, "ok", extracted

    # 4. Old video (> max_age_days): check BOTH legs of old_video_exception!
    exc_views = filters_cfg.get("old_video_exception_min_views")
    exc_likes = filters_cfg.get("old_video_exception_min_likes")
    if exc_views is not None and views >= int(exc_views):
        return True, 1, "ok_old_views_exception", extracted

    # Since `likes` is missing from Bilibili list payload, DO NOT drop when likes-exception is active!
    if exc_likes is not None:
        return True, 2, "ok_old_likes_candidate", extracted

    return False, 0, "too_old", extracted


def _map_phase1_failure_to_schema_bucket(filter_result: Dict[str, Any]) -> str:
    """Map Phase 1 `evaluate_video_filters` exclusion/verification reasons to Schema v1.1 bucket."""
    reasons = list(filter_result.get("exclusion_reasons") or []) + list(
        filter_result.get("verification_reasons") or []
    )
    for r in reasons:
        if r.startswith("duration_exceeds_limit:"):
            return "over_duration"
    for r in reasons:
        if r.startswith("views_below_min:"):
            return "below_views"
    for r in reasons:
        if r.startswith("likes_below_min:"):
            return "below_likes"
    for r in reasons:
        if r.startswith("age_exceeds_days:"):
            return "too_old"
    return "missing_metrics"


def build_schema_v11_item(
    detail_data: Dict[str, Any],
    *,
    creator_id: str,
    crawled_at: str,
) -> Dict[str, Any]:
    """Convert raw Bilibili detail payload into strict Schema v1.1 item matching Phase 1 parser."""
    bvid = str(detail_data.get("bvid") or "").strip()
    aid = coerce_exact_int(detail_data.get("aid"))
    stat = detail_data.get("stat") or {}
    owner = detail_data.get("owner") or {}
    owner_mid = str(owner.get("mid") or creator_id or "").strip()

    views = coerce_exact_int(stat.get("view"))
    likes = coerce_exact_int(stat.get("like"))
    comments = coerce_exact_int(stat.get("reply"))
    shares = coerce_exact_int(stat.get("share"))
    favorites = coerce_exact_int(stat.get("favorite"))

    duration_seconds = coerce_exact_int(detail_data.get("duration"))
    pub_iso, _ = parse_published_at(detail_data.get("pubdate"), platform="bilibili")
    canonical_url = canonicalize_video_url(f"https://www.bilibili.com/video/{bvid}", platform="bilibili", video_id=bvid)

    is_collab = bool(owner_mid and creator_id and owner_mid != str(creator_id))
    out_item = {
        "video_id": bvid,
        "video_id_secondary": str(aid) if aid is not None else None,
        "creator_id": str(creator_id or owner_mid),
        "video_url": canonical_url,
        "content_type": "video",
        "title": str(detail_data.get("title") or "").strip() or bvid,
        "thumbnail": _normalize_thumb_url(detail_data.get("pic")),
        "views": views,
        "views_display": None,
        "views_approx": views,
        "likes": likes,
        "likes_display": None,
        "likes_approx": likes,
        "comments": comments,
        "comments_display": None,
        "comments_approx": comments,
        "shares": shares,
        "shares_display": None,
        "shares_approx": shares,
        "favorites": favorites,
        "favorites_display": None,
        "favorites_approx": favorites,
        "metrics_precision": "exact",
        "duration_seconds": duration_seconds,
        "published_at": pub_iso,
        "published_at_display": None,
        "metrics_source": "api_detail",
        "registry_status": "not_checked",
        "crawled_at": crawled_at,
    }
    if is_collab:
        out_item["is_collaborative"] = True
        out_item["primary_uploader_id"] = owner_mid
    return out_item


def evaluate_detail_against_phase1(
    item: Dict[str, Any],
    *,
    creator_meta: Dict[str, Any],
    filters_cfg: Dict[str, Any],
    reference_time: str,
) -> Dict[str, Any]:
    """Evaluate a Schema v1.1 item using exact Creator Crawler Phase 1 `evaluate_video_filters`."""
    eval_input = {
        "source_platform": "bilibili",
        "video_id": item["video_id"],
        "creator_id": creator_meta["creator_id"],
        "views": item["views"],
        "effective_views": item["views"],
        "likes": item["likes"],
        "effective_likes": item["likes"],
        "duration_seconds": item["duration_seconds"],
        "published_at": item["published_at"],
    }
    return evaluate_video_filters(
        eval_input,
        platform="bilibili",
        filter_overrides={"bilibili": filters_cfg},
        reference_time=reference_time,
    )


@dataclass
class CollectorConfig:
    mid: str
    target_count: int = 10
    mode: str = "full"  # "full" | "incremental"
    selection_strategy: str = "first_n_qualified"  # "first_n_qualified" | "top_n_channel"
    list_order: str = "pubdate"  # "pubdate" | "click"
    creator_name: Optional[str] = None
    max_scan: Optional[int] = None
    page_size: int = 30
    session_mode: str = "server_spi"
    cookies_file: Optional[str] = None
    cookie_header: Optional[str] = None
    browser_user_data_dir: Optional[str] = None
    cdp_url: Optional[str] = None
    captured_list_path: Optional[str] = None
    headless: bool = False
    login_wait_seconds: float = 0.0
    list_delay: float = 0.8
    detail_delay: float = 1.5
    metrics_ttl_seconds: int = 1800
    refresh_metrics: bool = False
    recheck_window_days: int = 0
    recheck_qualified: bool = False
    checkpoint_every: int = 10
    watermark_confirm_streak: int = 3
    filter_overrides: Optional[Dict[str, Any]] = None
    request_id: Optional[str] = None
    crawl_id: Optional[str] = None
    cache_path: Optional[Path] = None
    out_path: Optional[Path] = None
    checkpoint_path: Optional[Path] = None
    benchmark_out_path: Optional[Path] = None
    validate_schema_v11: bool = True
    work_dir: Path = field(default_factory=lambda: _POC_DIR / "out")


class BiliLocalCollector:
    """Modular, resumable, watermark-aware Bilibili local collector."""

    def __init__(
        self,
        source: Optional[BilibiliSource] = None,
        *,
        now_fn: Callable[[], datetime] = _now_tz8,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._injected_source = source
        self._now = now_fn
        self._time = time_fn

    def _make_source(self, cfg: CollectorConfig) -> BilibiliSource:
        if self._injected_source is not None:
            return self._injected_source
        if cfg.session_mode == "playwright_persistent":
            return PlaywrightBilibiliBrowserSource(
                browser_mode="persistent_chrome",
                user_data_dir=cfg.browser_user_data_dir,
                headless=cfg.headless,
                list_order=cfg.list_order,
                list_delay=cfg.list_delay,
                detail_delay=cfg.detail_delay,
                login_wait_seconds=cfg.login_wait_seconds,
            )
        if cfg.session_mode == "playwright_cdp":
            return PlaywrightBilibiliBrowserSource(
                browser_mode="cdp",
                cdp_url=cfg.cdp_url,
                list_order=cfg.list_order,
                list_delay=cfg.list_delay,
                detail_delay=cfg.detail_delay,
                login_wait_seconds=cfg.login_wait_seconds,
            )
        if cfg.session_mode == "captured_browser_list":
            if not cfg.captured_list_path:
                raise ValueError("session_mode='captured_browser_list' yêu cầu captured_list_path.")
            return CapturedBrowserListSource(
                cfg.captured_list_path,
                detail_delay=cfg.detail_delay,
                mid=cfg.mid,
            )
        return HttpBilibiliSource(
            session_mode=cfg.session_mode,
            cookies_file=cfg.cookies_file,
            cookie_header=cfg.cookie_header,
            list_delay=cfg.list_delay,
            detail_delay=cfg.detail_delay,
            time_fn=self._time,
        )

    def _build_output_doc(
        self,
        *,
        state: Dict[str, Any],
        stop_reason: str,
        crawled_at_iso: str,
        session_tag: str,
        incremental_meta: Dict[str, Any],
        cache_stats: Dict[str, int],
        ttl_seconds: int,
        last_error: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        filters_cfg = state["filters_config"]
        all_sorted = sort_and_filter_videos(state["qualified_items"], sort_by="views_desc")
        strategy = state.get("selection_strategy") or "first_n_qualified"
        target_cnt = int(state["target_count"])
        if strategy == "top_n_channel" and len(all_sorted) > target_cnt:
            items_sorted = all_sorted[:target_cnt]
            qualified_beyond_target = len(all_sorted) - target_cnt
        else:
            items_sorted = all_sorted
            qualified_beyond_target = 0

        listed_count = len(state["listed_bvids"])
        enriched_count = len(state["enriched_bvids"])
        reasons = dict(state["exclusion_reasons"])
        filter_excluded = sum(int(reasons.get(k, 0)) for k in ("over_duration", "below_views", "below_likes", "too_old", "missing_metrics"))
        notes_excluded = int(reasons.get("note", 0))
        pending_unenriched = len(state["pending_candidates"])

        exc_likes = filters_cfg.get("old_video_exception_min_likes")
        exc_views = filters_cfg.get("old_video_exception_min_views")
        max_dur = filters_cfg["max_duration_seconds"]
        max_age = filters_cfg["max_age_days"]

        creator_id = str(state["mid"])
        doc: Dict[str, Any] = {
            "schema_version": CREATOR_SCHEMA_VERSION,
            "request_id": state["request_id"],
            "crawl_id": state["crawl_id"],
            "platform": "bilibili",
            "creator": {
                "creator_id": creator_id,
                "creator_handle": state.get("creator_name"),
                "creator_name": state.get("creator_name"),
                "profile_url": f"https://space.bilibili.com/{creator_id}",
                "followers": None,
                "followers_display": None,
            },
            "crawl": {
                "crawled_at": crawled_at_iso,
                "method": "bilibili_api",
                "mode": state["mode"],
                "selection_strategy": strategy,
                "list_order": state.get("list_order") or "pubdate",
                "resumed_from_checkpoint": bool(state.get("resumed_count", 0) > 0),
                "session": session_tag,
                "filters": {
                    "min_likes": filters_cfg["min_likes"],
                    "min_views": filters_cfg["min_views"],
                    "metrics_logic": "AND",
                    "max_duration_seconds": max_dur,
                    "duration_rule": f"duration_seconds < {max_dur}, no exception",
                    "published_within_days": max_age,
                    "old_video_exception": {
                        "min_likes": exc_likes,
                        "min_views": exc_views,
                        "logic": f"(views >= {exc_views} OR likes >= {exc_likes}) waives the {max_age}-day window only",
                    },
                    "target_count": target_cnt,
                    "sort": "views desc",
                },
                "incremental": incremental_meta,
                "cache": {**cache_stats, "ttl_seconds": ttl_seconds},
                "stop_reason": stop_reason,
            },
            "stats": {
                "listed_count": listed_count,
                "enriched_count": enriched_count,
                "notes_excluded": notes_excluded,
                "filter_excluded": filter_excluded,
                "filter_exclusion_reasons": reasons,
                "pending_unenriched": pending_unenriched,
                "qualified_count": len(items_sorted),
                "qualified_total_found": len(all_sorted),
                "qualified_beyond_target": qualified_beyond_target,
                "target_count": target_cnt,
                "duplicates_in_registry": None,
                "stop_reason": stop_reason,
            },
            "items": items_sorted,
        }
        if last_error:
            doc["crawl"]["last_error"] = last_error
        return doc

    def run(
        self,
        cfg: CollectorConfig,
        *,
        resume_checkpoint_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        if cfg.selection_strategy not in ALLOWED_SELECTION_STRATEGIES:
            raise ValueError(f"selection_strategy không hợp lệ: {cfg.selection_strategy!r}")
        if cfg.list_order not in ALLOWED_LIST_ORDERS:
            raise ValueError(f"list_order không hợp lệ: {cfg.list_order!r}")

        t_start = self._time()
        now_dt = self._now()
        now_iso = now_dt.isoformat()
        stamp = now_dt.strftime("%Y%m%d_%H%M%S")

        cfg.work_dir.mkdir(parents=True, exist_ok=True)
        cache_path = Path(cfg.cache_path) if cfg.cache_path else (cfg.work_dir / "bili_collector_cache.json")
        cache = CollectorCacheStore(cache_path)

        resuming = resume_checkpoint_path is not None
        if resuming:
            ckpt_path = Path(resume_checkpoint_path)
            if not ckpt_path.is_file():
                raise FileNotFoundError(f"Không tìm thấy file checkpoint: {ckpt_path}")
            state = json.loads(ckpt_path.read_text(encoding="utf-8"))
            if int(state.get("checkpoint_version") or 0) != COLLECTOR_CHECKPOINT_VERSION:
                raise ValueError(f"Checkpoint version không khớp: {state.get('checkpoint_version')!r}")
            mid = str(state["mid"])
            if cfg.mid and str(cfg.mid) != mid:
                raise ValueError(f"Checkpoint mid={mid} không khớp tham số --mid={cfg.mid}.")
            filters_cfg = state["filters_config"]
            if cfg.filter_overrides is not None:
                candidate_cfg = resolve_filter_config("bilibili", cfg.filter_overrides)
                if _compute_filters_signature(mid, candidate_cfg) != state["filters_signature"]:
                    raise ValueError("Không thể resume checkpoint với bộ filter khác với phiên ban đầu.")
            if cfg.target_count and cfg.target_count > 0:
                state["target_count"] = int(cfg.target_count)
            state["resumed_count"] = int(state.get("resumed_count") or 0) + 1
            ref_dt = _parse_iso_dt(state["reference_time"]) or now_dt
            reference_time = state["reference_time"]
            out_path = Path(cfg.out_path) if cfg.out_path else Path(state["out_path"])
        else:
            mid = str(cfg.mid).strip()
            if not mid:
                raise ValueError("Thiếu Bilibili mid.")
            filters_cfg = resolve_filter_config("bilibili", cfg.filter_overrides)
            filters_sig = _compute_filters_signature(mid, filters_cfg)
            request_id = cfg.request_id or f"local_{stamp}_{mid}"
            crawl_id = cfg.crawl_id or f"ccr_{now_dt.strftime('%Y%m%d_%H%M')}_bilibili_{mid}"
            ckpt_path = Path(cfg.checkpoint_path) if cfg.checkpoint_path else (
                cfg.work_dir / f"checkpoint_bilibili_{mid}_{request_id}.json"
            )
            out_path = Path(cfg.out_path) if cfg.out_path else (
                cfg.work_dir / f"creator_crawl_bilibili_{mid}_{now_dt.strftime('%Y%m%d_%H%M')}_{request_id[-6:]}.json"
            )
            reference_time = now_iso
            ref_dt = now_dt
            state = {
                "checkpoint_version": COLLECTOR_CHECKPOINT_VERSION,
                "status": "in_progress",
                "request_id": request_id,
                "crawl_id": crawl_id,
                "mid": mid,
                "creator_name": cfg.creator_name,
                "mode": cfg.mode if cfg.mode in ("full", "incremental") else "full",
                "selection_strategy": cfg.selection_strategy,
                "list_order": cfg.list_order,
                "target_count": max(1, int(cfg.target_count or 10)),
                "max_scan": int(cfg.max_scan) if cfg.max_scan else None,
                "page_size": max(1, min(int(cfg.page_size or 30), 50)),
                "reference_time": reference_time,
                "filters_config": filters_cfg,
                "filters_signature": filters_sig,
                "out_path": str(out_path),
                "next_page": 1,
                "remote_total": None,
                "list_completed": False,
                "listed_bvids": [],
                "enriched_bvids": [],
                "pending_candidates": [],
                "qualified_items": [],
                "exclusion_reasons": _empty_exclusion_reasons(),
                "known_updates": {},
                "head_pubdate": None,
                "head_bvids": [],
                "head_page_observed": False,
                "scanned_floor_pubdate": None,
                "scanned_floor_bvid": None,
                "watermark_stop": False,
                "watermark_skipped_items": 0,
                "recheck_promoted": 0,
                "already_qualified_skipped": 0,
                "recheck_unchanged_skipped": 0,
                "consecutive_watermark_hits": 0,
                "consecutive_old_hits": 0,
                "consecutive_below_views_click": 0,
                "resumed_count": 0,
                "sessions": [],
            }

        source = self._make_source(cfg)
        owns_source = self._injected_source is None
        try:
            req_baseline = {
                "total": source.request_count,
                "nav": source.nav_requests,
                "spi": source.spi_requests,
                "list": source.list_requests,
                "detail": source.detail_requests,
            }

            listed_set: Set[str] = set(state["listed_bvids"])
            enriched_set: Set[str] = set(state["enriched_bvids"])
            qualified_bvids: Set[str] = {str(it["video_id"]) for it in state["qualified_items"]}
            strategy = state.get("selection_strategy") or "first_n_qualified"
            list_order = state.get("list_order") or "pubdate"
            can_use_pubdate_watermark = (state["mode"] == "incremental" and list_order == "pubdate")
            watermark = cache.get_watermark(mid) if can_use_pubdate_watermark else None
            wm_pubdate = coerce_exact_int(watermark.get("high_water_pubdate")) if watermark else None
            wm_bvids = set(watermark.get("high_water_bvids") or []) if watermark else set()
            known_states = dict(watermark.get("known_video_states") or {}) if watermark else {}
            recheck_sec = max(0, int(cfg.recheck_window_days or 0)) * 86400 if can_use_pubdate_watermark else 0
            wm_cutoff = (wm_pubdate - recheck_sec) if wm_pubdate is not None else None

            cache_stats = {"hits": 0, "misses": 0, "refreshed": 0}
            session_listed_added = 0
            session_candidates_added = 0
            session_enriched = 0
            session_qualified_added = 0
            t_list_sec = 0.0
            t_detail_sec = 0.0
            stop_reason: Optional[str] = None
            last_error: Optional[Dict[str, Any]] = None

            old_exc_disabled = (
                filters_cfg.get("old_video_exception_min_views") is None
                and filters_cfg.get("old_video_exception_min_likes") is None
            )
            session_tag = (
                cfg.session_mode if cfg.session_mode in ALLOWED_SESSION_MODES else "public"
            )

            incremental_meta = {
                "mode": state["mode"],
                "list_order": list_order,
                "recheck_window_days": int(cfg.recheck_window_days or 0),
                "watermark_present": watermark is not None,
                "watermark_pubdate_before": wm_pubdate,
                "watermark_bvids_before": sorted(wm_bvids),
                "watermark_stop": bool(state.get("watermark_stop", False)),
                "watermark_skipped_items": int(state.get("watermark_skipped_items", 0)),
                "recheck_promoted": int(state.get("recheck_promoted", 0)),
                "already_qualified_skipped": int(state.get("already_qualified_skipped", 0)),
                "recheck_unchanged_skipped": int(state.get("recheck_unchanged_skipped", 0)),
                "watermark_updated": False,
                "coverage_gap_below_floor": bool((watermark or {}).get("coverage_gap_below_floor", False)),
            }

            def _persist_checkpoint(active_stop_reason: str) -> None:
                doc_partial = self._build_output_doc(
                    state=state,
                    stop_reason=active_stop_reason if active_stop_reason in CREATOR_STOP_REASONS else "access_blocked",
                    crawled_at_iso=self._now().isoformat(),
                    session_tag=session_tag,
                    incremental_meta=incremental_meta,
                    cache_stats=cache_stats,
                    ttl_seconds=cfg.metrics_ttl_seconds,
                    last_error=last_error,
                )
                _atomic_write_json(out_path, doc_partial, indent=1)
                _atomic_write_json(ckpt_path, state, indent=2)
                cache.save()

            def _enrich_pending_queue() -> Optional[str]:
                nonlocal session_enriched, session_qualified_added, t_detail_sec, last_error
                t_d0 = self._time()
                detail_since_ckpt = 0
                try:
                    while state["pending_candidates"]:
                        if strategy == "first_n_qualified" and len(state["qualified_items"]) >= state["target_count"]:
                            return "target_reached"

                        cand = state["pending_candidates"][0]
                        bvid = str(cand["bvid"])
                        if bvid in enriched_set:
                            state["pending_candidates"].pop(0)
                            continue

                        list_views = coerce_exact_int(cand.get("views"))
                        cached_detail, cache_status = cache.get_valid_detail_metrics(
                            bvid,
                            now_dt=self._now(),
                            ttl_seconds=cfg.metrics_ttl_seconds,
                            list_views=list_views,
                            refresh_metrics=cfg.refresh_metrics,
                        )

                        if cached_detail is not None:
                            cache_stats["hits"] += 1
                            detail_data = cached_detail
                            item_crawled_at = str(cached_detail["metrics_crawled_at"])
                        else:
                            try:
                                detail_data = source.fetch_detail(bvid)
                            except BlockedCrawlError as blk:
                                last_error = blk.to_dict()
                                return blk.stop_reason
                            if cache_status in ("ttl_expired", "views_changed", "refresh_forced"):
                                cache_stats["refreshed"] += 1
                            else:
                                cache_stats["misses"] += 1
                            item_crawled_at = self._now().isoformat()
                            if detail_data is not None:
                                cache.store_detail_metrics(bvid, detail_data, crawled_at=item_crawled_at)

                        # Pop only AFTER fetch completed/succeeded so interruption never loses this candidate!
                        state["pending_candidates"].pop(0)
                        enriched_set.add(bvid)
                        state["enriched_bvids"].append(bvid)
                        session_enriched += 1
                        detail_since_ckpt += 1

                        if detail_data is None:
                            state["exclusion_reasons"]["missing_metrics"] += 1
                            state["known_updates"][bvid] = {
                                "status": "excluded",
                                "reason": "missing_metrics",
                                "views_at_check": list_views,
                                "likes_at_check": None,
                            }
                        else:
                            if not state.get("creator_name"):
                                owner_obj = detail_data.get("owner") or {}
                                if str(owner_obj.get("mid") or "") == str(mid):
                                    owner_name = str(owner_obj.get("name") or "").strip()
                                    if owner_name:
                                        state["creator_name"] = owner_name

                            item = build_schema_v11_item(detail_data, creator_id=mid, crawled_at=item_crawled_at)
                            f_res = evaluate_detail_against_phase1(
                                item,
                                creator_meta={"creator_id": mid},
                                filters_cfg=filters_cfg,
                                reference_time=reference_time,
                            )
                            if f_res["filter_status"] == "passed":
                                if bvid not in qualified_bvids:
                                    qualified_bvids.add(bvid)
                                    state["qualified_items"].append(item)
                                    session_qualified_added += 1
                                state["known_updates"][bvid] = {
                                    "status": "qualified",
                                    "reason": "passed",
                                    "views_at_check": item["views"],
                                    "likes_at_check": item["likes"],
                                }
                            else:
                                bucket = _map_phase1_failure_to_schema_bucket(f_res)
                                state["exclusion_reasons"][bucket] += 1
                                state["known_updates"][bvid] = {
                                    "status": "excluded",
                                    "reason": bucket,
                                    "views_at_check": item["views"],
                                    "likes_at_check": item["likes"],
                                }

                        if strategy == "first_n_qualified" and len(state["qualified_items"]) >= state["target_count"]:
                            return "target_reached"

                        if cfg.checkpoint_every > 0 and detail_since_ckpt >= cfg.checkpoint_every:
                            detail_since_ckpt = 0
                            _persist_checkpoint("rate_limited")
                    return None
                finally:
                    t_detail_sec += self._time() - t_d0

            try:
                # Step 0: Already reached target or finish leftover queue from checkpoint before paging
                if strategy == "first_n_qualified" and len(state["qualified_items"]) >= state["target_count"]:
                    stop_reason = "target_reached"
                elif state["pending_candidates"]:
                    stop_reason = _enrich_pending_queue()

                # Step 1: Interleaved Page-by-Page List + Early Filter + Candidate Enrich
                while stop_reason is None and not state.get("list_completed", False):
                    if state["max_scan"] and len(state["listed_bvids"]) >= state["max_scan"]:
                        stop_reason = "scan_limit_reached"
                        break

                    pn = int(state["next_page"])
                    t_l0 = self._time()
                    try:
                        data = source.fetch_list_page(mid, pn, state["page_size"])
                    except BlockedCrawlError as blk:
                        t_list_sec += self._time() - t_l0
                        last_error = blk.to_dict()
                        stop_reason = blk.stop_reason
                        break
                    t_list_sec += self._time() - t_l0

                    page_meta = data.get("page") or {}
                    actual_ps = coerce_exact_int(page_meta.get("ps")) or state["page_size"]
                    if state["remote_total"] is None:
                        state["remote_total"] = coerce_exact_int(page_meta.get("count"))
                    vlist = (data.get("list") or {}).get("vlist") or []
                    if not vlist:
                        state["list_completed"] = True
                        stop_reason = "profile_exhausted"
                        break

                    # Record head of pubdate stream once Page 1 finishes cleanly
                    if pn == 1 and list_order == "pubdate" and not state["head_page_observed"]:
                        state["head_page_observed"] = True
                        max_pub = max((coerce_exact_int(x.get("created")) or 0) for x in vlist)
                        if max_pub > 0:
                            state["head_pubdate"] = max_pub
                            state["head_bvids"] = [
                                str(x.get("bvid"))
                                for x in vlist
                                if coerce_exact_int(x.get("created")) == max_pub and x.get("bvid")
                            ]

                    if not state.get("creator_name"):
                        matched_author = next(
                            (str(x.get("author") or "").strip() for x in vlist if str(x.get("mid") or "") == str(mid) and str(x.get("author") or "").strip()),
                            "",
                        )
                        if matched_author:
                            state["creator_name"] = matched_author

                    tier1_cands: List[Dict[str, Any]] = []
                    tier2_cands: List[Dict[str, Any]] = []
                    hit_scan_limit = False
                    hit_watermark = False
                    hit_age_window_end = False
                    hit_click_views_floor = False

                    for raw_it in vlist:
                        if state["max_scan"] and len(state["listed_bvids"]) >= state["max_scan"]:
                            hit_scan_limit = True
                            break

                        bvid = str(raw_it.get("bvid") or "").strip()
                        created_ts = coerce_exact_int(raw_it.get("created"))
                        views_now = coerce_exact_int(raw_it.get("play"))

                        # Cross-page dedup in case creator uploaded while paginating
                        if bvid and bvid in listed_set:
                            continue

                        # Incremental watermark & delayed-virality recheck logic (pubdate order only)
                        recheck_tag = False
                        if can_use_pubdate_watermark and wm_pubdate is not None and bvid:
                            in_recheck_band = (
                                recheck_sec > 0
                                and wm_cutoff is not None
                                and created_ts is not None
                                and created_ts >= wm_cutoff
                                and (created_ts < wm_pubdate or bvid in wm_bvids)
                            )
                            past_cutoff = (
                                (bvid in wm_bvids and recheck_sec == 0)
                                or (wm_cutoff is not None and created_ts is not None and created_ts < wm_cutoff)
                            )
                            if past_cutoff:
                                state["consecutive_watermark_hits"] = int(state.get("consecutive_watermark_hits", 0)) + 1
                                state["watermark_skipped_items"] = int(state.get("watermark_skipped_items", 0)) + 1
                                if state["consecutive_watermark_hits"] >= max(1, cfg.watermark_confirm_streak):
                                    hit_watermark = True
                                    state["watermark_stop"] = True
                                    break
                                continue
                            else:
                                state["consecutive_watermark_hits"] = 0

                            if in_recheck_band and bvid in known_states:
                                known = known_states[bvid]
                                k_status = known.get("status")
                                k_reason = known.get("reason")
                                k_views = coerce_exact_int(known.get("views_at_check"))
                                if k_status == "qualified" and not cfg.recheck_qualified:
                                    state["already_qualified_skipped"] = int(state.get("already_qualified_skipped", 0)) + 1
                                    continue
                                if k_status == "excluded":
                                    if k_reason == "over_duration":
                                        state["recheck_unchanged_skipped"] = int(state.get("recheck_unchanged_skipped", 0)) + 1
                                        continue
                                    if k_reason == "below_views" and views_now is not None and views_now < int(filters_cfg.get("min_views") or 0):
                                        state["recheck_unchanged_skipped"] = int(state.get("recheck_unchanged_skipped", 0)) + 1
                                        continue
                                    if k_reason in ("below_likes", "too_old") and views_now is not None and k_views is not None and views_now <= k_views and not cfg.refresh_metrics:
                                        state["recheck_unchanged_skipped"] = int(state.get("recheck_unchanged_skipped", 0)) + 1
                                        continue
                                    recheck_tag = True

                        if not bvid:
                            state["exclusion_reasons"]["note"] += 1
                            continue

                        listed_set.add(bvid)
                        state["listed_bvids"].append(bvid)
                        session_listed_added += 1
                        if recheck_tag:
                            state["recheck_promoted"] = int(state.get("recheck_promoted", 0)) + 1
                        if created_ts is not None and (
                            state.get("scanned_floor_pubdate") is None or created_ts < int(state["scanned_floor_pubdate"])
                        ):
                            state["scanned_floor_pubdate"] = created_ts
                            state["scanned_floor_bvid"] = bvid
                        cache.upsert_video_metadata(bvid, raw_it, now_iso=now_iso)

                        keep, tier, reason_bucket, extracted = evaluate_list_stage_candidate(
                            raw_it,
                            filters_cfg=filters_cfg,
                            ref_dt=ref_dt,
                        )
                        if not keep:
                            state["exclusion_reasons"][reason_bucket] += 1
                            state["known_updates"][bvid] = {
                                "status": "excluded",
                                "reason": reason_bucket,
                                "views_at_check": views_now,
                                "likes_at_check": None,
                            }
                            if reason_bucket == "below_views" and list_order == "click":
                                state["consecutive_below_views_click"] = int(state.get("consecutive_below_views_click", 0)) + 1
                                if state["consecutive_below_views_click"] >= 5:
                                    hit_click_views_floor = True
                                    break
                            else:
                                state["consecutive_below_views_click"] = 0

                            if reason_bucket == "too_old" and old_exc_disabled:
                                state["consecutive_old_hits"] = int(state.get("consecutive_old_hits", 0)) + 1
                                if state["consecutive_old_hits"] >= 5:
                                    hit_age_window_end = True
                                    break
                            else:
                                state["consecutive_old_hits"] = 0
                            continue

                        state["consecutive_old_hits"] = 0
                        state["consecutive_below_views_click"] = 0
                        if tier == 1:
                            tier1_cands.append(extracted)
                        else:
                            tier2_cands.append(extracted)
                        session_candidates_added += 1

                    # Order page candidates: Tier 1 first (highest views desc), then Tier 2 (highest views desc)
                    tier1_cands.sort(key=lambda c: -(c.get("views") or 0))
                    tier2_cands.sort(key=lambda c: -(c.get("views") or 0))
                    state["pending_candidates"].extend(tier1_cands)
                    state["pending_candidates"].extend(tier2_cands)

                    state["next_page"] = pn + 1
                    seen_end_pos = (pn - 1) * actual_ps + len(vlist)
                    if hit_watermark or hit_age_window_end or hit_click_views_floor:
                        state["list_completed"] = True
                    elif len(vlist) < actual_ps:
                        state["list_completed"] = True
                    elif state["remote_total"] is not None and (
                        len(state["listed_bvids"]) >= state["remote_total"]
                        or seen_end_pos >= state["remote_total"]
                    ):
                        state["list_completed"] = True

                    # Enrich page's candidates immediately -> enables Early Stop on target_reached (for first_n_qualified)!
                    enrich_stop = _enrich_pending_queue()
                    if enrich_stop:
                        stop_reason = enrich_stop
                        break

                    if hit_scan_limit or (state["max_scan"] and len(state["listed_bvids"]) >= state["max_scan"]):
                        stop_reason = "scan_limit_reached"
                        break

                    if state["list_completed"]:
                        stop_reason = "profile_exhausted"
                        break

                    # Persist checkpoint between pages cleanly
                    _persist_checkpoint("rate_limited")

                if stop_reason is None:
                    stop_reason = "profile_exhausted"

            except KeyboardInterrupt:
                stop_reason = "rate_limited"
                last_error = {"stop_reason": "rate_limited", "message": "Interrupted by user (SIGINT)"}
            except Exception as exc:
                last_error = {"stop_reason": "access_blocked", "message": f"Unexpected runtime error: {exc}"}
                state["status"] = "interrupted"
                _atomic_write_json(ckpt_path, state, indent=2)
                cache.save()
                raise

            # Finalize state & watermark
            is_blocked = stop_reason in CREATOR_BLOCKED_STOP_REASONS
            state["status"] = "interrupted" if is_blocked else "completed"
            finished_dt = self._now()
            finished_iso = finished_dt.isoformat()

            full_backfill_done = (
                not is_blocked
                and state["mode"] == "full"
                and list_order == "pubdate"
                and stop_reason == "profile_exhausted"
            )
            if not is_blocked and list_order == "pubdate" and state.get("head_page_observed") and state.get("head_pubdate"):
                cache.update_watermark(
                    mid,
                    high_water_pubdate=state["head_pubdate"],
                    high_water_bvids=state.get("head_bvids") or [],
                    stop_reason=stop_reason,
                    mode=state["mode"],
                    completed_at=finished_iso,
                    scanned_floor_pubdate=state.get("scanned_floor_pubdate"),
                    scanned_floor_bvid=state.get("scanned_floor_bvid"),
                    scanned_count=len(state["listed_bvids"]),
                    full_backfill_completed=full_backfill_done,
                    known_updates=state.get("known_updates") or {},
                )
                wm_after = cache.get_watermark(mid) or {}
                incremental_meta["watermark_updated"] = True
                incremental_meta["watermark_pubdate_after"] = wm_after.get("high_water_pubdate")
                incremental_meta["full_backfill_completed"] = bool(wm_after.get("full_backfill_completed", False))
                incremental_meta["coverage_gap_below_floor"] = bool(wm_after.get("coverage_gap_below_floor", False))
                incremental_meta["scanned_floor_pubdate"] = wm_after.get("scanned_floor_pubdate")
            else:
                incremental_meta["watermark_updated"] = False
                incremental_meta["watermark_pubdate_after"] = wm_pubdate

            incremental_meta["watermark_stop"] = bool(state.get("watermark_stop", False))
            incremental_meta["watermark_skipped_items"] = int(state.get("watermark_skipped_items", 0))
            incremental_meta["recheck_promoted"] = int(state.get("recheck_promoted", 0))
            incremental_meta["already_qualified_skipped"] = int(state.get("already_qualified_skipped", 0))
            incremental_meta["recheck_unchanged_skipped"] = int(state.get("recheck_unchanged_skipped", 0))

            session_reqs = {
                "total": source.request_count - req_baseline["total"],
                "nav": source.nav_requests - req_baseline["nav"],
                "spi": source.spi_requests - req_baseline["spi"],
                "list": source.list_requests - req_baseline["list"],
                "detail": source.detail_requests - req_baseline["detail"],
            }
            total_elapsed = round(self._time() - t_start, 3)

            session_record = {
                "session_seq": len(state["sessions"]) + 1,
                "mode": "resume" if resuming else state["mode"],
                "started_at": now_iso,
                "ended_at": finished_iso,
                "stop_reason": stop_reason,
                "requests": session_reqs,
                "counts": {
                    "listed_added": session_listed_added,
                    "candidates_added": session_candidates_added,
                    "enriched_in_session": session_enriched,
                    "qualified_added": session_qualified_added,
                },
                "cache": dict(cache_stats),
                "timings": {
                    "list_seconds": round(t_list_sec, 3),
                    "detail_seconds": round(t_detail_sec, 3),
                    "total_seconds": total_elapsed,
                },
            }
            state["sessions"].append(session_record)

            doc = self._build_output_doc(
                state=state,
                stop_reason=stop_reason,
                crawled_at_iso=finished_iso,
                session_tag=session_tag,
                incremental_meta=incremental_meta,
                cache_stats=cache_stats,
                ttl_seconds=cfg.metrics_ttl_seconds,
                last_error=last_error,
            )

            if cfg.validate_schema_v11:
                parse_creator_crawl_payload(doc)

            _atomic_write_json(out_path, doc, indent=1)
            _atomic_write_json(ckpt_path, state, indent=2)
            cache.save()

            cum_reqs = {
                k: sum(int((s.get("requests") or {}).get(k, 0)) for s in state["sessions"])
                for k in ("total", "nav", "spi", "list", "detail")
            }
            cum_seconds = round(sum(float((s.get("timings") or {}).get("total_seconds", 0.0)) for s in state["sessions"]), 3)

            benchmark = {
                "request_id": state["request_id"],
                "crawl_id": state["crawl_id"],
                "mid": mid,
                "mode": "resume" if resuming else state["mode"],
                "selection_strategy": strategy,
                "list_order": list_order,
                "stop_reason": stop_reason,
                "status": state["status"],
                "out_path": str(out_path),
                "checkpoint_path": str(ckpt_path),
                "cache_path": str(cache_path),
                "session": session_record,
                "cumulative": {
                    "sessions_count": len(state["sessions"]),
                    "requests": cum_reqs,
                    "listed_count": doc["stats"]["listed_count"],
                    "enriched_count": doc["stats"]["enriched_count"],
                    "qualified_count": doc["stats"]["qualified_count"],
                    "qualified_total_found": doc["stats"]["qualified_total_found"],
                    "qualified_beyond_target": doc["stats"]["qualified_beyond_target"],
                    "filter_excluded": doc["stats"]["filter_excluded"],
                    "pending_unenriched": doc["stats"]["pending_unenriched"],
                    "total_seconds": cum_seconds,
                },
                "incremental": incremental_meta,
            }
            if cfg.benchmark_out_path:
                _atomic_write_json(Path(cfg.benchmark_out_path), benchmark, indent=2)

            return {"doc": doc, "benchmark": benchmark, "state": state}
        finally:
            if owns_source and hasattr(source, "close"):
                try:
                    source.close()
                except Exception:
                    pass


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Standalone Bilibili Local Collector (Architect-Reviewed POC)")
    ap.add_argument("--mid", default="", help="Bilibili creator mid (required unless --resume)")
    ap.add_argument("--creator-name", default=None)
    ap.add_argument("--target", type=int, default=10)
    ap.add_argument("--mode", choices=("full", "incremental"), default="full")
    ap.add_argument("--selection-strategy", choices=ALLOWED_SELECTION_STRATEGIES, default="first_n_qualified")
    ap.add_argument("--list-order", choices=ALLOWED_LIST_ORDERS, default="pubdate")
    ap.add_argument("--recheck-days", type=int, default=0)
    ap.add_argument("--recheck-qualified", action="store_true")
    ap.add_argument("--resume", default=None, help="Path to checkpoint JSON to resume")
    ap.add_argument("--max-scan", type=int, default=None)
    ap.add_argument("--page-size", type=int, default=30)
    ap.add_argument("--session-mode", choices=ALLOWED_SESSION_MODES, default="server_spi")
    ap.add_argument("--cookies-file", default=None, help="Netscape cookies.txt path (in-memory only)")
    ap.add_argument("--browser-profile-dir", default=None, help="Chrome persistent profile directory")
    ap.add_argument("--cdp-url", default=None, help="Explicit Chrome DevTools endpoint e.g. http://127.0.0.1:9222")
    ap.add_argument("--captured-list", default=None, help="JSON file of browser-captured arc/search pages")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--login-wait-seconds", type=float, default=0.0)
    ap.add_argument("--list-delay", type=float, default=0.8)
    ap.add_argument("--detail-delay", type=float, default=1.5)
    ap.add_argument("--metrics-ttl", type=int, default=1800)
    ap.add_argument("--refresh-metrics", action="store_true")
    ap.add_argument("--checkpoint-every", type=int, default=10)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--checkpoint-out", default=None)
    ap.add_argument("--benchmark-out", default=None)
    ap.add_argument("--request-id", default=None)
    ap.add_argument("--work-dir", default=str(_POC_DIR / "out"))
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if not args.resume and not str(args.mid or "").strip():
        print("Error: --mid is required unless --resume is supplied.", file=sys.stderr)
        return 2
    cfg = CollectorConfig(
        mid=str(args.mid or "").strip(),
        target_count=args.target,
        mode=args.mode,
        selection_strategy=args.selection_strategy,
        list_order=args.list_order,
        recheck_window_days=args.recheck_days,
        recheck_qualified=args.recheck_qualified,
        creator_name=args.creator_name,
        max_scan=args.max_scan,
        page_size=args.page_size,
        session_mode=args.session_mode,
        cookies_file=args.cookies_file,
        browser_user_data_dir=args.browser_profile_dir,
        cdp_url=args.cdp_url,
        captured_list_path=args.captured_list,
        headless=args.headless,
        login_wait_seconds=args.login_wait_seconds,
        list_delay=args.list_delay,
        detail_delay=args.detail_delay,
        metrics_ttl_seconds=args.metrics_ttl,
        refresh_metrics=args.refresh_metrics,
        checkpoint_every=args.checkpoint_every,
        request_id=args.request_id,
        cache_path=Path(args.cache) if args.cache else None,
        out_path=Path(args.out) if args.out else None,
        checkpoint_path=Path(args.checkpoint_out) if args.checkpoint_out else None,
        benchmark_out_path=Path(args.benchmark_out) if args.benchmark_out else None,
        work_dir=Path(args.work_dir),
    )
    collector = BiliLocalCollector()
    result = collector.run(cfg, resume_checkpoint_path=Path(args.resume) if args.resume else None)
    print(json.dumps(result["benchmark"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
