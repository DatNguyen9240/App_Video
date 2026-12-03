"""Tests for TASK 04B: Cookie-injected Playwright Collector (Douyin + Bilibili)."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for _p in (str(ROOT_DIR), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_ui
from creator_reup import (
    CookieValidationError,
    CreatorReupStore,
    PlaywrightSessionManager,
    parse_cookies_for_playwright,
    run_bilibili_local_crawl,
    run_douyin_local_crawl,
)


def test_cookie_parser_formats_domain_isolation_and_expiration():
    now_ts = 1_800_000_000

    # 1) Netscape format + cross-platform domain isolation
    netscape = (
        "# Netscape HTTP Cookie File\n"
        f".douyin.com\tTRUE\t/\tTRUE\t{now_ts + 3600}\tttwid\tdy_tok_val\n"
        f".bilibili.com\tTRUE\t/\tTRUE\t{now_ts + 3600}\tSESSDATA\tbili_tok_val\n"
        f".douyin.com\tTRUE\t/\tTRUE\t{now_ts - 10}\tsessionid\texpired_val\n"
    )
    dy_parsed = parse_cookies_for_playwright(netscape, platform="douyin", now_ts=now_ts)
    assert dy_parsed["format"] == "netscape"
    assert dy_parsed["valid_count"] == 1
    assert dy_parsed["expired_count"] == 1
    assert dy_parsed["rejected_other_domain_count"] == 1
    assert dy_parsed["cookie_names"] == ["ttwid"]
    assert dy_parsed["cookies"][0]["domain"] == ".douyin.com"

    # 2) Raw Cookie header
    bi_parsed = parse_cookies_for_playwright(
        "Cookie: SESSDATA=b_sess; bili_jct=b_jct; DedeUserID=546195",
        target_url="https://space.bilibili.com/546195",
        now_ts=now_ts,
    )
    assert bi_parsed["format"] == "header"
    assert bi_parsed["platform"] == "bilibili"
    assert set(bi_parsed["cookie_names"]) == {"SESSDATA", "bili_jct", "DedeUserID"}

    # 3) Playwright storage_state JSON
    ss_json = json.dumps({
        "cookies": [
            {"name": "sessionid", "value": "sec_v", "domain": ".douyin.com", "httpOnly": True, "secure": True, "sameSite": "None"},
            {"name": "SESSDATA", "value": "b_v", "domain": ".bilibili.com"},
        ]
    })
    ss_parsed = parse_cookies_for_playwright(ss_json, platform="douyin", now_ts=now_ts)
    assert ss_parsed["format"] == "json"
    assert ss_parsed["valid_count"] == 1
    assert ss_parsed["rejected_other_domain_count"] == 1
    assert ss_parsed["cookies"][0]["sameSite"] == "None"
    assert ss_parsed["cookies"][0]["httpOnly"] is True

    # 4) Expired cookies & missing auth key rejected clearly
    with pytest.raises(CookieValidationError, match="hết hạn"):
        parse_cookies_for_playwright(f".douyin.com\tTRUE\t/\tTRUE\t{now_ts - 5}\tttwid\told", platform="douyin", now_ts=now_ts)
    with pytest.raises(CookieValidationError, match="thiếu cookie xác thực"):
        parse_cookies_for_playwright("foo=bar; baz=qux", platform="bilibili", now_ts=now_ts)


def test_playwright_session_manager_injection_and_cleanup():
    events = []

    class _FakePage:
        def set_default_timeout(self, ms):
            events.append(("timeout", ms))

        def close(self):
            events.append(("page_close",))

    class _FakeContext:
        def add_cookies(self, cookies):
            events.append(("add_cookies", [c["name"] for c in cookies]))

        def new_page(self):
            return _FakePage()

        def clear_cookies(self):
            events.append(("clear_cookies",))

        def close(self):
            events.append(("context_close",))

    class _FakeBrowser:
        def new_context(self, **kwargs):
            events.append(("new_context",))
            return _FakeContext()

        def close(self):
            events.append(("browser_close",))

    class _FakePW:
        class chromium:
            @staticmethod
            def launch(headless=True):
                events.append(("launch", headless))
                return _FakeBrowser()

    class _FakeCM:
        def __enter__(self):
            return _FakePW()

        def __exit__(self, *args):
            events.append(("pw_exit",))

    parsed = parse_cookies_for_playwright("SESSDATA=s1; bili_jct=j1", platform="bilibili")
    with PlaywrightSessionManager(cookies=parsed["cookies"], platform="bilibili", playwright_factory=lambda: _FakeCM()) as sess:
        assert sess.page is not None
    assert ("add_cookies", ["SESSDATA", "bili_jct"]) in events
    assert ("clear_cookies",) in events
    assert ("context_close",) in events
    assert ("browser_close",) in events


def test_douyin_crawl_checkpoint_watermark_and_captcha_stop(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "store"))
    cookies_txt = "ttwid=t1; sessionid=s1"

    class _FakeDouyinSource:
        def __init__(self, stop_reason="profile_exhausted", posts=None):
            self.stop_reason = stop_reason
            self.posts = posts or []
            self.seen_cookies = []

        def fetch_profile_and_posts(self, **kwargs):
            self.seen_cookies = [c["name"] for c in kwargs["cookies"]]
            return {
                "creator": {"creator_id": kwargs["creator_id"], "creator_name": "TesterDY", "profile_url": kwargs["profile_url"]},
                "raw_posts": self.posts,
                "stop_reason": self.stop_reason,
                "http_status": 403 if self.stop_reason == "captcha_required" else 200,
            }

    post1 = {
        "aweme_id": "7689276803429168249",
        "desc": "Douyin video 1",
        "create_time": int(time.time()) - 3600,
        "video": {"duration": 45000},
        "statistics": {"digg_count": 12000, "comment_count": 120, "share_count": 50},
    }
    post2 = {
        "aweme_id": "7689276803429168250",
        "desc": "Douyin video 2",
        "create_time": int(time.time()) - 1800,
        "video": {"duration": 60000},
        "statistics": {"digg_count": 15000, "comment_count": 200, "share_count": 80},
    }

    # 1) CAPTCHA stop saves checkpoint with partial item
    src1 = _FakeDouyinSource(stop_reason="captcha_required", posts=[post1])
    res1 = run_douyin_local_crawl(
        store,
        profile_url="https://www.douyin.com/user/MS4wLjABAAAA_TEST1",
        cookies_text=cookies_txt,
        requested_count=5,
        source=src1,
    )
    assert res1["blocked"] is True
    assert res1["stop_reason"] == "captcha_required"
    assert src1.seen_cookies == ["ttwid", "sessionid"]
    # Never leak cookie values into JSON output
    raw_out = Path(res1["output_path"]).read_text(encoding="utf-8")
    assert "t1" not in raw_out or "s1" not in raw_out
    assert Path(res1["checkpoint_path"]).exists()

    # 2) Resume from checkpoint with post2 -> merges post1 + post2 without duplicating post1
    src2 = _FakeDouyinSource(stop_reason="profile_exhausted", posts=[post1, post2])
    res2 = run_douyin_local_crawl(
        store,
        profile_url="https://www.douyin.com/user/MS4wLjABAAAA_TEST1",
        cookies_text=cookies_txt,
        requested_count=5,
        request_id=res1["request"]["request_id"],
        resume_checkpoint_path=res1["checkpoint_path"],
        source=src2,
    )
    assert res2["blocked"] is False
    dy_videos = store.query_videos(platform="douyin", limit=20)
    assert {v["source_video_id"] for v in dy_videos} == {"7689276803429168249", "7689276803429168250"}

    # 3) Incremental mode skips already-watermarked items
    res3 = run_douyin_local_crawl(
        store,
        profile_url="https://www.douyin.com/user/MS4wLjABAAAA_TEST1",
        cookies_text=cookies_txt,
        requested_count=5,
        mode="incremental",
        source=_FakeDouyinSource(stop_reason="profile_exhausted", posts=[post1, post2]),
    )
    assert res3["stats"]["qualified_count"] == 0


def test_concurrent_douyin_and_bilibili_crawls_never_mix_cookies(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "store"))
    barrier = threading.Barrier(2, timeout=5.0)
    seen = {}

    class _FakeDouyinSrc:
        def fetch_profile_and_posts(self, **kwargs):
            barrier.wait()
            seen["douyin"] = [c["name"] for c in kwargs["cookies"]]
            return {
                "creator": {"creator_id": kwargs["creator_id"], "profile_url": kwargs["profile_url"]},
                "raw_posts": [{
                    "aweme_id": "7689276803429168999",
                    "desc": "DY concurrent",
                    "create_time": int(time.time()) - 1000,
                    "video": {"duration": 30000},
                    "statistics": {"digg_count": 9000},
                }],
                "stop_reason": "target_reached",
            }

    class _FakeBiliSrc:
        request_count = nav_requests = spi_requests = list_requests = detail_requests = 0

        def fetch_list_page(self, mid, pn, ps):
            barrier.wait()
            self.list_requests += 1
            return {
                "list": {
                    "vlist": [{
                        "bvid": "BV1xx411c7mD",
                        "aid": 170001,
                        "title": "Bili concurrent",
                        "length": "01:00",
                        "created": int(time.time()) - 1000,
                        "play": 120000,
                        "mid": int(mid),
                        "author": "TesterBili",
                    }]
                },
                "page": {"count": 1},
            }

        def fetch_detail(self, bvid):
            self.detail_requests += 1
            return {
                "bvid": bvid,
                "aid": 170001,
                "title": "Bili concurrent",
                "duration": 60,
                "pubdate": int(time.time()) - 1000,
                "stat": {"view": 120000, "like": 9500, "reply": 50, "share": 20, "favorite": 100},
                "owner": {"mid": 546195, "name": "TesterBili"},
            }

    errs = []

    def _run_dy():
        try:
            run_douyin_local_crawl(
                store,
                profile_url="https://www.douyin.com/user/MS4wLjABAAAA_CONC",
                cookies_text="ttwid=dy_only; sessionid=dy_sec",
                requested_count=1,
                source=_FakeDouyinSrc(),
            )
        except Exception as exc:
            errs.append(exc)

    def _run_bi():
        try:
            run_bilibili_local_crawl(
                store,
                profile_url="https://space.bilibili.com/546195",
                cookies_text="SESSDATA=bi_only; bili_jct=bi_jct",
                requested_count=1,
                source=_FakeBiliSrc(),
            )
        except Exception as exc:
            errs.append(exc)

    t1 = threading.Thread(target=_run_dy)
    t2 = threading.Thread(target=_run_bi)
    t1.start(); t2.start()
    t1.join(timeout=10); t2.join(timeout=10)
    assert errs == []
    assert seen["douyin"] == ["ttwid", "sessionid"]
    assert len(store.query_videos(platform="douyin")) == 1
    assert len(store.query_videos(platform="bilibili")) == 1


def test_flask_crawl_with_cookie_endpoint_rejects_invalid_and_never_leaks_secrets(tmp_path, monkeypatch):
    store = CreatorReupStore(data_dir=str(tmp_path / "store"))
    monkeypatch.setattr(app_ui, "get_creator_reup_runtime", lambda: {"store": store})
    app_ui.app.config["TESTING"] = True
    client = app_ui.app.test_client()

    # Missing cookie -> 400
    r_bad = client.post("/api/creator_reup/crawl_with_cookie", json={"profile_url": "https://space.bilibili.com/546195"})
    assert r_bad.status_code == 400

    # Wrong-platform cookie -> 400 without leaking value
    r_wrong = client.post(
        "/api/creator_reup/crawl_with_cookie",
        json={"profile_url": "https://space.bilibili.com/546195", "cookies_text": "ttwid=SUPER_SECRET_DY_VAL"},
    )
    assert r_wrong.status_code == 400
    assert "SUPER_SECRET_DY_VAL" not in r_wrong.get_data(as_text=True)


def test_douyin_pagination_stop_reason_respects_has_more_and_aweme_count(tmp_path):
    store = CreatorReupStore(data_dir=str(tmp_path / "store"))
    cookies_txt = "ttwid=t1; sessionid=s1"

    class _FakeScrollLimitSrc:
        def fetch_profile_and_posts(self, **kwargs):
            return {
                "creator": {"creator_id": kwargs["creator_id"], "aweme_count": 500, "profile_url": kwargs["profile_url"]},
                "raw_posts": [{
                    "aweme_id": "7689276803429168333",
                    "desc": "Low likes item",
                    "create_time": int(time.time()) - 1000,
                    "video": {"duration": 30000},
                    "statistics": {"digg_count": 100},
                }],
                "stop_reason": "scan_limit_reached",
                "has_more": True,
                "post_pages_seen": 1,
            }

    res = run_douyin_local_crawl(
        store,
        profile_url="https://www.douyin.com/user/MS4wLjABAAAA_PAG",
        cookies_text=cookies_txt,
        requested_count=5,
        source=_FakeScrollLimitSrc(),
    )
    assert res["stop_reason"] == "scan_limit_reached"
    assert res["stats"]["creator_aweme_count"] == 500
    assert any(k.startswith("likes_below_min") for k in res["stats"]["filter_exclusion_reasons"])
