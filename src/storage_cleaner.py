"""Safe local storage cleaner & Google Drive retention manager for rendered MP4s."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_RETENTION_MODES = ("immediate", "keep_latest_5", "keep_24h", "keep_all")


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def read_drive_meta_for_mp4(mp4_path: Path) -> Optional[Dict[str, Any]]:
    """Read confirmed `drive_meta.json` for a rendered MP4; returns None if not safely uploaded."""
    candidates = [
        mp4_path.parent / "drive_meta.json",
        mp4_path.with_name(f"{mp4_path.stem}_drive_meta.json"),
    ]
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(data, dict) and str(data.get("driveFileId") or "").strip():
                return data
        except Exception:
            pass
    return None


def get_storage_usage_stats(output_dir: Path) -> Dict[str, Any]:
    """Summarize local disk usage and Drive-backed video counts under `output/`."""
    final_dir = output_dir / "final"
    subdirs = ("final", "tmp_bg", "reup_work", "threads_jobs", "audio")
    breakdown_mb: Dict[str, float] = {}
    total_bytes = 0
    for name in subdirs:
        sz = _dir_size_bytes(output_dir / name)
        total_bytes += sz
        breakdown_mb[name] = round(sz / (1024 * 1024), 2)

    local_mp4_count = 0
    uploaded_count = 0
    if final_dir.is_dir():
        for mp4 in final_dir.rglob("*.mp4"):
            if mp4.is_file():
                local_mp4_count += 1
        for meta in final_dir.rglob("drive_meta.json"):
            if meta.is_file():
                try:
                    d = json.loads(meta.read_text(encoding="utf-8"))
                    if isinstance(d, dict) and str(d.get("driveFileId") or "").strip():
                        uploaded_count += 1
                except Exception:
                    pass

    return {
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "breakdown_mb": breakdown_mb,
        "local_mp4_count": local_mp4_count,
        "drive_uploaded_count": uploaded_count,
    }


def cleanup_uploaded_local_mp4s(
    final_dir: Path,
    retention_mode: str = "keep_latest_5",
) -> Dict[str, Any]:
    """Delete local `.mp4` files ONLY when confirmed in `drive_meta.json` per retention policy."""
    mode = (retention_mode or "keep_latest_5").strip().lower()
    if mode not in VALID_RETENTION_MODES:
        mode = "keep_latest_5"

    if mode == "keep_all" or not final_dir.is_dir():
        return {"retention_mode": mode, "deleted_files": [], "freed_mb": 0.0}

    eligible: List[Dict[str, Any]] = []
    for mp4 in final_dir.rglob("*.mp4"):
        if not mp4.is_file():
            continue
        meta = read_drive_meta_for_mp4(mp4)
        if not meta:
            continue
        try:
            st = mp4.stat()
            eligible.append({"path": mp4, "mtime": st.st_mtime, "size": st.st_size})
        except OSError:
            pass

    eligible.sort(key=lambda x: x["mtime"], reverse=True)
    now_ts = time.time()
    to_delete: List[Dict[str, Any]] = []

    if mode == "immediate":
        to_delete = eligible
    elif mode == "keep_latest_5":
        to_delete = eligible[5:]
    elif mode == "keep_24h":
        cutoff = now_ts - 24 * 3600
        to_delete = [it for it in eligible if it["mtime"] < cutoff]

    deleted_names: List[str] = []
    freed_bytes = 0
    for item in to_delete:
        p: Path = item["path"]
        try:
            p.unlink()
            deleted_names.append(p.name)
            freed_bytes += int(item["size"])
        except OSError:
            pass

    return {
        "retention_mode": mode,
        "deleted_files": deleted_names,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
    }


def cleanup_temp_render_files(
    output_dir: Path,
    max_age_hours: float = 24.0,
) -> Dict[str, Any]:
    """Remove stale intermediate render files (`tmp_bg`, `reup_work`, `threads_jobs`, `audio/_*`)."""
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    deleted_count = 0
    freed_bytes = 0

    for sub in ("tmp_bg", "reup_work", "threads_jobs"):
        d = output_dir / sub
        if not d.is_dir():
            continue
        for f in list(d.rglob("*")):
            if not f.is_file():
                continue
            try:
                st = f.stat()
                if st.st_mtime <= cutoff:
                    sz = st.st_size
                    f.unlink()
                    deleted_count += 1
                    freed_bytes += sz
            except OSError:
                pass

    audio_dir = output_dir / "audio"
    if audio_dir.is_dir():
        for f in list(audio_dir.glob("_*")):
            if not f.is_file():
                continue
            try:
                st = f.stat()
                if st.st_mtime <= cutoff:
                    sz = st.st_size
                    f.unlink()
                    deleted_count += 1
                    freed_bytes += sz
            except OSError:
                pass

    return {
        "deleted_count": deleted_count,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
    }
