"""Local cache & JPEG converter for crawled Threads photo media (from Google Drive or URL)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parents[2]
CACHE_DIR = BASE_DIR / "data" / "market_media"


def _extract_drive_id(entry: Dict[str, Any]) -> str:
    fid = str(entry.get("drive_file_id") or "").strip()
    if fid:
        return fid
    link = str(entry.get("drive_link") or "").strip()
    m = re.search(r"/d/([A-Za-z0-9_-]{15,})", link)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([A-Za-z0-9_-]{15,})", link)
    return m2.group(1) if m2 else ""


def _convert_to_clean_jpeg(src_path: Path, dst_path: Path) -> bool:
    try:
        from PIL import Image, ImageOps
        with Image.open(src_path) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst_path.with_suffix(".tmp.jpg")
            rgb.save(tmp, format="JPEG", quality=92)
            tmp.replace(dst_path)
            return dst_path.exists() and dst_path.stat().st_size > 1000
    except Exception:
        return False


def _download_drive_raw(file_id: str, raw_path: Path, oauth_token: str = "") -> bool:
    try:
        import sys
        src_dir = str(BASE_DIR / "src")
        if src_dir not in sys.path:
            sys.path.insert(0, src_dir)
        try:
            import drive_sync_orchestrator
            return drive_sync_orchestrator.download_drive_file_with_oauth(
                file_id, raw_path, oauth_token=oauth_token, timeout=45
            )
        except Exception:
            import meme_drive_sync
            return meme_drive_sync.download_drive_file(file_id, raw_path, timeout=45)
    except Exception:
        return False


def _download_url_raw(url: str, raw_path: Path) -> bool:
    try:
        import requests
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        if resp.status_code == 200 and len(resp.content) > 1000:
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_bytes(resp.content)
            return True
    except Exception:
        pass
    return False


def ensure_media_image_local(
    media_entry: Dict[str, Any] | str,
    cache_dir: Path = CACHE_DIR,
    oauth_token: str = "",
) -> Optional[str]:
    """Ensure a crawled photo (`drive_file_id`, `url`, or `local_path`) is cached locally as a clean JPEG."""
    if isinstance(media_entry, str):
        media_entry = {"drive_file_id": media_entry}
    if not isinstance(media_entry, dict):
        return None
    if str(media_entry.get("type") or "photo").strip().lower() == "video":
        return None

    local_p = str(media_entry.get("local_path") or "").strip()
    if local_p and Path(local_p).is_file():
        return local_p

    cache_dir.mkdir(parents=True, exist_ok=True)
    fid = _extract_drive_id(media_entry)
    url = str(media_entry.get("url") or "").strip()

    if fid:
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", fid)
        final_jpg = cache_dir / f"{safe_id}.jpg"
        if final_jpg.is_file() and final_jpg.stat().st_size > 1000:
            return str(final_jpg)
        raw_tmp = cache_dir / f"{safe_id}.raw"
        ok = _download_drive_raw(safe_id, raw_tmp, oauth_token=oauth_token)
        if ok and _convert_to_clean_jpeg(raw_tmp, final_jpg):
            raw_tmp.unlink(missing_ok=True)
            return str(final_jpg)
        raw_tmp.unlink(missing_ok=True)

    if url and url.startswith(("http://", "https://")):
        uh = hashlib.md5(url.encode("utf-8")).hexdigest()[:14]
        final_jpg = cache_dir / f"url_{uh}.jpg"
        if final_jpg.is_file() and final_jpg.stat().st_size > 1000:
            return str(final_jpg)
        raw_tmp = cache_dir / f"url_{uh}.raw"
        if _download_url_raw(url, raw_tmp) and _convert_to_clean_jpeg(raw_tmp, final_jpg):
            raw_tmp.unlink(missing_ok=True)
            return str(final_jpg)
        raw_tmp.unlink(missing_ok=True)

    return None
