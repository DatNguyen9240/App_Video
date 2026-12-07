"""On-demand Google Drive Background Music (BGM) Sync & Tag-based Random Picker.

Syncs `music_manifest.json` from the shared Drive Music Library folder
(`1Uuv6Mw_-7FvVzeS5pd1rpUALPHIHiddH`) into `data/bgm_drive_manifest.json`
and downloads requested tracks on-demand into `assets/bgm/`.
"""

from __future__ import annotations

import json
import os
import random
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parents[1]
BGM_DIR = BASE_DIR / "assets" / "bgm"
BGM_MANIFEST_PATH = BASE_DIR / "data" / "bgm_drive_manifest.json"

DEFAULT_BGM_DRIVE_FOLDER_ID = "1Uuv6Mw_-7FvVzeS5pd1rpUALPHIHiddH"
DEFAULT_BGM_MANIFEST_FILE_ID = "13xPT7Qqal6LQU5nbstBQygfv2WZvlXZj"
AUDIO_EXTS = (".mp3", ".wav", ".m4a")

BGM_CATEGORY_LABELS: Dict[str, str] = {
    "funny": "😂 Hài hước / Meme",
    "gentle": "🎹 Piano nhẹ / Tâm sự",
    "lofi": "☕ Lofi Chill / Thư giãn",
    "sad": "🌧️ Buồn / Sâu lắng",
    "phonk": "🏎️ Phonk / Drift Kịch tính",
    "horror": "👻 Kinh dị / Rùng rợn",
    "cine_epic": "⚔️ Sử thi / Hoành tráng",
    "cine_tension": "⏳ Căng thẳng / Hồi hộp",
    "cine_dark": "🌑 U ám / Nặng nề",
    "cine_mystery": "🕵️ Bí ẩn / Trinh thám",
    "cine_emotion": "💫 Cảm xúc / Điện ảnh",
}


def _resolve_bgm_folder_id(folder_id: str = "") -> str:
    fid = str(folder_id or "").strip()
    if fid and fid != DEFAULT_BGM_DRIVE_FOLDER_ID:
        return fid
    try:
        import drive_sync_orchestrator
        return drive_sync_orchestrator.load_drive_sync_config().get("bgm_folder_id") or DEFAULT_BGM_DRIVE_FOLDER_ID
    except Exception:
        return fid or DEFAULT_BGM_DRIVE_FOLDER_ID


def list_drive_bgm_files(folder_id: str = DEFAULT_BGM_DRIVE_FOLDER_ID) -> List[Dict[str, str]]:
    """List MP3/audio files and manifest JSON in the shared Google Drive BGM folder."""
    url = f"https://drive.google.com/embeddedfolderview?id={urllib.parse.quote(folder_id)}#list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
    entries = re.findall(
        r'id="entry-([A-Za-z0-9_-]{15,})".*?flip-entry-title">([^<]+)<',
        html,
        re.S,
    )
    items: List[Dict[str, str]] = []
    seen = set()
    for fid, raw_name in entries:
        name = raw_name.strip()
        low = name.lower()
        if fid in seen:
            continue
        if low.endswith(AUDIO_EXTS) or low == "music_manifest.json":
            seen.add(fid)
            items.append({"drive_id": fid, "name": name})
    return items


def _download_json_from_drive(file_id: str) -> Optional[Dict[str, Any]]:
    try:
        url = f"https://drive.google.com/uc?export=download&id={urllib.parse.quote(file_id)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _download_bgm_file(file_id: str, dest_path: Path, oauth_token: str = "") -> bool:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if oauth_token:
        try:
            import drive_sync_orchestrator
            return drive_sync_orchestrator.download_drive_file_with_oauth(
                file_id, dest_path, oauth_token=oauth_token, timeout=90
            )
        except Exception:
            pass
    try:
        import meme_drive_sync
        return meme_drive_sync.download_drive_file(file_id, dest_path, timeout=90)
    except Exception:
        return False


def _infer_bgm_category(filename: str) -> str:
    low = (filename or "").lower()
    for prefix in sorted(BGM_CATEGORY_LABELS.keys(), key=len, reverse=True):
        if low.startswith(prefix):
            return prefix
    if "chill" in low or "lofi" in low:
        return "lofi"
    if "piano" in low or "gentle" in low:
        return "gentle"
    if "sad" in low:
        return "sad"
    if "funny" in low or "meme" in low:
        return "funny"
    return "lofi"


def sync_bgm_manifest(
    folder_id: str = "",
    oauth_token: str = "",
    manifest_path: Path = BGM_MANIFEST_PATH,
) -> Dict[str, Any]:
    """Download `music_manifest.json` from Drive, merge live entries, and cache locally."""
    fid = _resolve_bgm_folder_id(folder_id)
    live_entries: List[Dict[str, str]] = []
    try:
        live_entries = list_drive_bgm_files(fid)
    except Exception:
        live_entries = []

    manifest_fid = DEFAULT_BGM_MANIFEST_FILE_ID
    for e in live_entries:
        if e["name"].lower() == "music_manifest.json":
            manifest_fid = e["drive_id"]
            break

    remote_manifest = _download_json_from_drive(manifest_fid)
    items: List[Dict[str, Any]] = []
    by_filename: Dict[str, Dict[str, Any]] = {}

    if isinstance(remote_manifest, dict) and isinstance(remote_manifest.get("items"), list):
        for raw_it in remote_manifest["items"]:
            if not isinstance(raw_it, dict):
                continue
            fname = str(raw_it.get("filename") or "").strip()
            if not fname:
                continue
            item = {
                **raw_it,
                "filename": fname,
                "category": str(raw_it.get("category") or _infer_bgm_category(fname)).strip(),
                "drive_file_id": str(raw_it.get("drive_file_id") or "").strip(),
                "tags": [str(t).strip() for t in (raw_it.get("tags") or []) if str(t).strip()],
            }
            items.append(item)
            by_filename[fname.lower()] = item

    # Merge extra audio files discovered in folder listing that are not yet in music_manifest.json
    for e in live_entries:
        fname = e["name"]
        if not fname.lower().endswith(AUDIO_EXTS):
            continue
        if fname.lower() not in by_filename:
            item = {
                "id": f"mus-live-{len(items) + 1:03d}",
                "filename": fname,
                "name": Path(fname).stem.replace("_", " ").title(),
                "category": _infer_bgm_category(fname),
                "drive_file_id": e["drive_id"],
                "mood": "",
                "tags": [_infer_bgm_category(fname)],
                "duration_sec": 0.0,
            }
            items.append(item)
            by_filename[fname.lower()] = item
        elif not by_filename[fname.lower()].get("drive_file_id"):
            by_filename[fname.lower()]["drive_file_id"] = e["drive_id"]

    payload = {
        "folder_id": fid,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "items": items,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(manifest_path)
    return payload


def load_bgm_manifest(
    auto_sync: bool = False,
    manifest_path: Path = BGM_MANIFEST_PATH,
) -> Dict[str, Any]:
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                return data
        except Exception:
            pass
    if auto_sync and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            return sync_bgm_manifest(manifest_path=manifest_path)
        except Exception:
            pass
    return {"folder_id": DEFAULT_BGM_DRIVE_FOLDER_ID, "updated_at": None, "count": 0, "items": []}


def _format_duration_mmss(sec: float) -> str:
    s = max(0, int(round(float(sec or 0.0))))
    if s <= 0:
        return ""
    return f"{s // 60}:{s % 60:02d}"


def get_bgm_catalog(
    include_local_only: bool = True,
    manifest_path: Path = BGM_MANIFEST_PATH,
    bgm_dir: Path = BGM_DIR,
) -> Dict[str, Any]:
    """Build UI catalog options with 11 Tag Random groups + all individual Drive/local tracks."""
    manifest = load_bgm_manifest(auto_sync=True, manifest_path=manifest_path)
    raw_items = list(manifest.get("items") or [])
    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    seen_files = set()

    for it in raw_items:
        fname = str(it.get("filename") or "").strip()
        if not fname:
            continue
        seen_files.add(fname.lower())
        cat = str(it.get("category") or _infer_bgm_category(fname)).strip()
        by_cat.setdefault(cat, []).append(it)

    if include_local_only and bgm_dir.is_dir():
        for p in sorted(bgm_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS and p.name.lower() not in seen_files:
                cat = _infer_bgm_category(p.name)
                entry = {
                    "filename": p.name,
                    "name": p.stem.replace("_", " ").title(),
                    "category": cat,
                    "drive_file_id": "",
                    "duration_sec": 0.0,
                    "local_only": True,
                }
                raw_items.append(entry)
                by_cat.setdefault(cat, []).append(entry)
                seen_files.add(p.name.lower())

    total_tracks = len(raw_items)
    options: List[Dict[str, Any]] = [
        {"id": "random", "name": f"🎲 Ngẫu nhiên (Toàn bộ {total_tracks} bài nhạc Drive)", "kind": "meta"},
        {"id": "none", "name": "🔇 Tắt nhạc nền (Chỉ giọng đọc & SFX)", "kind": "meta"},
    ]

    categories_summary: List[Dict[str, Any]] = []
    # 1. Category Random tags first (only categories with >= 1 track)
    ordered_cats = list(BGM_CATEGORY_LABELS.keys()) + sorted(c for c in by_cat if c not in BGM_CATEGORY_LABELS)
    for cat in ordered_cats:
        cat_items = by_cat.get(cat) or []
        if not cat_items:
            continue
        lbl = BGM_CATEGORY_LABELS.get(cat, f"🎵 {cat}")
        categories_summary.append({"category": cat, "label": lbl, "count": len(cat_items)})
        options.append({
            "id": f"tag:{cat}",
            "name": f"🎲 Random {lbl} ({len(cat_items)} bài)",
            "kind": "tag",
            "category": cat,
            "count": len(cat_items),
        })

    # 2. Individual tracks grouped neatly
    for cat in ordered_cats:
        cat_items = by_cat.get(cat) or []
        if not cat_items:
            continue
        lbl = BGM_CATEGORY_LABELS.get(cat, cat)
        short_tag = lbl.split(" ", 1)[1].split("/")[0].strip() if " " in lbl else lbl
        for it in sorted(cat_items, key=lambda x: str(x.get("filename") or "")):
            fname = it["filename"]
            disp = str(it.get("name") or fname).strip()
            dur_str = _format_duration_mmss(it.get("duration_sec"))
            cached = (bgm_dir / fname).is_file()
            mark = "✓" if cached else "☁️"
            dur_txt = f" ({dur_str})" if dur_str else ""
            options.append({
                "id": fname,
                "name": f"{mark} [{short_tag}] {disp}{dur_txt}",
                "kind": "track",
                "category": cat,
                "filename": fname,
                "cached": cached,
                "mood": it.get("mood", ""),
            })

    return {
        "options": options,
        "categories": categories_summary,
        "items": raw_items,
        "total": total_tracks,
        "updated_at": manifest.get("updated_at"),
    }


def resolve_bgm_file(
    bgm_choice: str = "random",
    mood_hint: str = "",
    oauth_token: str = "",
    manifest_path: Path = BGM_MANIFEST_PATH,
    bgm_dir: Path = BGM_DIR,
) -> Optional[str]:
    """Resolve `bgm_choice` ('none' | 'random' | 'auto' | 'tag:<cat>' | '<filename>') to a local MP3 path."""
    choice = str(bgm_choice or "random").strip()
    low = choice.lower()
    if low == "none":
        return None

    # Exact file already present locally
    if low not in ("random", "auto") and not low.startswith("tag:"):
        local_exact = bgm_dir / choice
        if local_exact.is_file() and local_exact.stat().st_size > 2048:
            return str(local_exact)

    manifest = load_bgm_manifest(auto_sync=True, manifest_path=manifest_path)
    items = list(manifest.get("items") or [])
    picked: Optional[Dict[str, Any]] = None

    if low.startswith("tag:"):
        tag_key = low.split(":", 1)[1].strip()
        cands = [
            it for it in items
            if str(it.get("category") or "").lower() == tag_key
            or any(tag_key in str(t).lower() for t in (it.get("tags") or []))
        ]
        if cands:
            picked = random.choice(cands)
        elif bgm_dir.is_dir():
            local_cands = [
                p for p in bgm_dir.iterdir()
                if p.is_file() and p.suffix.lower() in AUDIO_EXTS and tag_key in p.name.lower()
            ]
            if local_cands:
                return str(random.choice(local_cands))
    elif low not in ("random", "auto"):
        for it in items:
            if str(it.get("filename") or "").lower() == low:
                picked = it
                break
    else:
        cands = items
        if mood_hint and items:
            mh = mood_hint.lower()
            mood_cands = [
                it for it in items
                if mh in str(it.get("category") or "").lower()
                or mh in str(it.get("mood") or "").lower()
                or any(mh in str(t).lower() for t in (it.get("tags") or []))
            ]
            if mood_cands:
                cands = mood_cands
        if cands:
            picked = random.choice(cands)

    if picked:
        fname = str(picked.get("filename") or "").strip()
        if fname:
            dest = bgm_dir / fname
            if dest.is_file() and dest.stat().st_size > 2048:
                return str(dest)
            fid = str(picked.get("drive_file_id") or "").strip()
            if fid and _download_bgm_file(fid, dest, oauth_token=oauth_token):
                return str(dest)

    # Safe fallback to already-downloaded local files matching tag/random
    if bgm_dir.is_dir():
        locals_all = [
            p for p in sorted(bgm_dir.iterdir())
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS and p.stat().st_size > 2048
        ]
        if low.startswith("tag:"):
            tag_key = low.split(":", 1)[1].strip()
            tag_locals = [p for p in locals_all if tag_key in p.name.lower()]
            if tag_locals:
                return str(random.choice(tag_locals))
        if locals_all:
            return str(random.choice(locals_all))
    return None


def download_all_bgm_files(
    oauth_token: str = "",
    manifest_path: Path = BGM_MANIFEST_PATH,
    bgm_dir: Path = BGM_DIR,
) -> Dict[str, Any]:
    """Pre-download all Drive manifest tracks into `assets/bgm/` for offline rendering."""
    manifest = load_bgm_manifest(auto_sync=True, manifest_path=manifest_path)
    items = list(manifest.get("items") or [])
    bgm_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    skipped = 0
    failed = 0
    for it in items:
        fname = str(it.get("filename") or "").strip()
        fid = str(it.get("drive_file_id") or "").strip()
        if not fname:
            continue
        dest = bgm_dir / fname
        if dest.is_file() and dest.stat().st_size > 2048:
            skipped += 1
            continue
        if fid and _download_bgm_file(fid, dest, oauth_token=oauth_token):
            downloaded += 1
        else:
            failed += 1
    return {
        "total": len(items),
        "downloaded": downloaded,
        "skipped": skipped,
        "failed": failed,
    }
