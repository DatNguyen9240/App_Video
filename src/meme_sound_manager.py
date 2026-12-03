"""Unified Meme + Audio Registry shared by Threads Studio and Reup Studio.

Supports:
1. Video memes with native audio in `assets/memes_video/*.mp4` (preferred when present).
2. Animated GIF/WebP/PNG memes in `assets/memes/` paired automatically with
   matching sound effects in `assets/sfx/*.mp3`.
"""

from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Dict, List, Optional, Set

BASE_DIR = Path(__file__).resolve().parents[1]
MEMES_DIR = BASE_DIR / "assets" / "memes"
MEMES_VIDEO_DIR = BASE_DIR / "assets" / "memes_video"
SFX_DIR = BASE_DIR / "assets" / "sfx"

# Map meme stem -> best matching SFX filename stem when names differ slightly
_MEME_TO_SFX_ALIASES: Dict[str, str] = {
    "do_mixi": "do_mixi_cay_the_nho",
    "pewpew": "pewpew_qua_chuan_luon",
    "sad_violin": "oh_no",
    "awkward": "huh",
    "facepalm": "bruh",
    "bo_may_ban": "boom",
    "dancing_cat": "laugh",
    "applause": "pewpew_cuoi",
}

_EMOTION_MEME_KEYWORDS: Dict[str, List[str]] = {
    "shock": ["shock", "bat_ngo", "boom", "oh_no", "emotional_damage", "fbi"],
    "funny": ["laugh", "bruh", "clown", "do_mixi", "pewpew", "dancing_cat"],
    "dramatic": ["coffin_dance", "gta_wasted", "boom", "emotional_damage", "fbi"],
    "confused": ["huh", "math", "awkward", "facepalm"],
    "sad": ["sad_violin", "oh_no", "cuu_toi_voi"],
    "roast": ["emotional_damage", "clown", "do_mixi", "bonk", "bruh"],
}


def _find_matching_sfx(stem: str) -> Optional[str]:
    if not SFX_DIR.is_dir():
        return None
    low = stem.lower()
    candidates = [low]
    if low in _MEME_TO_SFX_ALIASES:
        candidates.append(_MEME_TO_SFX_ALIASES[low])

    sfx_files = sorted(f for f in SFX_DIR.iterdir() if f.is_file() and f.suffix.lower() in (".mp3", ".wav", ".m4a"))
    for cand in candidates:
        for sf in sfx_files:
            if sf.stem.lower() == cand:
                return str(sf)
    for sf in sfx_files:
        if low in sf.stem.lower() or sf.stem.lower() in low:
            return str(sf)
    return None


def list_memes_with_audio(
    *,
    memes_dir: Optional[Path] = None,
    memes_video_dir: Optional[Path] = None,
    sfx_dir: Optional[Path] = None,
) -> List[Dict]:
    """Return catalog of available memes with resolved visual + audio paths."""
    m_dir = memes_dir or MEMES_DIR
    mv_dir = memes_video_dir or MEMES_VIDEO_DIR
    s_dir = sfx_dir or SFX_DIR
    items: List[Dict] = []

    if mv_dir.is_dir():
        for f in sorted(mv_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv"):
                items.append({
                    "id": f.stem,
                    "filename": f.name,
                    "visual_path": str(f),
                    "audio_path": str(f),
                    "is_video": True,
                    "has_audio": True,
                    "source": "memes_video",
                })

    if m_dir.is_dir():
        # Prefer .gif over .png when both share a stem
        by_stem: Dict[str, Path] = {}
        for f in sorted(m_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() not in (".gif", ".webp", ".png", ".jpg"):
                continue
            prev = by_stem.get(f.stem)
            if prev is None or (prev.suffix.lower() != ".gif" and f.suffix.lower() == ".gif"):
                by_stem[f.stem] = f

        for stem, f in sorted(by_stem.items()):
            if sfx_dir is not None:
                # Support custom sfx_dir in tests
                sfx_path = None
                if s_dir.is_dir():
                    for sf in sorted(s_dir.iterdir()):
                        if sf.is_file() and sf.stem.lower() == stem.lower():
                            sfx_path = str(sf)
                            break
            else:
                sfx_path = _find_matching_sfx(stem)

            items.append({
                "id": stem,
                "filename": f.name,
                "visual_path": str(f),
                "audio_path": sfx_path,
                "is_video": False,
                "has_audio": bool(sfx_path),
                "source": "memes_gif_sfx",
            })
    return items


def resolve_meme_entry(
    meme_name_or_path: str,
    *,
    memes_dir: Optional[Path] = None,
    memes_video_dir: Optional[Path] = None,
    sfx_dir: Optional[Path] = None,
) -> Optional[Dict]:
    """Resolve a filename, stem, or path into a meme+audio descriptor."""
    target = (meme_name_or_path or "").strip()
    if not target:
        return None
    if os.path.isfile(target):
        p = Path(target)
        is_vid = p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")
        audio_p = str(p) if is_vid else _find_matching_sfx(p.stem)
        return {
            "id": p.stem,
            "filename": p.name,
            "visual_path": str(p),
            "audio_path": audio_p,
            "is_video": is_vid,
            "has_audio": bool(audio_p),
            "source": "direct",
        }

    catalog = list_memes_with_audio(memes_dir=memes_dir, memes_video_dir=memes_video_dir, sfx_dir=sfx_dir)
    low = target.lower()
    for item in catalog:
        if item["filename"].lower() == low or item["id"].lower() == low:
            return item
    return None


def pick_meme_with_audio(
    emotion: str = "funny",
    keywords: str = "",
    used_ids: Optional[Set[str]] = None,
    *,
    require_audio: bool = True,
) -> Optional[Dict]:
    """Pick the best matching meme (preferring unused items with audio)."""
    catalog = list_memes_with_audio()
    if not catalog:
        return None
    if require_audio:
        with_audio = [m for m in catalog if m.get("has_audio")]
        if with_audio:
            catalog = with_audio

    used = used_ids or set()
    unused = [m for m in catalog if m["id"] not in used]
    pool = unused or catalog

    hint = f"{emotion} {keywords}".lower()
    emo_keys = _EMOTION_MEME_KEYWORDS.get((emotion or "").lower(), [])
    scored: List[tuple[int, Dict]] = []
    for item in pool:
        score = 1 if item.get("is_video") else 0
        iid = item["id"].lower()
        for kw in emo_keys:
            if kw in iid:
                score += 3
        for tok in hint.split():
            if len(tok) >= 3 and tok in iid:
                score += 2
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score = scored[0][0]
    top_candidates = [item for sc, item in scored if sc == top_score]
    return random.choice(top_candidates)

