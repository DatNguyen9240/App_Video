"""Vietnamese Gen Z Transcreation & TTS Localization rules for Reup Studio.

Transforms rigid word-by-word translations into spoken Vietnamese Gen Z commentary
and turns harsh Chinese/English/Vietnamese swearing into funny, TTS-friendly &
platform-safe euphemisms (e.g., "đinh công mệnh nó", "giao phối với mẹ bạn").
"""

from __future__ import annotations

import re
import unicodedata
from typing import Tuple

# Ordered longest/most-specific patterns first
PROFANITY_EUPHEMISM_RULES: Tuple[Tuple[str, str], ...] = (
    # Chinese & Vietnamese explicit mother profanity -> humorous Gen Z phrasing
    (r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm)", "đinh công mệnh nó"),
    (r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm)(?![A-Za-zÀ-ỹ])", "đinh công mệnh nó"),
    (r"(?<![A-Za-zÀ-ỹ])(?:đm|dm)(?![A-Za-zÀ-ỹ])", "giao phối với mẹ bạn"),
    # Casual Chinese/VN expletives -> witty Gen Z equivalents
    (r"(?:他妈的|妈的|特么的|tmd)", "đậu xanh rau má"),
    (r"(?:卧槽|我靠|我去|我草|妈呀)", "ối giồi ôi"),
    (r"(?:傻逼|二逼|脑残|智障|煞笔)", "ngáo cần"),
    (r"(?:牛逼|牛掰|666)", "đỉnh nóc kịch trần"),
    (r"(?:滚蛋|滚开)", "cút xéo đi"),
    # Remaining Vietnamese harsh tokens
    (r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm)(?![A-Za-zÀ-ỹ])", "vãi chưởng"),
    (r"(?<![A-Za-zÀ-ỹ])(?:vl)(?![A-Za-zÀ-ỹ])", "vãi"),
    (r"(?<![A-Za-zÀ-ỹ])(?:đéo|đếch|deo)(?![A-Za-zÀ-ỹ])", "đếch"),
    (r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "củ cải"),
    (r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+cứt|vcđ|vcd)(?![A-Za-zÀ-ỹ])", "vãi cả nồi"),
    # English harsh profanity
    (r"(?<![A-Za-z])(?:motherfucker|fuck\s+you)(?![A-Za-z])", "đinh công mệnh nhà nó"),
    (r"(?<![A-Za-z])(?:what\s+the\s+fuck|wtf)(?![A-Za-z])", "cái quái gì thế này"),
    (r"(?<![A-Za-z])(?:fucking|fuck)(?![A-Za-z])", "vãi chưởng"),
    (r"(?<![A-Za-z])(?:bullshit)(?![A-Za-z])", "xạo ke hết chỗ nói"),
    (r"(?<![A-Za-z])(?:shit)(?![A-Za-z])", "toang rồi"),
)


def localize_text_for_reup_tts(text: str) -> str:
    """Clean and localize Reup subtitle/TTS dialogue for natural Vietnamese Gen Z speech.

    - Converts explicit Chinese/VN/EN swearing into safe, witty Gen Z equivalents.
    - Strips residual CJK characters, stage notes like `(cười)` / `[SFX]`, and URLs.
    - Normalizes shorthand units (`10w` -> `100 nghìn`, `%` -> `phần trăm`) and punctuation.
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""

    # Remove URLs & bracketed stage directions
    cleaned = re.sub(r"https?://\S+|www\.\S+", " ", cleaned)
    cleaned = re.sub(r"\[[^\]]{1,40}\]|\((?:cười|thở dài|tiếng [^\)]*|sfx[^\)]*)\)", " ", cleaned, flags=re.IGNORECASE)

    # Apply profanity / slang euphemism rules (case-insensitive)
    for pattern, repl in PROFANITY_EUPHEMISM_RULES:
        cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)

    # Remove any leftover CJK / Japanese / Korean glyphs so TTS never skips or stutters
    cleaned = re.sub(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", " ", cleaned)

    # Normalize common Chinese/social number & unit shorthands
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

    # Smooth punctuation for spoken breathing
    cleaned = cleaned.replace("...", ", ").replace("…", ", ")
    cleaned = re.sub(r"[\"'`“”‘’*#@~|]+", " ", cleaned)
    cleaned = re.sub(r"\s*([,;:.!?])\s*", r"\1 ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return unicodedata.normalize("NFC", cleaned)


def build_genz_reup_prompt_guidelines(translation_mode: str = "genz_viet") -> str:
    """Return Gen Z Vietnamese Transcreation guidelines to inject into Gemini Reup prompts."""
    mode = (translation_mode or "genz_viet").strip().lower()
    if mode == "literal":
        return (
            "QUY TẮC LỒNG TIẾNG & DỊCH TỰ NHIÊN:\n"
            "- Dịch đúng thông tin gốc nhưng câu từ vẫn phải thuận miệng người Việt, KHÔNG để sót chữ Trung/Anh khó đọc.\n"
            "- Mọi câu chửi thề phải lái âm/nói tránh hài hước để đọc TTS mượt (VD: 'địt con mẹ' -> 'đinh công mệnh nó', 'đm' -> 'giao phối với mẹ bạn')."
        )

    return (
        "TƯ DUY TRANSCREATION & LỒNG TIẾNG GEN Z VIỆT NAM (BẮT BUỘC TUÂN THỦ):\n"
        "1. KHÔNG DỊCH WORD-BY-WORD (SÁT NGHĨA CỨNG NHẮC): Đọc hiểu trọn ý + cảm xúc câu gốc rồi kể/nhả thoại lại đúng kiểu người trẻ Gen Z Việt Nam đang tám chuyện hoặc lồng tiếng video hài/review trên TikTok.\n"
        "2. BẢN ĐỊA HÓA CHỬI THỀ & TỪ NHẠY CẢM (LÁCH TỤC ĐỂ TTS ĐỌC ĐƯỢC MÀ VẪN MẶN):\n"
        "   - Tuyệt đối không giữ nguyên từ thô tục (đm, đmm, địt, lồn, cặc, vkl, f*ck...) vì TTS và nền tảng sẽ chặn.\n"
        "   - Hãy chuyển sang lối lái từ mặn mòi đúng chất Gen Z VN:\n"
        "     • Câu chửi kiểu '操你妈 / 草泥马 / địt con mẹ' -> dịch thành 'đinh công mệnh nó' hoặc 'đan mạch nhà nó'.\n"
        "     • Câu chửi kiểu 'đm / CNM' -> dịch thành 'giao phối với mẹ bạn' hoặc 'đinh công mệnh bạn'.\n"
        "     • '他妈的 / 妈的' -> 'đậu xanh rau má' hoặc 'vãi chưởng'.\n"
        "     • '卧槽 / 我去' -> 'ối giồi ôi', 'u là trời', 'vãi ò', 'xỉu ngang'.\n"
        "     • '牛逼 / 绝了' -> 'đỉnh nóc kịch trần', 'khét lẹt', 'out trình'.\n"
        "     • '傻逼 / 脑残' -> 'ngáo cần', 'não cá vàng', 'ảo ma Canada'.\n"
        "3. XƯNG HÔ & KHẨU NGỮ ĐỜI THƯỜNG: Dùng 'khứa này', 'ông bạn', 'nhỏ kia', 'bà chị', 'đại ca', 'mấy ông' thay cho 'người đàn ông này / anh ta / cô ta'.\n"
        "4. NHỊP ĐỌC KHỚP THỜI LƯỢNG: Ước lượng ~3.2 đến 3.8 từ tiếng Việt cho mỗi giây của [start_ms, end_ms], dùng dấu phẩy/dấu chấm ngắt hơi tự nhiên để giọng TTS không phải tua nhanh."
    )
