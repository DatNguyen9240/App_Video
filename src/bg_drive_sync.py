"""On-demand Google Drive Background & Satisfying Video Sync.

Fetches background/satisfying videos from the shared Google Drive folder
(`1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4`) into `output/tmp_bg/` only when needed,
so local `assets/backgrounds/` and `assets/satisfying/` stay lightweight.
"""

from __future__ import annotations

import random
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parents[1]
TMP_BG_CACHE_DIR = BASE_DIR / "output" / "tmp_bg"
DEFAULT_BG_DRIVE_FOLDER_ID = "1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4"
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi")

CATEGORY_KEYWORDS: Dict[str, tuple[str, ...]] = {
    "kinetic_sand": ("kinetic_sand", "sand"),
    "hypnotic": ("sacred_spiral", "hypnotic", "spiral"),
    "puzzle": ("kaleidoscope", "pendulum", "puzzle"),
    "food": ("food", "mukbang"),
    "wireframe_grid": ("wireframe", "grid"),
    "infinity_neon": ("infinity_base_neon", "infinity"),
    "infinity": ("infinity_base", "infinity"),
    "minecraft": ("minecraft", "parkour"),
    "gta5": ("gta5", "gta"),
    "subway": ("subway",),
    "asmr": ("asmr", "soap"),
}


def list_drive_bg_files(folder_id: str = DEFAULT_BG_DRIVE_FOLDER_ID) -> List[Dict[str, str]]:
    """List video files in the public Google Drive backgrounds folder."""
    url = f"https://drive.google.com/embeddedfolderview?id={urllib.parse.quote(folder_id)}#list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="ignore")
    entries = re.findall(
        r'id="entry-([A-Za-z0-9_-]{15,})".*?flip-entry-title">([^<]+)<',
        html,
        re.S,
    )
    items: List[Dict[str, str]] = []
    seen = set()
    for fid, raw_name in entries:
        name = raw_name.strip()
        if fid in seen or not name.lower().endswith(VIDEO_EXTS):
            continue
        seen.add(fid)
        items.append({"drive_id": fid, "name": name})
    return items


def _download_drive_bg_file(file_id: str, dest_path: Path) -> bool:
    try:
        import meme_drive_sync
        return meme_drive_sync.download_drive_file(file_id, dest_path, timeout=90)
    except Exception:
        return False


def _resolve_bg_folder_id(folder_id: str = "") -> str:
    fid = str(folder_id or "").strip()
    if fid and fid != DEFAULT_BG_DRIVE_FOLDER_ID:
        return fid
    try:
        import drive_sync_orchestrator
        return drive_sync_orchestrator.load_drive_sync_config().get("bg_folder_id") or DEFAULT_BG_DRIVE_FOLDER_ID
    except Exception:
        return fid or DEFAULT_BG_DRIVE_FOLDER_ID


def fetch_background_from_drive(
    mode_or_category: str = "random",
    folder_id: str = "",
    cache_dir: Path = TMP_BG_CACHE_DIR,
) -> Optional[str]:
    """Fetch a matching background video from Drive into temporary cache (`output/tmp_bg/`)."""
    folder_id = _resolve_bg_folder_id(folder_id)
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = (mode_or_category or "random").strip().lower()
    kws = CATEGORY_KEYWORDS.get(key, (key,)) if key not in ("random", "auto", "gameplay") else ()

    # 1. Check tmp_bg cache first
    cached = [p for p in cache_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS and p.stat().st_size > 10000]
    if kws:
        matched_cached = [p for p in cached if any(kw in p.name.lower() for kw in kws)]
        if matched_cached:
            return str(random.choice(matched_cached))
    elif cached:
        return str(random.choice(cached))

    # 2. Query Drive folder and download matching clip on demand
    try:
        files = list_drive_bg_files(folder_id)
    except Exception:
        return None
    if not files:
        return None

    candidates = [f for f in files if any(kw in f["name"].lower() for kw in kws)] if kws else files
    if not candidates:
        candidates = files
    picked = random.choice(candidates)
    dest = cache_dir / picked["name"]
    if dest.exists() and dest.stat().st_size > 10000:
        return str(dest)
    if _download_drive_bg_file(picked["drive_id"], dest):
        return str(dest)
    return None
