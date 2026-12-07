"""On-demand Google Drive Background Video Sync & Tag-based Random Picker.

Syncs `background_manifest.json` from the shared Google Drive folder
(`1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4`) into `data/bg_drive_manifest.json`
and downloads picked clips on demand into `output/tmp_bg/`.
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
TMP_BG_CACHE_DIR = BASE_DIR / "output" / "tmp_bg"
BG_MANIFEST_PATH = BASE_DIR / "data" / "bg_drive_manifest.json"
DEFAULT_BG_DRIVE_FOLDER_ID = "1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4"
DEFAULT_BG_MANIFEST_FILE_ID = "1elWVC4XFBNP2f766_BirOoyxAZQsqZOg"
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi")

# 13 Real categories present in Drive Background_Library + background_manifest.json
BG_CATEGORY_LABELS: Dict[str, str] = {
    "gameplay_minecraft": "🎮 Minecraft Parkour (Random)",
    "gameplay_gta5": "🚗 GTA 5 Mega Ramp (Random)",
    "gameplay_subway": "🏃 Subway Surfers (Random)",
    "split_gameplay": "🔥 Split 2 Màn Hình Gameplay / ASMR",
    "satisfying": "🧼 Satisfying / Cắt Xà Phòng ASMR",
    "city": "🌆 Đô Thị / Đường Phố / Tàu Điện",
    "forest": "🌲 Rừng Núi / Thiên Nhiên Chill",
    "cooking": "🍨 Ẩm Thực / Làm Kem / Đồ Ngọt",
    "abstract": "🎡 Sắc Màu / Giải Trí / Lễ Hội",
    "aerial": "✈️ Flycam / Toàn Cảnh Từ Trên Cao",
    "ocean": "🌊 Biển / Sóng Nước / Hồ Bơi",
    "clouds": "🌅 Hoàng Hôn / Bầu Trời / Mây",
    "coffee": "☕ Góc Làm Việc / Bàn Phím / Chill",
}

# Map legacy or shorthand UI keys cleanly onto the 13 real Drive categories
CATEGORY_ALIASES: Dict[str, str] = {
    "minecraft": "gameplay_minecraft",
    "mc": "gameplay_minecraft",
    "parkour": "gameplay_minecraft",
    "gta5": "gameplay_gta5",
    "gta": "gameplay_gta5",
    "subway": "gameplay_subway",
    "subway_surfers": "gameplay_subway",
    "split": "split_gameplay",
    "split_screen": "split_gameplay",
    "asmr": "satisfying",
    "soap": "satisfying",
    "kinetic_sand": "satisfying",
    "hypnotic": "satisfying",
    "spiral": "satisfying",
    "puzzle": "satisfying",
    "kaleidoscope": "satisfying",
    "food": "cooking",
    "gameplay": "random_gameplay",
    "video": "random_gameplay",
    "wireframe": "random_gameplay",
    "wireframe_grid": "random_gameplay",
    "threads_split_meme": "random_gameplay",
    "infinity": "random_gameplay",
    "infinity_neon": "random_gameplay",
    "infinity_dark": "random_gameplay",
    "infinity_gold": "random_gameplay",
    "gradient_cyber": "city",
    "gradient_lofi": "forest",
    "cyber": "city",
    "lofi": "coffee",
}

CATEGORY_KEYWORDS: Dict[str, tuple[str, ...]] = {
    "gameplay_minecraft": ("minecraft", "parkour"),
    "gameplay_gta5": ("gta5", "gta", "megaramp"),
    "gameplay_subway": ("subway_surfers", "subway"),
    "split_gameplay": ("bg_split_", "split"),
    "satisfying": ("satisfying", "soap", "asmr", "bubbles", "snail"),
    "city": ("bg_city_", "city", "nyc", "highway", "underground"),
    "forest": ("bg_forest_", "forest", "lake", "trees", "flowers", "woods"),
    "cooking": ("bg_cooking_", "cooking", "ice-cream", "berries"),
    "abstract": ("bg_abstract_", "abstract", "carousel", "concert", "pinwheel"),
    "aerial": ("bg_aerial_", "aerial", "airplane", "mexico"),
    "ocean": ("bg_ocean_", "ocean", "waves", "pool"),
    "clouds": ("bg_clouds_", "clouds", "palm-trees", "sunset"),
    "coffee": ("bg_coffee_", "coffee", "macbook", "keyboard"),
    # Backward-compatible keyword fallback for tests querying "kinetic_sand" directly
    "kinetic_sand": ("kinetic_sand", "sand", "soap", "satisfying"),
}


def list_drive_bg_files(folder_id: str = DEFAULT_BG_DRIVE_FOLDER_ID) -> List[Dict[str, str]]:
    """List video files in the public Google Drive backgrounds folder."""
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


def _infer_bg_category(filename: str) -> str:
    low = (filename or "").lower()
    if "minecraft" in low and "split" not in low:
        return "gameplay_minecraft"
    if "gta" in low and "split" not in low:
        return "gameplay_gta5"
    if "subway_surfer" in low and "split" not in low:
        return "gameplay_subway"
    if low.startswith("bg_split_") or "_split_" in low:
        return "split_gameplay"
    if low.startswith("bg_satisfying_") or "soap" in low or "asmr" in low:
        return "satisfying"
    for cat in ("city", "forest", "cooking", "abstract", "aerial", "ocean", "clouds", "coffee"):
        if low.startswith(f"bg_{cat}_") or f"_{cat}_" in low:
            return cat
    return "satisfying"


def _download_json_from_drive(file_id: str) -> Optional[Dict[str, Any]]:
    try:
        url = f"https://drive.google.com/uc?export=download&id={urllib.parse.quote(file_id)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="ignore")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def sync_bg_manifest(
    folder_id: str = "",
    manifest_path: Path = BG_MANIFEST_PATH,
) -> Dict[str, Any]:
    """Sync `background_manifest.json` + live folder scan into `data/bg_drive_manifest.json`."""
    fid = _resolve_bg_folder_id(folder_id)
    live_files: List[Dict[str, str]] = []
    try:
        live_files = list_drive_bg_files(fid)
    except Exception:
        live_files = []

    use_default_manifest = (
        fid == DEFAULT_BG_DRIVE_FOLDER_ID
        and (
            not live_files
            or any(str(lf.get("name") or "").lower().startswith("bg_") for lf in live_files)
        )
    )
    remote_manifest = _download_json_from_drive(DEFAULT_BG_MANIFEST_FILE_ID) if use_default_manifest else None
    items: List[Dict[str, Any]] = []
    files: List[Dict[str, str]] = []
    by_filename: Dict[str, Dict[str, Any]] = {}

    if isinstance(remote_manifest, dict) and isinstance(remote_manifest.get("items"), list):
        for raw_it in remote_manifest["items"]:
            if not isinstance(raw_it, dict):
                continue
            fname = str(raw_it.get("filename") or "").strip()
            if not fname:
                continue
            cat = str(raw_it.get("category") or _infer_bg_category(fname)).strip()
            drive_id = str(raw_it.get("drive_file_id") or "").strip()
            item = {
                **raw_it,
                "filename": fname,
                "category": cat,
                "drive_file_id": drive_id,
                "tags": [str(t).strip() for t in (raw_it.get("tags") or []) if str(t).strip()],
            }
            items.append(item)
            by_filename[fname.lower()] = item
            if drive_id:
                files.append({"drive_id": drive_id, "name": fname})

    for lf in live_files:
        fname = str(lf.get("name") or "").strip()
        did = str(lf.get("drive_id") or "").strip()
        if not fname:
            continue
        if fname.lower() not in by_filename:
            cat = _infer_bg_category(fname)
            item = {
                "id": f"bg-live-{len(items) + 1:03d}",
                "filename": fname,
                "name": Path(fname).stem.replace("_", " ").replace("-", " "),
                "category": cat,
                "drive_file_id": did,
                "tags": [cat],
            }
            items.append(item)
            by_filename[fname.lower()] = item
        if did and not any(f["name"].lower() == fname.lower() for f in files):
            files.append({"drive_id": did, "name": fname})

    payload = {
        "folder_id": fid,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "items": items,
        "files": files or [{"drive_id": it.get("drive_file_id", ""), "name": it["filename"]} for it in items],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(manifest_path)
    return payload


def load_bg_manifest(
    auto_sync: bool = False,
    manifest_path: Path = BG_MANIFEST_PATH,
) -> Dict[str, Any]:
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (isinstance(data.get("items"), list) or isinstance(data.get("files"), list)):
                if not data.get("items") and data.get("files"):
                    data["items"] = [
                        {
                            "filename": f["name"],
                            "drive_file_id": f.get("drive_id", ""),
                            "category": _infer_bg_category(f["name"]),
                            "tags": [_infer_bg_category(f["name"])],
                        }
                        for f in data["files"]
                        if isinstance(f, dict) and f.get("name")
                    ]
                return data
        except Exception:
            pass
    if auto_sync and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            return sync_bg_manifest(manifest_path=manifest_path)
        except Exception:
            pass
    return {"folder_id": DEFAULT_BG_DRIVE_FOLDER_ID, "updated_at": None, "count": 0, "items": [], "files": []}


def get_bg_catalog(manifest_path: Path = BG_MANIFEST_PATH) -> Dict[str, Any]:
    """Return UI background categories synchronized strictly with Drive manifest (zero fake options)."""
    manifest = load_bg_manifest(auto_sync=True, manifest_path=manifest_path)
    items = list(manifest.get("items") or [])
    by_cat: Dict[str, int] = {}
    for it in items:
        cat = str(it.get("category") or _infer_bg_category(it.get("filename", ""))).strip()
        by_cat[cat] = by_cat.get(cat, 0) + 1

    total = len(items)
    gp_count = sum(by_cat.get(c, 0) for c in ("gameplay_minecraft", "gameplay_gta5", "gameplay_subway", "split_gameplay"))
    options: List[Dict[str, Any]] = [
        {"id": "auto", "name": "🤖 Tự Động Khớp Chủ Đề (AI Smart Matching)", "count": total},
        {"id": "random_gameplay", "name": f"🎲 Ngẫu Nhiên Kho Gameplay ({gp_count} video: Minecraft / GTA5 / Subway / Split)", "count": gp_count},
        {"id": "random_all", "name": f"🎲 Ngẫu Nhiên Toàn Bộ Kho Background Drive ({total} video)", "count": total},
    ]

    categories: List[Dict[str, Any]] = []
    ordered = list(BG_CATEGORY_LABELS.keys()) + sorted(c for c in by_cat if c not in BG_CATEGORY_LABELS)
    for cat in ordered:
        cnt = by_cat.get(cat, 0)
        if cnt <= 0:
            continue
        lbl = BG_CATEGORY_LABELS.get(cat, f"🎬 {cat}")
        categories.append({"id": cat, "name": f"{lbl} ({cnt} video)", "count": cnt})
        options.append({"id": cat, "name": f"{lbl} ({cnt} video)", "count": cnt})

    # If manifest hasn't been synced yet in an offline test environment, expose default real Drive tags
    if total == 0:
        for cat, lbl in BG_CATEGORY_LABELS.items():
            options.append({"id": cat, "name": lbl, "count": 0})
            categories.append({"id": cat, "name": lbl, "count": 0})

    return {
        "options": options,
        "categories": categories,
        "total": total,
        "updated_at": manifest.get("updated_at"),
    }


def pick_smart_bg_category(text_hint: str = "", manifest_path: Path = BG_MANIFEST_PATH) -> str:
    """Pick the most fitting real Drive category from story topic/content."""
    txt = (text_hint or "").lower()
    if any(k in txt for k in ("cà phê", "cafe", "làm việc", "văn phòng", "deadline", "công sở", "laptop")):
        return "coffee"
    if any(k in txt for k in ("nấu ăn", "ăn uống", "ẩm thực", "quán", "món", "trà sữa", "kem", "bánh")):
        return "cooking"
    if any(k in txt for k in ("biển", "du lịch", "bơi", "đảo", "nghỉ dưỡng", "mùa hè")):
        return "ocean"
    if any(k in txt for k in ("rừng", "thiên nhiên", "chữa lành", "yên bình", "tâm sự", "buồn", "mẹ", "gia đình")):
        return "forest"
    if any(k in txt for k in ("thành phố", "đô thị", "xe", "tàu", "đường", "giao thông", "sài gòn", "hà nội")):
        return "city"
    if any(k in txt for k in ("bay", "máy bay", "toàn cảnh", "quốc tế", "thế giới")):
        return "aerial"
    if any(k in txt for k in ("thư giãn", "ngủ ngon", "nhẹ nhàng", "xà phòng")):
        return "satisfying"
    return "random_gameplay"


def _normalize_category_key(mode_or_category: str) -> str:
    key = (mode_or_category or "random_gameplay").strip().lower()
    if key in ("random", "auto", "random_all"):
        return "random_all"
    if key in ("random_gameplay",):
        return "random_gameplay"
    return CATEGORY_ALIASES.get(key, key)


def fetch_background_from_drive(
    mode_or_category: str = "random",
    folder_id: str = "",
    cache_dir: Path = TMP_BG_CACHE_DIR,
    exclude_names: Optional[List[str]] = None,
) -> Optional[str]:
    """Pick a RANDOM background clip matching the category/tag from the full Drive catalog,
    reusing `output/tmp_bg/` if that randomly picked clip is already cached or downloading on-demand."""
    folder_id = _resolve_bg_folder_id(folder_id)
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_key = (mode_or_category or "random").strip().lower()
    norm_key = _normalize_category_key(raw_key)

    # 1. Build candidate pool from synced manifest first; fall back to live folder listing when empty
    pool: List[Dict[str, Any]] = []
    manifest = load_bg_manifest(auto_sync=False)
    for it in manifest.get("items") or []:
        did = str(it.get("drive_file_id") or "").strip()
        fname = str(it.get("filename") or "").strip()
        if fname and did:
            pool.append({
                "drive_id": did,
                "filename": fname,
                "category": str(it.get("category") or _infer_bg_category(fname)).strip(),
                "tags": [str(t).lower() for t in (it.get("tags") or [])],
            })
    if not pool:
        try:
            for lf in list_drive_bg_files(folder_id):
                pool.append({
                    "drive_id": lf["drive_id"],
                    "filename": lf["name"],
                    "category": _infer_bg_category(lf["name"]),
                    "tags": [_infer_bg_category(lf["name"])],
                })
        except Exception:
            pool = []

    if pool:
        if norm_key == "random_all":
            candidates = list(pool)
        elif norm_key == "random_gameplay":
            gp_cats = {"gameplay_minecraft", "gameplay_gta5", "gameplay_subway", "split_gameplay"}
            candidates = [c for c in pool if c["category"] in gp_cats or any(k in c["filename"].lower() for k in ("minecraft", "gta", "subway", "split"))]
        else:
            candidates = [c for c in pool if c["category"] in (norm_key, raw_key)]
            if not candidates:
                kws = CATEGORY_KEYWORDS.get(raw_key) or CATEGORY_KEYWORDS.get(norm_key) or (norm_key, raw_key)
                candidates = [
                    c for c in pool
                    if any(kw in c["filename"].lower() for kw in kws)
                    or any(kw in t for t in (c.get("tags") or []) for kw in kws)
                ]
        if not candidates:
            candidates = list(pool)

        excluded = {str(n).lower() for n in (exclude_names or [])}
        non_excluded = [c for c in candidates if c["filename"].lower() not in excluded]
        if non_excluded:
            candidates = non_excluded

        # Randomize across ALL clips matching the Tag so we never get stuck returning the same single cached file
        picked = random.choice(candidates)
        dest = cache_dir / picked["filename"]
        if dest.is_file() and dest.stat().st_size > 10000:
            return str(dest)
        if _download_drive_bg_file(picked["drive_id"], dest):
            return str(dest)

    # 2. Offline fallback to any matching cached file in cache_dir
    cached = [p for p in cache_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS and p.stat().st_size > 10000]
    if cached:
        kws = CATEGORY_KEYWORDS.get(norm_key, CATEGORY_KEYWORDS.get(raw_key, ()))
        if kws and norm_key not in ("random_all", "random_gameplay"):
            matched_cached = [p for p in cached if any(kw in p.name.lower() for kw in kws)]
            if matched_cached:
                return str(random.choice(matched_cached))
        return str(random.choice(cached))

    return None
