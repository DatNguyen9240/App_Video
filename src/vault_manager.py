"""Dual-Vault & Profile Storage Manager (Threads Vault vs Reup Vault).

Strictly separates rendered outputs into two independent vaults partitioned by Profile:
  - Threads Vault: `output/final/threads/<profile_slug>/<video_folder>/video.mp4`
                   Google Drive: `AutoPub_Videos/Threads/<profile_name>/`
  - Reup Vault:    `output/final/reup/<profile_slug>/<video_folder>/video.mp4`
                   Google Drive: `AutoPub_Videos/Reup/<profile_name>/`

Also keeps backward compatibility for legacy videos living directly in `output/final/`
and syncs Profile configs + AutoPub account bindings via `db_store` (`studio_settings`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SRC_DIR = Path(__file__).resolve().parent
BASE_DIR = SRC_DIR.parent
DEFAULT_PROFILES_PATH = BASE_DIR / "data" / "vault_profiles.json"

VALID_VAULTS = ("threads", "reup")
_LOCK = threading.RLock()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def slugify_profile(text: str, *, fallback: str = "default") -> str:
    raw = str(text or "").strip()
    if not raw:
        return fallback
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", norm).strip("_").lower()
    if not slug:
        # Preserve non-Latin creators deterministically
        import hashlib
        h = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        return f"ch_{h}"
    if slug in VALID_VAULTS:
        slug = f"{slug}_ch"
    return slug[:48]


def _default_profiles_data() -> Dict[str, List[Dict[str, Any]]]:
    now = _now_iso()
    return {
        "threads": [
            {
                "id": "threads:default",
                "vault": "threads",
                "name": "Threads Chung",
                "slug": "default",
                "account_ids": [],
                "target_platforms": [],
                "default_hashtags": "#threads #story #xuhuong",
                "posts_per_day": 2,
                "post_times": ["11:30", "19:30"],
                "auto_cleanup_after_publish": True,
                "created_at": now,
                "updated_at": now,
            }
        ],
        "reup": [
            {
                "id": "reup:default",
                "vault": "reup",
                "name": "Reup Chung",
                "slug": "default",
                "account_ids": [],
                "target_platforms": [],
                "default_hashtags": "#review #shorts #viral",
                "posts_per_day": 2,
                "post_times": ["12:00", "20:00"],
                "auto_cleanup_after_publish": True,
                "created_at": now,
                "updated_at": now,
            }
        ],
    }


def _normalize_profile_item(vault: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    name = str(raw.get("name") or raw.get("slug") or "Profile").strip()[:80]
    slug = slugify_profile(raw.get("slug") or name, fallback="default")
    if slug == "default" and vault == "threads" and not raw.get("name"):
        name = "Threads Chung"
    elif slug == "default" and vault == "reup" and not raw.get("name"):
        name = "Reup Chung"
    times_raw = raw.get("post_times")
    if isinstance(times_raw, str):
        times = [t.strip() for t in times_raw.split(",") if re.match(r"^\d{1,2}:\d{2}$", t.strip())]
    elif isinstance(times_raw, list):
        times = [str(t).strip() for t in times_raw if re.match(r"^\d{1,2}:\d{2}$", str(t).strip())]
    else:
        times = ["11:30", "19:30"] if vault == "threads" else ["12:00", "20:00"]
    if not times:
        times = ["11:30", "19:30"] if vault == "threads" else ["12:00", "20:00"]

    try:
        ppd = max(1, min(10, int(raw.get("posts_per_day") or len(times) or 2)))
    except (TypeError, ValueError):
        ppd = 2

    return {
        "id": f"{vault}:{slug}",
        "vault": vault,
        "name": name,
        "slug": slug,
        "creator_id": str(raw.get("creator_id") or "").strip(),
        "account_ids": [str(a).strip() for a in (raw.get("account_ids") or []) if str(a).strip()],
        "target_platforms": [str(p).strip().upper() for p in (raw.get("target_platforms") or []) if str(p).strip()],
        "default_hashtags": str(raw.get("default_hashtags") or "").strip(),
        "posts_per_day": ppd,
        "post_times": times,
        "auto_cleanup_after_publish": bool(raw.get("auto_cleanup_after_publish", True)),
        "created_at": str(raw.get("created_at") or _now_iso()),
        "updated_at": str(raw.get("updated_at") or _now_iso()),
    }


def _normalize_profiles_payload(raw: Any) -> Dict[str, List[Dict[str, Any]]]:
    base = _default_profiles_data()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        return base

    out: Dict[str, List[Dict[str, Any]]] = {"threads": [], "reup": []}
    for vault in VALID_VAULTS:
        seen_slugs = set()
        for item in raw.get(vault) or []:
            if not isinstance(item, dict):
                continue
            norm = _normalize_profile_item(vault, item)
            if norm["slug"] not in seen_slugs:
                seen_slugs.add(norm["slug"])
                out[vault].append(norm)
        if "default" not in seen_slugs:
            out[vault].insert(0, base[vault][0])
    return out


def _load_db_profiles() -> Optional[Dict[str, Any]]:
    try:
        import db_store

        raw = db_store.get_studio_settings().get("vault_profiles")
        if raw and raw != "{}":
            return _normalize_profiles_payload(raw)
    except Exception:
        pass
    return None


def _save_db_profiles(payload: Dict[str, List[Dict[str, Any]]]) -> None:
    try:
        import db_store

        db_store.save_studio_settings({
            "vault_profiles": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        })
    except Exception:
        pass


def load_profiles(
    profiles_path: Optional[Path | str] = None,
    *,
    sync_db: bool = True,
) -> Dict[str, List[Dict[str, Any]]]:
    path = Path(profiles_path) if profiles_path else DEFAULT_PROFILES_PATH
    with _LOCK:
        local_data = _default_profiles_data()
        if path.is_file():
            try:
                local_data = _normalize_profiles_payload(json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                pass
        if sync_db:
            remote_data = _load_db_profiles()
            if remote_data:
                merged: Dict[str, List[Dict[str, Any]]] = {"threads": [], "reup": []}
                for vault in VALID_VAULTS:
                    by_slug = {p["slug"]: p for p in local_data[vault]}
                    for rp in remote_data[vault]:
                        if rp["slug"] not in by_slug or str(rp.get("updated_at") or "") >= str(by_slug[rp["slug"]].get("updated_at") or ""):
                            by_slug[rp["slug"]] = rp
                    merged[vault] = list(by_slug.values())
                return merged
        return local_data


def save_profiles(
    data: Dict[str, List[Dict[str, Any]]],
    profiles_path: Optional[Path | str] = None,
    *,
    sync_db: bool = True,
) -> Dict[str, List[Dict[str, Any]]]:
    path = Path(profiles_path) if profiles_path else DEFAULT_PROFILES_PATH
    norm = _normalize_profiles_payload(data)
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(norm, ensure_ascii=False, indent=2), encoding="utf-8")
        if sync_db:
            _save_db_profiles(norm)
    return norm


def get_profile(
    vault: str,
    profile_slug: str,
    *,
    profiles_path: Optional[Path | str] = None,
    sync_db: bool = True,
) -> Dict[str, Any]:
    v = vault if vault in VALID_VAULTS else "threads"
    slug = slugify_profile(profile_slug, fallback="default")
    data = load_profiles(profiles_path, sync_db=sync_db)
    for item in data[v]:
        if item["slug"] == slug:
            return item
    return data[v][0]


def upsert_profile(
    vault: str,
    profile_data: Dict[str, Any],
    *,
    profiles_path: Optional[Path | str] = None,
    sync_db: bool = True,
) -> Dict[str, Any]:
    if vault not in VALID_VAULTS:
        raise ValueError(f"Kho không hợp lệ: {vault}")
    with _LOCK:
        data = load_profiles(profiles_path, sync_db=sync_db)
        norm = _normalize_profile_item(vault, {**profile_data, "updated_at": _now_iso()})
        lst = data[vault]
        replaced = False
        for idx, cur in enumerate(lst):
            if cur["slug"] == norm["slug"]:
                norm["created_at"] = cur.get("created_at") or norm["created_at"]
                lst[idx] = norm
                replaced = True
                break
        if not replaced:
            lst.append(norm)
        save_profiles(data, profiles_path, sync_db=sync_db)
        return norm


def delete_profile(
    vault: str,
    profile_slug: str,
    *,
    profiles_path: Optional[Path | str] = None,
    sync_db: bool = True,
) -> bool:
    if vault not in VALID_VAULTS:
        return False
    slug = slugify_profile(profile_slug, fallback="default")
    if slug == "default":
        raise ValueError("Không thể xóa Profile mặc định.")
    with _LOCK:
        data = load_profiles(profiles_path, sync_db=sync_db)
        before = len(data[vault])
        data[vault] = [p for p in data[vault] if p["slug"] != slug]
        if len(data[vault]) != before:
            save_profiles(data, profiles_path, sync_db=sync_db)
            return True
    return False


def ensure_creator_profile(
    creator_name: str = "",
    creator_id: str = "",
    *,
    profiles_path: Optional[Path | str] = None,
    sync_db: bool = True,
) -> Dict[str, Any]:
    """Ensure a dedicated Reup Profile exists for a specific Creator when auto-grouping."""
    label = str(creator_name or creator_id or "").strip()
    if not label:
        return get_profile("reup", "default", profiles_path=profiles_path, sync_db=sync_db)
    slug = slugify_profile(label, fallback="default")
    with _LOCK:
        data = load_profiles(profiles_path, sync_db=sync_db)
        for p in data["reup"]:
            if p["slug"] == slug or (creator_id and p.get("creator_id") == str(creator_id)):
                return p
        return upsert_profile(
            "reup",
            {
                "name": label[:60],
                "slug": slug,
                "creator_id": str(creator_id or ""),
                "default_hashtags": "#review #xuhuong #viral",
            },
            profiles_path=profiles_path,
            sync_db=sync_db,
        )


def resolve_vault_output_dir(
    final_dir: Path | str,
    vault: str,
    profile_slug: str,
    folder_name: str,
) -> Tuple[str, Path]:
    """Return `(rel_folder_from_final_dir, absolute_dir_path)` inside `<final_dir>/<vault>/<profile>/<folder>`."""
    v = vault if vault in VALID_VAULTS else "threads"
    slug = slugify_profile(profile_slug, fallback="default")
    safe_folder = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(folder_name or "").strip()).strip("_.") or f"vid_{int(time.time())}"
    rel_folder = f"{v}/{slug}/{safe_folder}"
    abs_dir = Path(final_dir).resolve() / v / slug / safe_folder
    abs_dir.mkdir(parents=True, exist_ok=True)
    return rel_folder, abs_dir


def infer_vault_and_profile(rel_video: str, meta: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    parts = [p for p in str(rel_video or "").replace("\\", "/").split("/") if p]
    if len(parts) >= 3 and parts[0] in VALID_VAULTS:
        return parts[0], slugify_profile(parts[1], fallback="default")
    m = meta if isinstance(meta, dict) else {}
    mv = str(m.get("vault") or "").strip().lower()
    if mv not in VALID_VAULTS:
        src = str(m.get("source") or "").strip().lower()
        mv = "reup" if (src.startswith("reup") or parts[0].startswith("reup_") or str(m.get("folder") or "").startswith("reup_")) else "threads"
    mslug = slugify_profile(str(m.get("profile_slug") or m.get("creator_name") or "default"), fallback="default")
    return mv, mslug


def _read_video_dir_record(
    entry_dir: Path,
    final_root: Path,
    *,
    vault_hint: Optional[str] = None,
    profile_slug_hint: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    vid_p = entry_dir / "video.mp4"
    if not vid_p.is_file():
        return None
    meta: Dict[str, Any] = {}
    meta_p = entry_dir / "meta.json"
    if meta_p.is_file():
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    cap_txt = ""
    cap_p = entry_dir / "caption.txt"
    if cap_p.is_file():
        try:
            cap_txt = cap_p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            pass
    rel_dir = entry_dir.resolve().relative_to(final_root).as_posix()
    rel_video = f"{rel_dir}/video.mp4"
    thumb_p = entry_dir / "thumbnail.jpg"
    rel_thumb = f"{rel_dir}/thumbnail.jpg" if thumb_p.is_file() else ""

    drive_meta: Dict[str, Any] = {}
    dm_p = entry_dir / "drive_meta.json"
    if dm_p.is_file():
        try:
            drive_meta = json.loads(dm_p.read_text(encoding="utf-8"))
        except Exception:
            pass

    vault, pslug = infer_vault_and_profile(rel_video, meta)
    if vault_hint in VALID_VAULTS:
        vault = vault_hint
    if profile_slug_hint:
        pslug = slugify_profile(profile_slug_hint, fallback="default")

    return {
        "folder": rel_dir,
        "folder_name": entry_dir.name,
        "rel_video": rel_video,
        "rel_thumbnail": rel_thumb,
        "title": meta.get("title") or entry_dir.name,
        "source": "reup" if vault == "reup" else (meta.get("source") or "threads"),
        "vault": vault,
        "profile_slug": pslug,
        "profile_name": str(meta.get("profile_name") or meta.get("creator_name") or ("Threads Chung" if pslug == "default" and vault == "threads" else ("Reup Chung" if pslug == "default" else pslug))),
        "creator_name": str(meta.get("creator_name") or ""),
        "duration_sec": meta.get("duration_sec") or 0,
        "thumbnail_source": meta.get("thumbnail_source") or "",
        "caption": cap_txt,
        "drive_url": drive_meta.get("driveUrl") or "",
        "drive_file_id": drive_meta.get("driveFileId") or "",
        "mtime": vid_p.stat().st_mtime,
        "file_size": vid_p.stat().st_size,
    }


def scan_vault_videos(
    final_dir: Path | str,
    *,
    vault: str = "all",
    profile_slug: str = "all",
    limit: int = 120,
    include_lifecycle: bool = True,
) -> List[Dict[str, Any]]:
    final_root = Path(final_dir)
    if not final_root.is_dir():
        return []
    final_resolved = final_root.resolve()
    items: List[Dict[str, Any]] = []

    # 1. Structured Dual Vault layout: output/final/{threads,reup}/<profile>/<video_folder>/video.mp4
    for v_name in VALID_VAULTS:
        v_dir = final_resolved / v_name
        if not v_dir.is_dir():
            continue
        for p_dir in v_dir.iterdir():
            if not p_dir.is_dir():
                continue
            pslug = p_dir.name
            for entry in p_dir.iterdir():
                if entry.is_dir():
                    rec = _read_video_dir_record(entry, final_resolved, vault_hint=v_name, profile_slug_hint=pslug)
                    if rec:
                        items.append(rec)
                elif entry.is_file() and entry.name.lower().endswith(".mp4") and not entry.name.startswith("_"):
                    rel_v = entry.resolve().relative_to(final_resolved).as_posix()
                    cap_p = entry.with_name(f"{entry.stem}_caption.txt")
                    thumb_p = entry.with_name(f"{entry.stem}_thumbnail.jpg")
                    cap_txt = cap_p.read_text(encoding="utf-8", errors="ignore") if cap_p.is_file() else ""
                    items.append({
                        "folder": f"{v_name}/{pslug}",
                        "folder_name": entry.stem,
                        "rel_video": rel_v,
                        "rel_thumbnail": thumb_p.resolve().relative_to(final_resolved).as_posix() if thumb_p.is_file() else "",
                        "title": entry.stem,
                        "source": v_name,
                        "vault": v_name,
                        "profile_slug": pslug,
                        "profile_name": pslug,
                        "creator_name": "",
                        "duration_sec": 0,
                        "thumbnail_source": "",
                        "caption": cap_txt,
                        "drive_url": "",
                        "drive_file_id": "",
                        "mtime": entry.stat().st_mtime,
                        "file_size": entry.stat().st_size,
                    })

    # 2. Backward-compatible legacy outputs directly under output/final/
    for entry in final_resolved.iterdir():
        if entry.name in VALID_VAULTS:
            continue
        if entry.is_dir():
            rec = _read_video_dir_record(entry, final_resolved)
            if rec:
                items.append(rec)
        elif entry.is_file() and entry.name.lower().endswith(".mp4") and not entry.name.startswith("_"):
            v_inf, p_inf = infer_vault_and_profile(entry.name, None)
            cap_p = entry.with_name(f"{entry.stem}_caption.txt")
            thumb_p = entry.with_name(f"{entry.stem}_thumbnail.jpg")
            cap_txt = cap_p.read_text(encoding="utf-8", errors="ignore") if cap_p.is_file() else ""
            items.append({
                "folder": "",
                "folder_name": entry.stem,
                "rel_video": entry.name,
                "rel_thumbnail": thumb_p.name if thumb_p.is_file() else "",
                "title": entry.name,
                "source": v_inf,
                "vault": v_inf,
                "profile_slug": p_inf,
                "profile_name": "Threads Chung" if v_inf == "threads" else "Reup Chung",
                "creator_name": "",
                "duration_sec": 0,
                "thumbnail_source": "",
                "caption": cap_txt,
                "drive_url": "",
                "drive_file_id": "",
                "mtime": entry.stat().st_mtime,
                "file_size": entry.stat().st_size,
            })

    # Attach lifecycle info & cloud-archived entries
    if include_lifecycle:
        try:
            import video_lifecycle_store
            reg = video_lifecycle_store.load_lifecycle_registry()
            by_fname = {}
            for _, lrec in (reg.get("items") or {}).items():
                fn = str(lrec.get("file_name") or "").strip()
                if fn:
                    by_fname[fn] = lrec
            seen_files = set()
            for it in items:
                fn = it["rel_video"]
                seen_files.add(fn)
                lrec = by_fname.get(fn)
                if lrec:
                    it["lifecycle_status"] = lrec.get("status", "rendered")
                    it["lifecycle_label"] = lrec.get("status_label") or video_lifecycle_store.STATUS_LABELS_VI.get(it["lifecycle_status"], it["lifecycle_status"])
                    it["video_type"] = lrec.get("video_type") or it["source"]
                    it["drive_url"] = it.get("drive_url") or lrec.get("drive_url", "")
                    it["platforms"] = lrec.get("platforms", {})
                    it["post_url"] = lrec.get("post_url", "")
                    if lrec.get("profile_slug"):
                        it["profile_slug"] = lrec["profile_slug"]
                else:
                    it["lifecycle_status"] = "ready_on_drive" if it.get("drive_url") else "rendered"
                    it["lifecycle_label"] = "Đã lên Drive" if it.get("drive_url") else "Đã render local"
                    it["video_type"] = "reup_douyin" if it["vault"] == "reup" else "threads_meme"
                    it["platforms"] = {}

            for fn, lrec in by_fname.items():
                if fn in seen_files:
                    continue
                v_inf, p_inf = infer_vault_and_profile(fn, lrec)
                items.append({
                    "folder": "",
                    "folder_name": fn,
                    "rel_video": fn,
                    "rel_thumbnail": "",
                    "title": lrec.get("title") or fn,
                    "source": v_inf,
                    "vault": v_inf,
                    "profile_slug": lrec.get("profile_slug") or p_inf,
                    "profile_name": lrec.get("profile_name") or p_inf,
                    "creator_name": "",
                    "duration_sec": 0,
                    "thumbnail_source": "",
                    "caption": "",
                    "mtime": 0,
                    "local_deleted": True,
                    "lifecycle_status": lrec.get("status", "ready_on_drive"),
                    "lifecycle_label": lrec.get("status_label") or video_lifecycle_store.STATUS_LABELS_VI.get(lrec.get("status", ""), lrec.get("status", "")),
                    "drive_url": lrec.get("drive_url", ""),
                    "platforms": lrec.get("platforms", {}),
                    "post_url": lrec.get("post_url", ""),
                })
        except Exception:
            pass

    # Enrich profile names from profile registry
    profiles_data = load_profiles()
    name_map = {
        (v, p["slug"]): p["name"]
        for v in VALID_VAULTS
        for p in profiles_data.get(v, [])
    }
    for it in items:
        key = (it["vault"], it["profile_slug"])
        if key in name_map:
            it["profile_name"] = name_map[key]

    v_filter = str(vault or "all").strip().lower()
    p_filter = str(profile_slug or "all").strip().lower()
    filtered = []
    for it in items:
        if v_filter in VALID_VAULTS and it.get("vault") != v_filter:
            continue
        if p_filter and p_filter != "all" and it.get("profile_slug", "").lower() != p_filter:
            continue
        filtered.append(it)

    filtered.sort(key=lambda x: float(x.get("mtime") or 0.0), reverse=True)
    return filtered[:max(1, int(limit or 120))]


def compute_profile_runway(
    videos: List[Dict[str, Any]],
    profiles: Any,
) -> List[Dict[str, Any]]:
    """Compute remaining unpublished stock & days of posting runway per Profile (Idea 3)."""
    by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for v in videos or []:
        if not isinstance(v, dict):
            continue
        v_vault = str(
            v.get("vault")
            or ("reup" if str(v.get("source") or v.get("video_type") or "").lower().startswith("reup") else "threads")
        ).strip().lower()
        if v_vault not in ("threads", "reup"):
            v_vault = "threads"
        v_slug = str(v.get("profile_slug") or "default").strip() or "default"
        by_key.setdefault((v_vault, v_slug), []).append(v)

    flat_profiles: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(profiles, dict):
        for v_name in ("threads", "reup"):
            for prof in profiles.get(v_name) or []:
                if isinstance(prof, dict):
                    flat_profiles.append((v_name, prof))
    elif isinstance(profiles, list):
        for prof in profiles:
            if isinstance(prof, dict):
                v_name = str(prof.get("vault") or "reup").strip().lower()
                flat_profiles.append((v_name, prof))

    result = []
    for v_name, prof in flat_profiles:
        slug = str(prof.get("slug") or "default").strip() or "default"
        pvids = by_key.get((v_name, slug), [])
        published = sum(1 for x in pvids if x.get("lifecycle_status") == "published")
        scheduled = sum(1 for x in pvids if x.get("lifecycle_status") == "scheduled")
        ready = max(0, len(pvids) - published - scheduled)
        ppd = max(1, int(prof.get("posts_per_day") or 2))
        runway_days = round(ready / ppd, 1)
        if ready == 0:
            health = "empty"
            status_emoji = "🔴"
            health_label = "🔴 Hết kho chưa đăng"
        elif runway_days < 2.0:
            health = "low"
            status_emoji = "🟠"
            health_label = f"🟠 Còn {ready} bài (~{runway_days} ngày)"
        else:
            health = "healthy"
            status_emoji = "🟢"
            health_label = f"🟢 Đủ {runway_days} ngày ({ready} chờ đăng)"
        result.append({
            **prof,
            "vault": v_name,
            "slug": slug,
            "total_videos": len(pvids),
            "ready_count": ready,
            "stock_count": ready,
            "scheduled_count": scheduled,
            "published_count": published,
            "runway_days": runway_days,
            "health": health,
            "status_emoji": status_emoji,
            "health_label": health_label,
        })
    return result


def migrate_legacy_videos_to_vaults(final_dir: Path | str) -> Dict[str, Any]:
    """Safely move legacy flat folders under `output/final/` into `threads/default/` or `reup/default/`."""
    final_root = Path(final_dir).resolve()
    if not final_root.is_dir():
        return {"moved": 0, "errors": []}
    moved = 0
    errors: List[str] = []
    for entry in list(final_root.iterdir()):
        if entry.name in VALID_VAULTS:
            continue
        if not entry.is_dir() or not (entry / "video.mp4").is_file():
            continue
        meta: Dict[str, Any] = {}
        mp = entry / "meta.json"
        if mp.is_file():
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        vault, pslug = infer_vault_and_profile(entry.name, meta)
        dest_parent = final_root / vault / pslug
        dest_parent.mkdir(parents=True, exist_ok=True)
        dest_dir = dest_parent / entry.name
        if dest_dir.exists():
            continue
        try:
            old_rel = f"{entry.name}/video.mp4"
            new_rel = f"{vault}/{pslug}/{entry.name}/video.mp4"
            shutil.move(str(entry), str(dest_dir))
            if mp.name:
                new_mp = dest_dir / "meta.json"
                meta["vault"] = vault
                meta["profile_slug"] = pslug
                meta["folder"] = f"{vault}/{pslug}/{entry.name}"
                try:
                    new_mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
            try:
                import video_lifecycle_store
                reg = video_lifecycle_store.load_lifecycle_registry()
                changed = False
                for _, rec in (reg.get("items") or {}).items():
                    if rec.get("file_name") == old_rel:
                        rec["file_name"] = new_rel
                        rec["profile_slug"] = pslug
                        changed = True
                if changed:
                    video_lifecycle_store.save_lifecycle_registry(reg)
            except Exception:
                pass
            moved += 1
        except Exception as exc:
            errors.append(f"{entry.name}: {exc}")
    return {"moved": moved, "errors": errors}
