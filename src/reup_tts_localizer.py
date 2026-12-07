"""Technical TTS Hygiene & Profile-Aware Localization for Reup Studio.

Removes technical TTS glitches (URLs, `[SFX]`, residual CJK characters, `10w`/`%` shorthands)
for ALL translation modes, and delegates tone-specific prompt instructions & safety fallback
replacements to `reup_translation_profiles` (`data/translation_profiles.json`) — zero hardcode!
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional


def localize_text_for_reup_tts(text: str, translation_mode: str = "genz_viet") -> str:
    """Clean and normalize Reup dialogue for smooth Vietnamese TTS synthesis.

    - Strips URLs, bracketed stage directions (`[SFX]`, `(cười)`), and leftover CJK glyphs.
    - Converts number shorthands (`10w` -> `100 nghìn`, `%` -> `phần trăm`).
    - Applies ONLY the active `translation_mode`'s JSON-configured safety fallback rules
      (never forcing Gen Z slang onto `review_phim`, `dramatic`, `natural`, etc.).
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""

    # 1. Remove URLs & bracketed stage directions
    cleaned = re.sub(r"https?://\S+|www\.\S+", " ", cleaned)
    cleaned = re.sub(
        r"\[[^\]]{1,40}\]|\((?:cười|thở dài|tiếng [^\)]*|sfx[^\)]*)\)",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )

    # 2. Profile-aware safety net loaded from `data/translation_profiles.json`
    try:
        import reup_translation_profiles
        prof = reup_translation_profiles.get_profile(translation_mode)
        if prof.get("enable_safety_fallback", True):
            for rule in prof.get("safety_replacements") or []:
                pat = str(rule.get("pattern") or "").strip()
                repl = str(rule.get("replacement") or "").strip()
                if pat:
                    try:
                        cleaned = re.sub(pat, repl, cleaned, flags=re.IGNORECASE)
                    except re.error:
                        continue
    except Exception:
        pass

    # 3. Strip any leftover CJK / Japanese / Korean glyphs so TTS never skips or stutters
    cleaned = re.sub(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", " ", cleaned)

    # 4. Normalize common numeric/unit shorthands
    def _wan_to_vn(m: re.Match) -> str:
        try:
            num = float(m.group(1).replace(",", "."))
            total = int(round(num * 10000))
            if total >= 1_000_000 and total % 1_000_000 == 0:
                return f"{total // 1_000_000} triệu"
            if total >= 1000 and total % 1000 == 0:
                return f"{total // 1000} nghìn"
            return f"{total:,}".replace(",", " ")
        except Exception:
            return m.group(0)

    cleaned = re.sub(r"(?<!\w)(\d+(?:[.,]\d+)?)\s*[wW万](?!\w)", _wan_to_vn, cleaned)
    cleaned = re.sub(r"\b(\d+(?:[.,]\d+)?)\s*%", r"\1 phần trăm", cleaned)

    # 5. Smooth punctuation & whitespace for spoken breathing
    cleaned = cleaned.replace("...", ", ").replace("…", ", ")
    cleaned = re.sub(r"[\"'`“”‘’*#@~|]+", " ", cleaned)
    cleaned = re.sub(r"\s*([,;:.!?])\s*", r"\1 ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return unicodedata.normalize("NFC", cleaned)


def build_genz_reup_prompt_guidelines(translation_mode: str = "genz_viet") -> str:
    """Return data-driven Transcreation guidelines for the requested `translation_mode`."""
    import reup_translation_profiles
    return reup_translation_profiles.build_prompt_block(translation_mode)


def build_reup_metadata_prompt_guidelines(translation_mode: str = "genz_viet") -> str:
    """Return tone-matched Title, Caption & Hashtag instructions for the active profile."""
    import reup_translation_profiles
    return reup_translation_profiles.build_metadata_prompt_rules(translation_mode)
