"""Unified Google Drive Sync Orchestrator for App_Video.

Coordinates Drive folder configuration and incremental synchronization across:
1. Market Intelligence JSON (via Cloudflare Worker Gateway)
2. Creator Crawler JSON (via Cloudflare Worker Gateway)
3. Meme MP4 + Audio library (`assets/memes_video/` + `assets/memes_catalog.json`)
4. Background Satisfying Video manifest (`data/bg_drive_manifest.json` + `output/tmp_bg/`)
5. Threads Post real media cache (`data/market_media/`)

Also provides an OAuth Bearer fallback for Drive file downloads when a user is
signed into AutoPub Workspace and connected to Google Drive.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "drive_sync_config.json"
BG_MANIFEST_PATH = DATA_DIR / "bg_drive_manifest.json"

DEFAULT_MEME_FOLDER_ID = "1-IVf-pMDR2vUjNGDPGTZvi2qzg-GN4tC"
DEFAULT_BG_FOLDER_ID = "1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4"
DEFAULT_BGM_FOLDER_ID = "1Uuv6Mw_-7FvVzeS5pd1rpUALPHIHiddH"
BGM_MANIFEST_PATH = DATA_DIR / "bgm_drive_manifest.json"

_SYNC_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "trigger": "",
    "stage": "idle",
    "message": "Sẵn sàng đồng bộ toàn bộ Google Drive",
    "last_result": None,
    "error": "",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_DEFAULT_CONFIG_PATH = CONFIG_PATH


def _use_supabase_vault() -> bool:
    if CONFIG_PATH != _DEFAULT_CONFIG_PATH:
        return False
    try:
        import supabase_store
        return supabase_store.is_configured()
    except Exception:
        return False


def load_drive_sync_config() -> Dict[str, Any]:
    """Load Drive sync folder configuration, preferring Supabase account vault when configured."""
    cfg: Dict[str, Any] = {
        "meme_folder_id": DEFAULT_MEME_FOLDER_ID,
        "bg_folder_id": DEFAULT_BG_FOLDER_ID,
        "bgm_folder_id": DEFAULT_BGM_FOLDER_ID,
        "auto_sync_on_auth": True,
        "prewarm_media_count": 12,
        "last_sync_at": None,
        "last_sync_summary": None,
    }
    raw = None
    if _use_supabase_vault():
        try:
            import supabase_store
            raw_text = supabase_store.get_vault_item("drive_sync_config", "")
            if raw_text:
                raw = json.loads(raw_text)
        except Exception:
            raw = None
    if raw is None and CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            raw = None
    if isinstance(raw, dict):
        if str(raw.get("meme_folder_id") or "").strip():
            cfg["meme_folder_id"] = str(raw["meme_folder_id"]).strip()
        if str(raw.get("bg_folder_id") or "").strip():
            cfg["bg_folder_id"] = str(raw["bg_folder_id"]).strip()
        if str(raw.get("bgm_folder_id") or "").strip():
            cfg["bgm_folder_id"] = str(raw["bgm_folder_id"]).strip()
        if "auto_sync_on_auth" in raw:
            cfg["auto_sync_on_auth"] = bool(raw["auto_sync_on_auth"])
        if raw.get("prewarm_media_count") is not None:
            cfg["prewarm_media_count"] = max(0, int(raw["prewarm_media_count"]))
        cfg["last_sync_at"] = raw.get("last_sync_at")
        cfg["last_sync_summary"] = raw.get("last_sync_summary")
    return cfg


def save_drive_sync_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Persist Drive sync configuration updates to Supabase vault (or local JSON fallback)."""
    cfg = load_drive_sync_config()
    if "meme_folder_id" in updates:
        val = str(updates.get("meme_folder_id") or "").strip()
        cfg["meme_folder_id"] = val or DEFAULT_MEME_FOLDER_ID
    if "bg_folder_id" in updates:
        val = str(updates.get("bg_folder_id") or "").strip()
        cfg["bg_folder_id"] = val or DEFAULT_BG_FOLDER_ID
    if "bgm_folder_id" in updates:
        val = str(updates.get("bgm_folder_id") or "").strip()
        cfg["bgm_folder_id"] = val or DEFAULT_BGM_FOLDER_ID
    if "auto_sync_on_auth" in updates:
        cfg["auto_sync_on_auth"] = bool(updates["auto_sync_on_auth"])
    if "prewarm_media_count" in updates and updates["prewarm_media_count"] is not None:
        cfg["prewarm_media_count"] = max(0, int(updates["prewarm_media_count"]))
    if "last_sync_at" in updates:
        cfg["last_sync_at"] = updates["last_sync_at"]
    if "last_sync_summary" in updates:
        cfg["last_sync_summary"] = updates["last_sync_summary"]

    if _use_supabase_vault():
        try:
            import supabase_store
            supabase_store.set_vault_item("drive_sync_config", json.dumps(cfg, ensure_ascii=False))
            return cfg
        except Exception:
            pass

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)
    return cfg


def download_drive_file_with_oauth(
    file_id: str,
    dest_path: Path,
    oauth_token: str = "",
    timeout: int = 60,
) -> bool:
    """Download a Drive file via public endpoints first, then OAuth Bearer token if provided."""
    import meme_drive_sync

    if meme_drive_sync.download_drive_file(file_id, dest_path, timeout=timeout):
        return True
    tok = str(oauth_token or "").strip()
    if not tok or not file_id:
        return False
    try:
        import requests

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(".oauth.part")
        url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true"
        with requests.get(
            url,
            headers={"Authorization": f"Bearer {tok}"},
            stream=True,
            timeout=timeout,
        ) as resp:
            if resp.status_code != 200:
                return False
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ct:
                return False
            with open(tmp_path, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
        if tmp_path.exists() and tmp_path.stat().st_size > 1024:
            tmp_path.replace(dest_path)
            return True
        tmp_path.unlink(missing_ok=True)
    except Exception:
        pass
    return False


def _load_bg_manifest() -> Dict[str, Any]:
    if BG_MANIFEST_PATH.is_file():
        try:
            data = json.loads(BG_MANIFEST_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"folder_id": DEFAULT_BG_FOLDER_ID, "updated_at": None, "files": []}


def _sync_bg_manifest(folder_id: str) -> Dict[str, Any]:
    import bg_drive_sync

    return bg_drive_sync.sync_bg_manifest(folder_id, manifest_path=BG_MANIFEST_PATH)


def _sync_bgm_manifest(folder_id: str, oauth_token: str = "") -> Dict[str, Any]:
    import bgm_drive_sync

    return bgm_drive_sync.sync_bgm_manifest(folder_id, oauth_token=oauth_token, manifest_path=BGM_MANIFEST_PATH)


def _prewarm_recent_market_media(market_rt: Any, limit: int = 12, oauth_token: str = "") -> Dict[str, Any]:
    """Cache recent Threads photo media[] locally so preview/render is instant on both PCs."""
    if not market_rt or limit <= 0:
        return {"checked_posts": 0, "cached_images": 0}
    try:
        from market_intelligence import market_media_cache

        store = market_rt.get("store") if isinstance(market_rt, dict) else None
        if store is None:
            return {"checked_posts": 0, "cached_images": 0}
        items = store.list_market_items(platform="threads", limit=limit)
        cached_count = 0
        for it in items:
            meta = it.get("extra_meta") if isinstance(it, dict) else {}
            if not isinstance(meta, dict):
                continue
            for m in meta.get("media") or []:
                if not isinstance(m, dict) or str(m.get("type") or "photo").lower() == "video":
                    continue
                if market_media_cache.ensure_media_image_local(m, oauth_token=oauth_token):
                    cached_count += 1
            for cmt in meta.get("comments_top") or []:
                if not isinstance(cmt, dict):
                    continue
                for cm in cmt.get("media") or []:
                    if not isinstance(cm, dict) or str(cm.get("type") or "photo").lower() == "video":
                        continue
                    if market_media_cache.ensure_media_image_local(cm, oauth_token=oauth_token):
                        cached_count += 1
        return {"checked_posts": len(items), "cached_images": cached_count}
    except Exception as exc:
        return {"checked_posts": 0, "cached_images": 0, "error": str(exc)}


def get_sync_overview(
    market_rt: Any = None,
    creator_rt: Any = None,
    autopub_drive_status: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return unified status across all Google Drive data sources."""
    cfg = load_drive_sync_config()

    # 1. Market Intelligence
    market_info: Dict[str, Any] = {
        "id": "market_intelligence",
        "label": "Market Intelligence JSON",
        "configured": False,
        "synced_items": 0,
        "is_syncing": False,
        "last_sync_at": None,
    }
    if isinstance(market_rt, dict):
        client = market_rt.get("client")
        sync_svc = market_rt.get("sync_service")
        store = market_rt.get("store")
        if client is not None:
            pub = client.get_public_config_summary()
            market_info["configured"] = bool(pub.get("token_configured"))
            market_info["token_source"] = pub.get("token_source")
        if sync_svc is not None:
            market_info["is_syncing"] = bool(getattr(sync_svc, "is_syncing", False))
        if store is not None:
            try:
                counts = store.get_counts()
                market_info["synced_items"] = int(counts.get("market_items", 0))
                market_info["last_sync_at"] = store.get_state("last_sync_at")
            except Exception:
                pass

    # 2. Creator Crawler
    creator_info: Dict[str, Any] = {
        "id": "creator_crawler",
        "label": "Creator Crawler JSON",
        "configured": market_info["configured"],
        "is_syncing": False,
        "blocker": None,
    }
    if isinstance(creator_rt, dict):
        c_sync = creator_rt.get("sync_service")
        if c_sync is not None:
            creator_info["is_syncing"] = bool(getattr(c_sync, "is_syncing", False))

    # 3. Meme MP4 Library
    catalog_path = BASE_DIR / "assets" / "memes_catalog.json"
    memes_dir = BASE_DIR / "assets" / "memes_video"
    catalog_count = 0
    if catalog_path.is_file():
        try:
            cat = json.loads(catalog_path.read_text(encoding="utf-8"))
            if isinstance(cat, list):
                catalog_count = len(cat)
        except Exception:
            pass
    local_meme_files = len([p for p in memes_dir.glob("*") if p.is_file()]) if memes_dir.is_dir() else 0
    meme_info = {
        "id": "meme_library",
        "label": "Kho Video Meme MP4 + Audio",
        "folder_id": cfg["meme_folder_id"],
        "catalog_count": catalog_count,
        "local_files": local_meme_files,
        "ready": local_meme_files > 0,
    }

    # 4. Background Satisfying Library
    bg_manifest = _load_bg_manifest()
    tmp_bg_dir = BASE_DIR / "output" / "tmp_bg"
    local_bg_files = len([p for p in tmp_bg_dir.glob("*") if p.is_file()]) if tmp_bg_dir.is_dir() else 0
    bg_info = {
        "id": "bg_library",
        "label": "Kho Video Nền (Background)",
        "folder_id": cfg["bg_folder_id"],
        "manifest_count": len(bg_manifest.get("items") or bg_manifest.get("files") or []),
        "local_cached_files": local_bg_files,
        "updated_at": bg_manifest.get("updated_at"),
        "ready": len(bg_manifest.get("items") or bg_manifest.get("files") or []) > 0 or local_bg_files > 0,
    }

    # 5. BGM Music Library
    bgm_manifest = {}
    try:
        import bgm_drive_sync
        bgm_manifest = bgm_drive_sync.load_bgm_manifest(auto_sync=False, manifest_path=BGM_MANIFEST_PATH)
    except Exception:
        bgm_manifest = {"items": []}
    bgm_dir = BASE_DIR / "assets" / "bgm"
    local_bgm_files = len([p for p in bgm_dir.glob("*.mp3") if p.is_file()]) if bgm_dir.is_dir() else 0
    bgm_info = {
        "id": "bgm_library",
        "label": "Kho Nhạc Nền (BGM)",
        "folder_id": cfg.get("bgm_folder_id", DEFAULT_BGM_FOLDER_ID),
        "manifest_count": len(bgm_manifest.get("items") or []),
        "local_cached_files": local_bgm_files,
        "updated_at": bgm_manifest.get("updated_at"),
        "ready": len(bgm_manifest.get("items") or []) > 0 or local_bgm_files > 0,
    }

    # 5. Threads Media Cache
    media_dir = DATA_DIR / "market_media"
    local_media_files = len([p for p in media_dir.glob("*.jpg") if p.is_file()]) if media_dir.is_dir() else 0
    media_info = {
        "id": "threads_media",
        "label": "Ảnh Thật Bài Threads (media[])",
        "local_cached_images": local_media_files,
    }

    with _STATE_LOCK:
        state_copy = dict(_SYNC_STATE)

    return {
        "config": cfg,
        "sync_state": state_copy,
        "sources": {
            "market_intelligence": market_info,
            "creator_crawler": creator_info,
            "meme_library": meme_info,
            "bg_library": bg_info,
            "bgm_library": bgm_info,
            "threads_media": media_info,
            "autopub_drive": autopub_drive_status or {"connected": False},
        },
    }


def sync_all(
    market_rt: Any = None,
    creator_rt: Any = None,
    trigger_source: str = "manual",
    oauth_token: str = "",
    meme_folder_id: str = "",
    bg_folder_id: str = "",
    prewarm_media: bool = True,
) -> Dict[str, Any]:
    """Synchronize all configured Google Drive sources under a single-flight lock."""
    if not _SYNC_LOCK.acquire(blocking=False):
        return {"started": False, "already_running": True, "message": "Đang đồng bộ Google Drive..."}

    try:
        cfg_updates: Dict[str, Any] = {}
        if meme_folder_id:
            cfg_updates["meme_folder_id"] = meme_folder_id
        if bg_folder_id:
            cfg_updates["bg_folder_id"] = bg_folder_id
        cfg = save_drive_sync_config(cfg_updates) if cfg_updates else load_drive_sync_config()

        with _STATE_LOCK:
            _SYNC_STATE.update({
                "running": True,
                "started_at": _utc_now_iso(),
                "finished_at": None,
                "trigger": trigger_source,
                "stage": "market",
                "message": "1/4 Đang đồng bộ Market Intelligence & Creator JSON...",
                "error": "",
            })

        summary: Dict[str, Any] = {"trigger": trigger_source, "steps": {}}

        # 1. Market Intelligence JSON
        if isinstance(market_rt, dict) and market_rt.get("sync_service") is not None:
            try:
                client = market_rt.get("client")
                if client is not None and client.get_public_config_summary().get("token_configured"):
                    res = market_rt["sync_service"].sync_now(trigger_source=f"unified:{trigger_source}")
                    summary["steps"]["market_intelligence"] = {"ok": bool(res.get("ok", True)), "result": res}
                else:
                    summary["steps"]["market_intelligence"] = {"ok": False, "skipped": "missing_member_key"}
            except Exception as exc:
                summary["steps"]["market_intelligence"] = {"ok": False, "error": str(exc)}

        # 2. Creator Crawler JSON
        if isinstance(creator_rt, dict) and creator_rt.get("sync_service") is not None:
            try:
                c_res = creator_rt["sync_service"].sync_now(trigger_source=f"unified:{trigger_source}")
                summary["steps"]["creator_crawler"] = {"ok": True, "result": c_res}
            except Exception as exc:
                summary["steps"]["creator_crawler"] = {"ok": False, "error": str(exc)}

        # 3. Meme MP4 Library
        with _STATE_LOCK:
            _SYNC_STATE.update({
                "stage": "memes",
                "message": "2/4 Đang đồng bộ Kho Meme MP4 từ Google Drive...",
            })
        try:
            import meme_drive_sync

            m_res = meme_drive_sync.sync_drive_memes(
                folder_id=cfg["meme_folder_id"],
                reclassify_existing=False,
            )
            summary["steps"]["meme_library"] = {"ok": True, "result": m_res}
        except Exception as exc:
            summary["steps"]["meme_library"] = {"ok": False, "error": str(exc)}

        # 4. Background & BGM Manifests
        with _STATE_LOCK:
            _SYNC_STATE.update({
                "stage": "backgrounds",
                "message": "3/4 Đang cập nhật danh sách Video Nền & Nhạc Nền từ Google Drive...",
            })
        try:
            bg_res = _sync_bg_manifest(cfg["bg_folder_id"])
            summary["steps"]["bg_library"] = {"ok": True, "count": bg_res.get("count", 0)}
        except Exception as exc:
            summary["steps"]["bg_library"] = {"ok": False, "error": str(exc)}
        try:
            bgm_res = _sync_bgm_manifest(cfg.get("bgm_folder_id", DEFAULT_BGM_FOLDER_ID), oauth_token=oauth_token)
            summary["steps"]["bgm_library"] = {"ok": True, "count": bgm_res.get("count", 0)}
        except Exception as exc:
            summary["steps"]["bgm_library"] = {"ok": False, "error": str(exc)}

        # 5. Pre-warm Threads real media images
        if prewarm_media and cfg.get("prewarm_media_count", 0) > 0:
            with _STATE_LOCK:
                _SYNC_STATE.update({
                    "stage": "threads_media",
                    "message": "4/4 Đang tải cache ảnh thật bài Threads...",
                })
            summary["steps"]["threads_media"] = _prewarm_recent_market_media(
                market_rt,
                limit=int(cfg.get("prewarm_media_count", 12)),
                oauth_token=oauth_token,
            )

        now_iso = _utc_now_iso()
        save_drive_sync_config({"last_sync_at": now_iso, "last_sync_summary": summary})
        with _STATE_LOCK:
            _SYNC_STATE.update({
                "running": False,
                "finished_at": now_iso,
                "stage": "done",
                "message": "Đã đồng bộ xong toàn bộ Google Drive!",
                "last_result": summary,
                "error": "",
            })
        return {"started": True, "ok": True, "summary": summary}
    except Exception as exc:
        with _STATE_LOCK:
            _SYNC_STATE.update({
                "running": False,
                "finished_at": _utc_now_iso(),
                "stage": "error",
                "message": f"Lỗi đồng bộ Drive: {exc}",
                "error": str(exc),
            })
        return {"started": True, "ok": False, "error": str(exc)}
    finally:
        _SYNC_LOCK.release()


def start_sync_all_async(
    market_rt: Any = None,
    creator_rt: Any = None,
    trigger_source: str = "manual",
    oauth_token: str = "",
    meme_folder_id: str = "",
    bg_folder_id: str = "",
    prewarm_media: bool = True,
) -> Dict[str, Any]:
    """Start `sync_all` in a background daemon thread if not already running."""
    with _STATE_LOCK:
        if _SYNC_STATE.get("running"):
            return {"started": False, "already_running": True, "message": _SYNC_STATE.get("message", "")}

    t = threading.Thread(
        target=sync_all,
        kwargs={
            "market_rt": market_rt,
            "creator_rt": creator_rt,
            "trigger_source": trigger_source,
            "oauth_token": oauth_token,
            "meme_folder_id": meme_folder_id,
            "bg_folder_id": bg_folder_id,
            "prewarm_media": prewarm_media,
        },
        name="UnifiedDriveSync",
        daemon=True,
    )
    t.start()
    return {"started": True, "already_running": False, "message": "Đang đồng bộ toàn bộ Google Drive..."}
