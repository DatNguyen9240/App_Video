"""
TikTok Data Collection POC Runner (Isolated from App_Video dependencies & production data)
Evaluates davidteather/tiktok-api (TikTokApi v7.3.5) against Data Contract V2.
Tests standard headless browser modes documented by TikTokApi (chromium, webkit, firefox)
with strict bounded retries and zero CAPTCHA bypass.
"""

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from TikTokApi import TikTokApi
from TikTokApi.exceptions import CaptchaException, EmptyResponseException

OUT_DIR = Path(__file__).resolve().parent
OUT_JSON = OUT_DIR / "tiktok_poc_result.json"

VIETNAMESE_DIACRITIC_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
    re.IGNORECASE,
)

PRODUCT_KEYWORDS = (
    "review",
    "unbox",
    "swatch",
    "shopee",
    "tiktokshop",
    "giỏ hàng",
    "link",
    "mua",
    "giá",
    "sale",
    "voucher",
    "son",
    "kem",
    "serum",
    "toner",
    "skincare",
    "makeup",
    "mỹ phẩm",
    "đồ gia dụng",
    "tai nghe",
    "pass",
    "deal",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def classify_affiliate_potential(caption: Optional[str], hashtags: Optional[List[str]]) -> Tuple[str, str]:
    blob = f"{caption or ''} {' '.join(hashtags or [])}".lower()
    if not blob.strip():
        return "khong_ro", "Không có caption/hashtag để đánh giá tín hiệu sản phẩm."
    matched = [kw for kw in PRODUCT_KEYWORDS if kw in blob]
    if len(matched) >= 2:
        return "cao", f"Chứa nhiều tín hiệu thương mại/sản phẩm: {', '.join(matched[:4])}."
    if len(matched) == 1:
        return "trung_binh", f"Có tín hiệu liên quan sản phẩm/mua sắm ({matched[0]})."
    return "khong_lien_quan", "Nội dung giải trí/viral chung, chưa thấy tín hiệu sản phẩm Affiliate."


def looks_vietnam_content(raw_video: Dict[str, Any]) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    desc = str(raw_video.get("desc") or "")
    author = raw_video.get("author") if isinstance(raw_video.get("author"), dict) else {}
    poi = raw_video.get("poi") if isinstance(raw_video.get("poi"), dict) else {}
    if VIETNAMESE_DIACRITIC_RE.search(desc):
        reasons.append("caption_has_vi_diacritics")
    text_lang = str(raw_video.get("textLanguage") or "").lower()
    if text_lang == "vi":
        reasons.append("textLanguage=vi")
    location_created = str(raw_video.get("locationCreated") or poi.get("countryCode") or "").upper()
    if location_created == "VN":
        reasons.append("locationCreated=VN")
    sig = str(author.get("signature") or "")
    if VIETNAMESE_DIACRITIC_RE.search(sig):
        reasons.append("author_bio_has_vi_diacritics")
    return bool(reasons), reasons


def normalize_video_to_contract_v2(
    raw_video: Dict[str, Any],
    *,
    rank: int,
    source_endpoint: str,
    evidence_url: str,
    collected_at: str,
) -> Dict[str, Any]:
    vid = str(raw_video.get("id") or "").strip() or None
    author = raw_video.get("author") if isinstance(raw_video.get("author"), dict) else {}
    unique_id = str(author.get("uniqueId") or "").strip()
    author_handle = f"@{unique_id}" if unique_id else None

    video_url = f"https://www.tiktok.com/@{unique_id}/video/{vid}" if (vid and unique_id) else None
    url_status = "da_kiem_chung" if video_url else "khong_xac_dinh_duoc"

    caption_raw = raw_video.get("desc")
    caption = str(caption_raw).strip() if isinstance(caption_raw, str) and caption_raw.strip() else None

    challenges = raw_video.get("challenges")
    text_extra = raw_video.get("textExtra")
    tags: List[str] = []
    if isinstance(challenges, list):
        for c in challenges:
            if isinstance(c, dict) and c.get("title"):
                tags.append(f"#{str(c['title']).lstrip('#')}")
    if not tags and isinstance(text_extra, list):
        for t in text_extra:
            if isinstance(t, dict) and t.get("hashtagName"):
                tags.append(f"#{str(t['hashtagName']).lstrip('#')}")
    hashtags: Optional[List[str]] = list(dict.fromkeys(tags)) if tags else ([] if caption is not None else None)

    stats = raw_video.get("statsV2") if isinstance(raw_video.get("statsV2"), dict) else raw_video.get("stats")
    if not isinstance(stats, dict):
        stats = {}

    views = _safe_int(stats.get("playCount"))
    likes = _safe_int(stats.get("diggCount"))
    comment_count = _safe_int(stats.get("commentCount"))
    shares = _safe_int(stats.get("shareCount"))

    ctime = _safe_int(raw_video.get("createTime"))
    posted_at = (
        datetime.fromtimestamp(ctime, tz=timezone.utc).isoformat()
        if ctime and ctime > 0
        else None
    )

    quality_issues: List[str] = []
    if not vid:
        quality_issues.append("thieu_video_id")
    if not video_url:
        quality_issues.append("thieu_video_url")
    if caption is None:
        quality_issues.append("thieu_caption")
    if views is None:
        quality_issues.append("thieu_views")
    if likes is None:
        quality_issues.append("thieu_likes")
    if comment_count is None:
        quality_issues.append("thieu_comment_count")
    if shares is None:
        quality_issues.append("thieu_shares")
    if posted_at is None:
        quality_issues.append("thieu_posted_at")

    aff_rel, aff_reason = classify_affiliate_potential(caption, hashtags)
    is_vn, vn_signals = looks_vietnam_content(raw_video)

    usable = bool(vid and video_url and caption and views is not None and likes is not None)
    data_quality = "usable" if usable else "needs_verification"

    summary_vi = (
        f"Video TikTok của {author_handle or 'tác giả ẩn'} "
        f"({f'{views:,} lượt xem' if views is not None else 'chưa rõ lượt xem'}): "
        f"{caption[:140]}"
        if caption
        else f"Video TikTok của {author_handle or 'tác giả ẩn'} (thiếu caption)."
    )

    return {
        "rank": rank,
        "video_id": vid,
        "author_handle": author_handle,
        "video_url": video_url,
        "url_status": url_status,
        "source_type": "third_party",
        "source_name": "davidteather/TikTokApi@7.3.5",
        "source_endpoint": source_endpoint,
        "evidence_url": video_url or evidence_url,
        "collected_at": collected_at,
        "caption": caption,
        "hashtags": hashtags,
        "views": views,
        "likes": likes,
        "comment_count": comment_count,
        "shares": shares,
        "posted_at": posted_at,
        "text_language": raw_video.get("textLanguage"),
        "location_created": raw_video.get("locationCreated"),
        "is_vietnam_detected": is_vn,
        "vietnam_signals": vn_signals,
        "content_summary_vi": summary_vi,
        "affiliate_relevance": aff_rel,
        "affiliate_reason": aff_reason,
        "hook_analysis": None,
        "data_quality": data_quality,
        "quality_issues": quality_issues,
    }


def classify_error_status(exc: Exception) -> str:
    msg = str(exc).lower()
    if isinstance(exc, (CaptchaException, EmptyResponseException)) or any(
        tok in msg for tok in ("captcha", "empty response", "detecting you're a bot", "verify", "blocked", "403", "429")
    ):
        return "BLOCKED"
    return "FAIL"


def find_playwright_exe(browser_name: str) -> Optional[str]:
    ms_pw = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    if not ms_pw.exists():
        return None
    if browser_name == "chromium":
        hits = sorted(ms_pw.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
        return str(hits[0]) if hits else None
    if browser_name == "webkit":
        hits = sorted(ms_pw.glob("webkit-*/Playwright.exe"), reverse=True)
        return str(hits[0]) if hits else None
    if browser_name == "firefox":
        hits = sorted(ms_pw.glob("firefox-*/firefox/firefox.exe"), reverse=True)
        return str(hits[0]) if hits else None
    return None


class ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage()[:300])


async def run_engine_attempt(browser_name: str, override_vn: bool = True) -> Dict[str, Any]:
    t0 = time.monotonic()
    exe_path = find_playwright_exe(browser_name)
    capabilities: Dict[str, Dict[str, Any]] = {
        "session_headless": {"status": "NOT_TESTED", "mode": "live", "browser": browser_name},
        "trending_20": {"status": "NOT_TESTED", "mode": "live"},
        "vietnam_region_targeting": {"status": "NOT_TESTED", "mode": "live"},
        "hashtag_feed": {"status": "NOT_TESTED", "mode": "live"},
        "keyword_topic_search": {"status": "NOT_TESTED", "mode": "live"},
        "comments_fetch": {"status": "NOT_TESTED", "mode": "live"},
    }
    posts: List[Dict[str, Any]] = []
    seen_ids = set()
    rejected_low: List[Dict[str, Any]] = []
    comments_samples: List[Dict[str, Any]] = []
    raw_scanned = 0
    log_cap = ListLogHandler()

    try:
        async with TikTokApi(logging_level=logging.INFO, logger_name=f"tiktok_poc_{browser_name}_{override_vn}") as api:
            api.logger.addHandler(log_cap)
            ts_sess = time.monotonic()
            try:
                await api.create_sessions(
                    num_sessions=1,
                    headless=True,
                    sleep_after=3,
                    browser=browser_name,
                    executable_path=exe_path,
                    context_options={"locale": "vi-VN", "timezone_id": "Asia/Ho_Chi_Minh"},
                    timeout=30000,
                    enable_session_recovery=False,
                )
                sess = api.sessions[0]
                default_region = dict(sess.params or {}).get("region")
                if override_vn:
                    sess.params["region"] = "VN"
                    sess.params["priority_region"] = "VN"
                    sess.params["language"] = "vi"
                page_title = ""
                dom_captcha_marker = False
                try:
                    page_title = await sess.page.title()
                    html_snippet = (await sess.page.content())[:8000].lower()
                    dom_captcha_marker = "captcha" in html_snippet or "verify to continue" in html_snippet
                except Exception:
                    pass
                capabilities["session_headless"] = {
                    "status": "BLOCKED" if dom_captcha_marker else "PASS",
                    "mode": "live",
                    "browser": browser_name,
                    "executable_path": exe_path,
                    "headless": True,
                    "page_title": page_title,
                    "dom_captcha_marker": dom_captcha_marker,
                    "elapsed_sec": round(time.monotonic() - ts_sess, 2),
                    "library_default_region": default_region,
                    "effective_region_param": sess.params.get("region"),
                    "ms_token_obtained": bool((await api.get_session_cookies(sess)).get("msToken")),
                }
            except Exception as exc:
                capabilities["session_headless"] = {
                    "status": classify_error_status(exc),
                    "mode": "live",
                    "browser": browser_name,
                    "executable_path": exe_path,
                    "headless": True,
                    "elapsed_sec": round(time.monotonic() - ts_sess, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                }
                raise

            # 1. Trending up to 20
            ts_tr = time.monotonic()
            tr_count = 0
            try:
                async for video in api.trending.videos(count=20):
                    raw_dict = video.as_dict
                    raw_scanned += 1
                    tr_count += 1
                    norm = normalize_video_to_contract_v2(
                        raw_dict,
                        rank=tr_count,
                        source_endpoint=f"trending.videos({browser_name},region={sess.params.get('region')})",
                        evidence_url="https://www.tiktok.com/foryou",
                        collected_at=utc_now_iso(),
                    )
                    if (norm["views"] is not None and norm["views"] < 1000) and (
                        norm["likes"] is not None and norm["likes"] < 50
                    ):
                        rejected_low.append({"video_id": norm["video_id"], "reason": "low_engagement"})
                        continue
                    if norm["video_id"] and norm["video_id"] not in seen_ids:
                        seen_ids.add(norm["video_id"])
                        posts.append(norm)
                    if tr_count >= 20:
                        break
                capabilities["trending_20"] = {
                    "status": "PASS" if tr_count > 0 else "FAIL",
                    "mode": "live",
                    "requested": 20,
                    "received": tr_count,
                    "elapsed_sec": round(time.monotonic() - ts_tr, 2),
                    "log_notes": log_cap.messages[-3:] if tr_count == 0 else [],
                }
            except Exception as exc:
                capabilities["trending_20"] = {
                    "status": classify_error_status(exc),
                    "mode": "live",
                    "requested": 20,
                    "received": tr_count,
                    "elapsed_sec": round(time.monotonic() - ts_tr, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                }

            # Evaluate Vietnam targeting from collected trending sample
            vn_count = sum(1 for p in posts if p.get("is_vietnam_detected"))
            capabilities["vietnam_region_targeting"] = {
                "status": "PASS" if (posts and vn_count > 0) else ("FAIL" if posts else capabilities["trending_20"]["status"]),
                "mode": "live",
                "library_hardcoded_region": capabilities["session_headless"].get("library_default_region"),
                "tested_region_param": sess.params.get("region"),
                "vietnam_detected_count": vn_count,
                "total_sampled": len(posts),
                "locations_seen": list({p.get("location_created") for p in posts if p.get("location_created")}),
                "languages_seen": list({p.get("text_language") for p in posts if p.get("text_language")}),
            }

            # 2. Hashtag feed (only if session not dead; stop cleanly if BLOCKED)
            ts_ht = time.monotonic()
            tag_outcomes = {}
            for tag_name in ("shopeefinds", "reviewlamdep"):
                t_cnt = 0
                try:
                    async for video in api.hashtag(name=tag_name).videos(count=8):
                        raw_dict = video.as_dict
                        raw_scanned += 1
                        t_cnt += 1
                        norm = normalize_video_to_contract_v2(
                            raw_dict,
                            rank=len(posts) + 1,
                            source_endpoint=f"hashtag({tag_name}).videos({browser_name})",
                            evidence_url=f"https://www.tiktok.com/tag/{tag_name}",
                            collected_at=utc_now_iso(),
                        )
                        if (norm["views"] is not None and norm["views"] < 1000) and (
                            norm["likes"] is not None and norm["likes"] < 50
                        ):
                            rejected_low.append({"video_id": norm["video_id"], "reason": "low_engagement"})
                            continue
                        if norm["video_id"] and norm["video_id"] not in seen_ids:
                            seen_ids.add(norm["video_id"])
                            posts.append(norm)
                        if t_cnt >= 8:
                            break
                    tag_outcomes[tag_name] = {"status": "PASS" if t_cnt > 0 else "FAIL", "received": t_cnt}
                except Exception as exc:
                    st = classify_error_status(exc)
                    tag_outcomes[tag_name] = {"status": st, "received": t_cnt, "error": f"{type(exc).__name__}: {exc}"}
                    if st == "BLOCKED":
                        break
            ht_st = [v["status"] for v in tag_outcomes.values()]
            capabilities["hashtag_feed"] = {
                "status": "PASS" if "PASS" in ht_st else ("BLOCKED" if "BLOCKED" in ht_st else "FAIL"),
                "mode": "live",
                "elapsed_sec": round(time.monotonic() - ts_ht, 2),
                "tags": tag_outcomes,
            }

            # 3. Keyword / topic search
            ts_sr = time.monotonic()
            search_detail = {}
            try:
                user_hits = []
                async for usr in api.search.users("review my pham", count=5):
                    user_hits.append(getattr(usr, "username", None))
                    if len(user_hits) >= 5:
                        break
                search_detail["search_users"] = {"status": "PASS" if user_hits else "FAIL", "count": len(user_hits), "samples": user_hits}
            except Exception as exc:
                search_detail["search_users"] = {"status": classify_error_status(exc), "error": f"{type(exc).__name__}: {exc}"}

            if search_detail["search_users"].get("status") != "BLOCKED":
                try:
                    item_hits = 0
                    async for video in api.search.search_type("review son moi", "item", count=5):
                        raw_dict = video.as_dict
                        raw_scanned += 1
                        item_hits += 1
                        norm = normalize_video_to_contract_v2(
                            raw_dict,
                            rank=len(posts) + 1,
                            source_endpoint=f"search.search_type(item,{browser_name})",
                            evidence_url="https://www.tiktok.com/search",
                            collected_at=utc_now_iso(),
                        )
                        if norm["video_id"] and norm["video_id"] not in seen_ids:
                            seen_ids.add(norm["video_id"])
                            posts.append(norm)
                        if item_hits >= 5:
                            break
                    search_detail["search_videos_item"] = {"status": "PASS" if item_hits > 0 else "FAIL", "count": item_hits}
                except Exception as exc:
                    search_detail["search_videos_item"] = {
                        "status": classify_error_status(exc),
                        "error": f"{type(exc).__name__}: {exc}",
                        "repo_doc_note": "TikTokApi search.py notes only search.users is supported without auth.",
                    }
            else:
                search_detail["search_videos_item"] = {
                    "status": "NOT_TESTED",
                    "reason": "Skipped after search_users returned BLOCKED to avoid unnecessary retries.",
                }

            capabilities["keyword_topic_search"] = {
                "status": (
                    "PASS"
                    if search_detail.get("search_videos_item", {}).get("status") == "PASS"
                    else (
                        "PARTIAL_USERS_ONLY"
                        if search_detail.get("search_users", {}).get("status") == "PASS"
                        else (
                            "BLOCKED"
                            if any(d.get("status") == "BLOCKED" for d in search_detail.values())
                            else "FAIL"
                        )
                    )
                ),
                "mode": "live",
                "elapsed_sec": round(time.monotonic() - ts_sr, 2),
                "details": search_detail,
            }

            # 4. Comments on 3-5 product-related videos (if any collected)
            ts_cm = time.monotonic()
            candidates = [p for p in posts if p.get("affiliate_relevance") in ("cao", "trung_binh") and p.get("video_id")][:5]
            if len(candidates) < 3 and posts:
                seen_c = {c["video_id"] for c in candidates}
                extras = sorted(
                    [p for p in posts if p.get("video_id") and p["video_id"] not in seen_c],
                    key=lambda x: x.get("views") or 0,
                    reverse=True,
                )
                candidates.extend(extras[: 3 - len(candidates)])

            if not candidates:
                capabilities["comments_fetch"] = {
                    "status": "BLOCKED" if capabilities["trending_20"]["status"] == "BLOCKED" else "NOT_TESTED",
                    "mode": "live",
                    "reason": "No collected video IDs available.",
                }
            else:
                cm_errors = []
                for p in candidates:
                    vid_id = p["video_id"]
                    v_comments = []
                    try:
                        async for cm in api.video(id=vid_id).comments(count=5):
                            v_comments.append(
                                {
                                    "comment_id": getattr(cm, "id", None),
                                    "author": getattr(getattr(cm, "author", None), "username", None),
                                    "text": getattr(cm, "text", None),
                                    "likes_count": _safe_int(getattr(cm, "likes_count", None)),
                                }
                            )
                            if len(v_comments) >= 5:
                                break
                        comments_samples.append(
                            {
                                "video_id": vid_id,
                                "video_url": p.get("video_url"),
                                "affiliate_relevance": p.get("affiliate_relevance"),
                                "comments_count_fetched": len(v_comments),
                                "comments": v_comments,
                            }
                        )
                    except Exception as exc:
                        st = classify_error_status(exc)
                        cm_errors.append({"video_id": vid_id, "status": st, "error": f"{type(exc).__name__}: {exc}"})
                        if st == "BLOCKED":
                            break
                tot_cm = sum(x["comments_count_fetched"] for x in comments_samples)
                capabilities["comments_fetch"] = {
                    "status": "PASS" if tot_cm > 0 else ("BLOCKED" if any(e["status"] == "BLOCKED" for e in cm_errors) else "FAIL"),
                    "mode": "live",
                    "videos_attempted": len(candidates),
                    "total_comments_fetched": tot_cm,
                    "elapsed_sec": round(time.monotonic() - ts_cm, 2),
                    "errors": cm_errors,
                }
    except Exception as outer_exc:
        if capabilities["session_headless"]["status"] == "NOT_TESTED":
            capabilities["session_headless"] = {
                "status": classify_error_status(outer_exc),
                "mode": "live",
                "error": f"{type(outer_exc).__name__}: {outer_exc}",
            }

    return {
        "browser": browser_name,
        "override_vn": override_vn,
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "raw_scanned": raw_scanned,
        "capabilities": capabilities,
        "posts": posts,
        "comments_samples": comments_samples,
        "rejected_low": rejected_low,
        "logs_tail": log_cap.messages[-10:],
    }


async def run_poc() -> Dict[str, Any]:
    started_at = utc_now_iso()
    t0 = time.monotonic()

    engine_runs: List[Dict[str, Any]] = []
    async def _bounded_engine(b_name: str) -> Dict[str, Any]:
        print(f"[TikTok POC] Testing engine={b_name} (headless=True)...", flush=True)
        try:
            res = await asyncio.wait_for(run_engine_attempt(b_name, override_vn=True), timeout=45.0)
        except asyncio.TimeoutError:
            res = {
                "browser": b_name,
                "override_vn": True,
                "elapsed_sec": 45.0,
                "raw_scanned": 0,
                "capabilities": {
                    "session_headless": {"status": "BLOCKED_OR_TIMEOUT", "mode": "live", "browser": b_name, "error": "Engine timed out after 45s (likely waiting on TikTok acrawler/CAPTCHA script)"},
                    "trending_20": {"status": "NOT_TESTED", "mode": "live"},
                    "vietnam_region_targeting": {"status": "NOT_TESTED", "mode": "live"},
                    "hashtag_feed": {"status": "NOT_TESTED", "mode": "live"},
                    "keyword_topic_search": {"status": "NOT_TESTED", "mode": "live"},
                    "comments_fetch": {"status": "NOT_TESTED", "mode": "live"},
                },
                "posts": [],
                "comments_samples": [],
                "rejected_low": [],
                "logs_tail": ["Timeout 45s reached cleanly"],
            }
        print(f"[TikTok POC] Finished engine={b_name}: posts={len(res['posts'])}, caps={ {k: v.get('status') for k, v in res['capabilities'].items()} }", flush=True)
        return res

    # Test chromium (VN override), webkit (VN override - recommended by TikTokApi docs), and firefox
    for browser_name in ("chromium", "webkit", "firefox"):
        run_res = await _bounded_engine(browser_name)
        engine_runs.append(run_res)
        if len(run_res["posts"]) >= 5:
            break

    # Pick best engine run (most collected posts)
    best = max(engine_runs, key=lambda r: len(r["posts"]))
    collected_posts = best["posts"]
    rejected_low_engagement = best["rejected_low"]
    comments_samples = best["comments_samples"]
    capabilities = best["capabilities"]

    usable_count = sum(1 for p in collected_posts if p.get("data_quality") == "usable")
    needs_verif_count = sum(1 for p in collected_posts if p.get("data_quality") == "needs_verification")
    affiliate_potential_count = sum(
        1 for p in collected_posts if p.get("affiliate_relevance") in ("cao", "trung_binh")
    )
    general_viral_count = sum(
        1 for p in collected_posts if p.get("affiliate_relevance") in ("khong_lien_quan", "khong_ro")
    )

    fields_to_measure = ("video_id", "video_url", "caption", "hashtags", "posted_at", "views", "likes", "comment_count", "shares")
    completeness: Dict[str, Any] = {}
    denom = len(collected_posts)
    for f in fields_to_measure:
        present = sum(1 for p in collected_posts if p.get(f) is not None and p.get(f) != [])
        completeness[f] = {
            "present": present,
            "total": denom,
            "pct": round((present / denom) * 100.0, 1) if denom else None,
        }

    tech_status = "completed" if usable_count > 0 else ("partial" if collected_posts else "failed")
    dq_status = "dat" if (collected_posts and usable_count == len(collected_posts)) else ("dat mot phan" if usable_count > 0 else "khong dat")

    payload = {
        "poc": "TikTok Data Collection POC (davidteather/TikTokApi@7.3.5)",
        "run_id": f"poc-tiktok-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
        "platform": "tiktok",
        "source_type": "third_party",
        "source_repo": "https://github.com/davidteather/tiktok-api",
        "license": "MIT",
        "started_at": started_at,
        "ended_at": utc_now_iso(),
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "best_engine": best["browser"],
        "technical_status": tech_status,
        "data_quality_status": dq_status,
        "counts": {
            "raw_scanned": sum(r["raw_scanned"] for r in engine_runs),
            "stored_deduped": len(collected_posts),
            "usable": usable_count,
            "needs_verification": needs_verif_count,
            "rejected_low_engagement": len(rejected_low_engagement),
            "affiliate_potential": affiliate_potential_count,
            "general_viral": general_viral_count,
        },
        "field_completeness": completeness,
        "capabilities": capabilities,
        "engine_attempts_summary": [
            {
                "browser": r["browser"],
                "elapsed_sec": r["elapsed_sec"],
                "raw_scanned": r["raw_scanned"],
                "posts_kept": len(r["posts"]),
                "logs_tail": r["logs_tail"],
                "capabilities": {k: v.get("status") for k, v in r["capabilities"].items()},
                "details": r["capabilities"],
            }
            for r in engine_runs
        ],
        "posts": collected_posts,
        "comments_samples": comments_samples,
        "rejected_items": rejected_low_engagement,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = asyncio.run(run_poc())
    print("TIKTOK_POC_DONE:", json.dumps({
        "best_engine": res["best_engine"],
        "technical_status": res["technical_status"],
        "data_quality_status": res["data_quality_status"],
        "elapsed_sec": res["elapsed_sec"],
        "counts": res["counts"],
        "engines": [
            {"browser": e["browser"], "posts": e["posts_kept"], "caps": e["capabilities"]}
            for e in res["engine_attempts_summary"]
        ],
    }, ensure_ascii=False))
