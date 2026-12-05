"""Google Drive Video Meme Sync, Legacy GIF Purge & Gemini AI Context Tagging.

Downloads all MP4/video memes from the configured Google Drive folder into
`assets/memes_video/`, removes all legacy `assets/memes/*.gif` files, probes
each clip with ffprobe (duration, audio stream), and uses Gemini AI to
normalize filenames (`snake_case.mp4`) and build `assets/memes_catalog.json`
for context-aware meme selection.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SYNC_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {
    "running": False,
    "stage": "idle",
    "total": 0,
    "downloaded": 0,
    "skipped": 0,
    "failed": 0,
    "message": "",
    "last_result": None,
}


def get_sync_status() -> Dict[str, Any]:
    with _SYNC_LOCK:
        return dict(_SYNC_STATE)

BASE_DIR = Path(__file__).resolve().parents[1]
MEMES_DIR = BASE_DIR / "assets" / "memes"
MEMES_VIDEO_DIR = BASE_DIR / "assets" / "memes_video"
CATALOG_PATH = BASE_DIR / "assets" / "memes_catalog.json"

DEFAULT_MEME_DRIVE_FOLDER_ID = "1-IVf-pMDR2vUjNGDPGTZvi2qzg-GN4tC"
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi")


def _slugify_stem(name: str) -> str:
    stem = Path(name).stem.lower()
    stem = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    if not stem:
        stem = "meme_clip"
    return stem[:64].strip("_")


def list_drive_folder_files(folder_id: str = DEFAULT_MEME_DRIVE_FOLDER_ID) -> List[Dict[str, str]]:
    """List video files inside a public Google Drive folder via embeddedfolderview."""
    url = f"https://drive.google.com/embeddedfolderview?id={urllib.parse.quote(folder_id)}#list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
    entries = re.findall(
        r'id="entry-([A-Za-z0-9_-]{15,})".*?flip-entry-title">([^<]+)<',
        html,
        re.S,
    )
    items: List[Dict[str, str]] = []
    seen_ids = set()
    for fid, raw_name in entries:
        name = raw_name.strip()
        if fid in seen_ids:
            continue
        if not name.lower().endswith(VIDEO_EXTS):
            continue
        seen_ids.add(fid)
        items.append({"drive_id": fid, "original_name": name})
    return items


def download_drive_file(file_id: str, dest_path: Path, timeout: int = 60) -> bool:
    """Download a public Google Drive file cleanly without gdown."""
    import requests

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".part")
    session = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0"}

    urls = [
        f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t",
        f"https://drive.google.com/uc?export=download&id={file_id}&confirm=t",
    ]
    for url in urls:
        try:
            with session.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=True) as r:
                if r.status_code != 200:
                    continue
                ct = (r.headers.get("Content-Type") or "").lower()
                if "text/html" in ct:
                    html = r.text
                    m = re.search(r'confirm=([0-9A-Za-z_]+)', html)
                    uuid_m = re.search(r'name="uuid"\s+value="([^"]+)"', html)
                    if m or uuid_m:
                        params = {"id": file_id, "export": "download", "confirm": m.group(1) if m else "t"}
                        if uuid_m:
                            params["uuid"] = uuid_m.group(1)
                        with session.get(
                            "https://drive.usercontent.google.com/download",
                            params=params,
                            headers=headers,
                            stream=True,
                            timeout=timeout,
                        ) as r2:
                            if r2.status_code != 200 or "text/html" in (r2.headers.get("Content-Type") or "").lower():
                                continue
                            with open(tmp_path, "wb") as f:
                                for chunk in r2.iter_content(chunk_size=65536):
                                    if chunk:
                                        f.write(chunk)
                            tmp_path.replace(dest_path)
                            return dest_path.exists() and dest_path.stat().st_size > 1024
                    continue
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                if tmp_path.exists() and tmp_path.stat().st_size > 1024:
                    tmp_path.replace(dest_path)
                    return True
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
    return False


def probe_video_metadata(video_path: Path) -> Dict[str, Any]:
    """Inspect duration, resolution, and native audio presence (ffprobe -> imageio_ffmpeg -> magic header)."""
    info: Dict[str, Any] = {
        "is_valid": False,
        "duration_sec": 0.0,
        "width": 0,
        "height": 0,
        "has_audio": False,
    }
    if not video_path.is_file() or video_path.stat().st_size < 2048:
        return info

    # 1. Try ffprobe if installed
    try:
        cmd = [
            "ffprobe", "-v", "quiet",
            "-print_format", "json",
            "-show_format", "-show_streams",
            str(video_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            streams = data.get("streams") or []
            fmt = data.get("format") or {}
            has_video = False
            for st in streams:
                ctype = st.get("codec_type")
                if ctype == "video":
                    has_video = True
                    info["width"] = int(st.get("width") or 0)
                    info["height"] = int(st.get("height") or 0)
                elif ctype == "audio":
                    info["has_audio"] = True
            info["duration_sec"] = round(float(fmt.get("duration") or 0.0), 2)
            info["is_valid"] = has_video and info["duration_sec"] > 0.1
            if info["is_valid"]:
                return info
    except Exception:
        pass

    # 2. Fallback: imageio_ffmpeg / ffmpeg -i stderr parsing
    try:
        ffmpeg_exe = "ffmpeg"
        try:
            import imageio_ffmpeg
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            pass
        res = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(video_path)],
            capture_output=True, text=True, errors="ignore", timeout=15,
        )
        stderr = res.stderr or ""
        m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
        if m_dur:
            dur = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
            info["duration_sec"] = round(dur, 2)
        m_res = re.search(r"Video:.*?(\d{2,4})x(\d{2,4})", stderr)
        if m_res:
            info["width"] = int(m_res.group(1))
            info["height"] = int(m_res.group(2))
        if "Audio:" in stderr:
            info["has_audio"] = True
        if m_res and info["duration_sec"] > 0.1:
            info["is_valid"] = True
            return info
    except Exception:
        pass

    # 3. Last-resort binary header check (prevents deleting valid MP4s when ffmpeg/ffprobe unavailable)
    try:
        head = video_path.read_bytes()[:64]
        low_head = head.lstrip().lower()
        if low_head.startswith((b"<html", b"<!doctype", b"{")):
            return info
        if b"ftyp" in head or head.startswith(b"\x1a\x45\xdf\xa3"):
            info["is_valid"] = True
            info["has_audio"] = True
            return info
    except Exception:
        pass
    return info


def _heuristic_classify(original_name: str) -> Dict[str, Any]:
    stem = _slugify_stem(original_name)
    low = original_name.lower()
    is_gs = "green-screen" in low or "greenscreen" in low
    emotions: List[str] = []
    if any(k in low for k in ("laugh", "funny", "dance", "club", "haha", "clown")):
        emotions.append("funny")
    if any(k in low for k in ("shock", "omg", "what", "fbi", "wow", "damn", "hey", "boom")):
        emotions.append("shock")
    if any(k in low for k in ("cry", "sad", "pain", "beg", "dont-do", "curb", "violin", "damage")):
        emotions.append("sad")
    if any(k in low for k in ("confused", "huh", "thinking", "sure", "wait", "hold-up", "awkward")):
        emotions.append("confused")
    if any(k in low for k in ("dramatic", "instinct", "attack", "coffin", "credits", "wasted", "later")):
        emotions.append("dramatic")
    if any(k in low for k in ("eye", "bruh", "clown", "roast", "stare")):
        emotions.append("sarcastic")
    if not emotions:
        emotions = ["funny"]
    pretty = " ".join(w.capitalize() for w in stem.split("_"))[:44]
    return {
        "id": stem,
        "label_vi": f"🎬 {pretty}",
        "emotions": emotions,
        "context_vi": f"Phù hợp khi nội dung mang sắc thái {', '.join(emotions)} ({pretty}).",
        "keywords_vi": [w for w in stem.split("_") if len(w) >= 2] + emotions,
        "is_greenscreen": is_gs,
    }


def _load_gemini_keys() -> List[str]:
    keys: List[str] = []
    try:
        import db_store
        keys.extend([k for k in (db_store.get_active_gemini_keys() or []) if k])
    except Exception:
        pass
    env_k = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_k and env_k not in keys:
        keys.append(env_k)
    return keys


def classify_memes_with_gemini(items: List[Dict[str, Any]], batch_size: int = 45) -> Dict[str, Dict[str, Any]]:
    """Use Gemini AI to assign clean snake_case IDs and Vietnamese context tags."""
    results: Dict[str, Dict[str, Any]] = {}
    keys = _load_gemini_keys()
    if not keys:
        for it in items:
            results[it["original_name"]] = _heuristic_classify(it["original_name"])
        return results

    try:
        from google import genai
        from google.genai import types
    except Exception:
        for it in items:
            results[it["original_name"]] = _heuristic_classify(it["original_name"])
        return results

    for i in range(0, len(items), batch_size):
        batch = items[i : i + batch_size]
        lines = [
            f"- {it['original_name']} (duration={it.get('duration_sec', 0)}s, has_audio={it.get('has_audio', True)})"
            for it in batch
        ]
        prompt = (
            "Bạn là biên tập viên video meme Việt Nam (TikTok/Reels/Threads).\n"
            "Hãy chuẩn hóa danh sách file video meme sau để AI có thể chọn đúng meme theo ngữ cảnh câu văn tiếng Việt.\n"
            "Với mỗi file, trả về JSON array các object có đúng các key:\n"
            '  "original_name": đúng tên file đầu vào,\n'
            '  "id": tên chuẩn snake_case tiếng Anh ngắn gọn sạch ASCII (không dấu, không khoảng trắng, tối đa 42 ký tự, mô tả đúng meme đó, bỏ mã rác như -qcl4hzmw),\n'
            '  "label_vi": nhãn tiếng Việt ngắn gọn có 1 emoji ở đầu (tối đa 48 ký tự),\n'
            '  "emotions": mảng gồm 1-3 giá trị trong ["funny","shock","dramatic","confused","sad","roast","sarcastic","smart","hype","waiting"],\n'
            '  "context_vi": 1 câu tiếng Việt mô tả chính xác ngữ cảnh câu chuyện/comment nào nên chèn meme này,\n'
            '  "keywords_vi": mảng 6-10 từ khóa tiếng Việt / Gen Z / emoji hay xuất hiện trong câu văn khớp meme này,\n'
            '  "is_greenscreen": true nếu tên file có green-screen / greenscreen, ngược lại false.\n\n'
            "Danh sách file:\n" + "\n".join(lines)
        )

        parsed_batch = None
        for api_key in keys:
            try:
                client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
                resp = client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.2,
                    ),
                )
                raw = (resp.text or "").strip()
                arr = json.loads(raw)
                if isinstance(arr, list):
                    parsed_batch = arr
                    break
            except Exception:
                continue

        if parsed_batch:
            by_orig = {str(x.get("original_name") or ""): x for x in parsed_batch if isinstance(x, dict)}
            for it in batch:
                orig = it["original_name"]
                ai = by_orig.get(orig)
                if ai:
                    results[orig] = {
                        "id": _slugify_stem(ai.get("id") or orig),
                        "label_vi": str(ai.get("label_vi") or "").strip() or _heuristic_classify(orig)["label_vi"],
                        "emotions": [str(e).lower() for e in (ai.get("emotions") or ["funny"]) if str(e).strip()],
                        "context_vi": str(ai.get("context_vi") or "").strip(),
                        "keywords_vi": [str(k).lower() for k in (ai.get("keywords_vi") or []) if str(k).strip()],
                        "is_greenscreen": bool(ai.get("is_greenscreen")) or ("green-screen" in orig.lower()),
                    }
                else:
                    results[orig] = _heuristic_classify(orig)
        else:
            for it in batch:
                results[it["original_name"]] = _heuristic_classify(it["original_name"])
    return results


def purge_legacy_gif_memes(memes_dir: Path = MEMES_DIR) -> int:
    """Remove all legacy .gif files in assets/memes/."""
    if not memes_dir.is_dir():
        return 0
    removed = 0
    for f in memes_dir.iterdir():
        if f.is_file() and f.suffix.lower() == ".gif":
            try:
                f.unlink()
                removed += 1
            except Exception:
                pass
    return removed


def _resolve_meme_folder_id(folder_id: str = "") -> str:
    fid = str(folder_id or "").strip()
    if fid:
        return fid
    try:
        import drive_sync_orchestrator
        return drive_sync_orchestrator.load_drive_sync_config().get("meme_folder_id") or DEFAULT_MEME_DRIVE_FOLDER_ID
    except Exception:
        return DEFAULT_MEME_DRIVE_FOLDER_ID


def sync_drive_memes(
    folder_id: str = "",
    max_workers: int = 6,
    reclassify_existing: bool = False,
) -> Dict[str, Any]:
    """Download Drive video memes, purge GIFs, reuse catalog metadata when available, and write catalog."""
    folder_id = _resolve_meme_folder_id(folder_id)
    MEMES_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    removed_gifs = purge_legacy_gif_memes()

    existing_catalog: List[Dict[str, Any]] = []
    if CATALOG_PATH.exists():
        try:
            existing_catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing_catalog = []

    by_drive_id = {x.get("drive_id"): x for x in existing_catalog if x.get("drive_id")}
    by_orig_name = {x.get("original_drive_name"): x for x in existing_catalog if x.get("original_drive_name")}

    with _SYNC_LOCK:
        _SYNC_STATE.update({
            "running": True,
            "stage": "listing",
            "total": len(existing_catalog),
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "message": "Đang quét danh sách Video Meme trên Google Drive...",
        })

    try:
        drive_files = list_drive_folder_files(folder_id)
    except Exception:
        drive_files = []

    # Fallback: if Drive folder scraping fails on a restricted network, use known drive_ids from catalog
    if not drive_files and existing_catalog:
        drive_files = [
            {"drive_id": x["drive_id"], "original_name": x.get("original_drive_name") or x["filename"]}
            for x in existing_catalog
            if x.get("drive_id")
        ]

    pending_download: List[Dict[str, Any]] = []
    ready_entries: List[Dict[str, Any]] = []

    for df in drive_files:
        fid = df["drive_id"]
        orig = df["original_name"]
        prev = by_drive_id.get(fid) or by_orig_name.get(orig)
        if prev and prev.get("filename") and (MEMES_VIDEO_DIR / prev["filename"]).is_file():
            ready_entries.append(prev)
        else:
            pending_download.append({**df, "existing_entry": prev})

    with _SYNC_LOCK:
        _SYNC_STATE.update({
            "stage": "downloading",
            "total": len(pending_download) + len(ready_entries),
            "skipped": len(ready_entries),
            "downloaded": 0,
            "failed": 0,
            "message": f"Đang tải {len(pending_download)} video meme mới (đã có sẵn {len(ready_entries)})...",
        })

    downloaded_ok: List[Dict[str, Any]] = []
    failed_downloads: List[str] = []

    def _download_and_probe(df: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        prev = df.get("existing_entry")
        target_name = prev["filename"] if (prev and prev.get("filename") and not reclassify_existing) else f"_raw_{df['drive_id']}_{_slugify_stem(df['original_name'])}.mp4"
        dest = MEMES_VIDEO_DIR / target_name
        ok = download_drive_file(df["drive_id"], dest)
        if not ok:
            with _SYNC_LOCK:
                _SYNC_STATE["failed"] += 1
            return None, df["original_name"]
        meta = probe_video_metadata(dest)
        if not meta.get("is_valid"):
            dest.unlink(missing_ok=True)
            with _SYNC_LOCK:
                _SYNC_STATE["failed"] += 1
            return None, df["original_name"]
        with _SYNC_LOCK:
            _SYNC_STATE["downloaded"] += 1
            _SYNC_STATE["message"] = f"Đã tải {_SYNC_STATE['downloaded']}/{len(pending_download)} video meme..."
        return {
            "drive_id": df["drive_id"],
            "original_name": df["original_name"],
            "temp_path": dest,
            "existing_entry": prev,
            **meta,
        }, None

    if pending_download:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            for item, err_name in pool.map(_download_and_probe, pending_download):
                if item:
                    downloaded_ok.append(item)
                elif err_name:
                    failed_downloads.append(err_name)

    # Reuse catalog entries directly when already classified; only call Gemini for truly new files
    reused_from_catalog: List[Dict[str, Any]] = []
    need_ai_classify: List[Dict[str, Any]] = []
    for dl in downloaded_ok:
        prev = dl.get("existing_entry")
        if prev and not reclassify_existing and prev.get("filename"):
            reused_from_catalog.append({
                **prev,
                "duration_sec": dl["duration_sec"] or prev.get("duration_sec", 0.0),
                "width": dl["width"] or prev.get("width", 0),
                "height": dl["height"] or prev.get("height", 0),
                "has_audio": dl["has_audio"],
            })
        else:
            need_ai_classify.append(dl)

    if reclassify_existing:
        for prev in ready_entries:
            need_ai_classify.append({
                "drive_id": prev.get("drive_id"),
                "original_name": prev.get("original_drive_name") or prev.get("filename"),
                "duration_sec": prev.get("duration_sec", 0),
                "has_audio": prev.get("has_audio", True),
                "existing_entry": prev,
            })

    if need_ai_classify:
        with _SYNC_LOCK:
            _SYNC_STATE["stage"] = "classifying"
            _SYNC_STATE["message"] = f"Đang phân tích & đặt tên AI cho {len(need_ai_classify)} meme mới..."
    ai_map = classify_memes_with_gemini(need_ai_classify) if need_ai_classify else {}

    final_catalog: List[Dict[str, Any]] = [] if reclassify_existing else (list(ready_entries) + reused_from_catalog)
    used_ids = {e["id"] for e in final_catalog if e.get("id")}

    def _unique_id(base_id: str) -> str:
        cand = _slugify_stem(base_id)
        if cand not in used_ids:
            used_ids.add(cand)
            return cand
        idx = 2
        while f"{cand}_{idx}" in used_ids:
            idx += 1
        out = f"{cand}_{idx}"
        used_ids.add(out)
        return out

    if reclassify_existing:
        for prev in ready_entries:
            orig = prev.get("original_drive_name") or prev.get("filename")
            cls = ai_map.get(orig) or _heuristic_classify(orig)
            new_id = _unique_id(cls["id"])
            new_filename = f"{new_id}.mp4"
            old_path = MEMES_VIDEO_DIR / prev["filename"]
            new_path = MEMES_VIDEO_DIR / new_filename
            if old_path.exists() and old_path != new_path:
                old_path.replace(new_path)
            final_catalog.append({
                **prev,
                "id": new_id,
                "filename": new_filename,
                "label_vi": cls["label_vi"],
                "emotions": cls["emotions"],
                "context_vi": cls["context_vi"],
                "keywords_vi": cls["keywords_vi"],
                "is_greenscreen": cls["is_greenscreen"],
            })

    for dl in downloaded_ok:
        if dl.get("existing_entry") and not reclassify_existing and dl["existing_entry"].get("filename"):
            continue
        orig = dl["original_name"]
        cls = ai_map.get(orig) or _heuristic_classify(orig)
        new_id = _unique_id(cls["id"])
        new_filename = f"{new_id}.mp4"
        new_path = MEMES_VIDEO_DIR / new_filename
        if dl["temp_path"] != new_path:
            dl["temp_path"].replace(new_path)
        final_catalog.append({
            "id": new_id,
            "filename": new_filename,
            "drive_id": dl["drive_id"],
            "original_drive_name": orig,
            "label_vi": cls["label_vi"],
            "emotions": cls["emotions"],
            "context_vi": cls["context_vi"],
            "keywords_vi": cls["keywords_vi"],
            "duration_sec": dl["duration_sec"],
            "width": dl["width"],
            "height": dl["height"],
            "has_audio": dl["has_audio"],
            "is_greenscreen": cls["is_greenscreen"],
        })

    final_catalog.sort(key=lambda x: x["id"])
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(json.dumps(final_catalog, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "success": True,
        "drive_found": len(drive_files),
        "downloaded": len(downloaded_ok),
        "failed": len(failed_downloads),
        "failed_names": failed_downloads[:20],
        "total_catalog": len(final_catalog),
        "removed_gifs": removed_gifs,
        "catalog_path": str(CATALOG_PATH),
    }
    with _SYNC_LOCK:
        _SYNC_STATE.update({
            "running": False,
            "stage": "done",
            "message": f"Hoàn tất đồng bộ {len(final_catalog)} video meme!",
            "last_result": summary,
        })
    return summary


def start_sync_drive_memes_async(
    folder_id: str = "",
    reclassify_existing: bool = False,
) -> Dict[str, Any]:
    """Start Drive meme sync in a background thread so UI never times out."""
    folder_id = _resolve_meme_folder_id(folder_id)
    with _SYNC_LOCK:
        if _SYNC_STATE.get("running"):
            return {"started": False, "already_running": True, "status": dict(_SYNC_STATE)}
        _SYNC_STATE.update({
            "running": True,
            "stage": "starting",
            "downloaded": 0,
            "failed": 0,
            "message": "Đang khởi chạy đồng bộ Drive...",
        })

    def _runner():
        try:
            sync_drive_memes(folder_id=folder_id, reclassify_existing=reclassify_existing)
        except Exception as exc:
            with _SYNC_LOCK:
                _SYNC_STATE.update({
                    "running": False,
                    "stage": "error",
                    "message": f"Lỗi đồng bộ Drive: {exc}",
                    "last_result": {"success": False, "error": str(exc)},
                })

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return {"started": True, "status": get_sync_status()}


if __name__ == "__main__":
    summary = sync_drive_memes()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
