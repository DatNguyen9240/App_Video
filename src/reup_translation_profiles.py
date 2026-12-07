"""Data-driven Multi-Tone Transcreation & Metadata Profiles for Reup Studio.

Stores editable per-tone rules in `data/translation_profiles.json` so users can customize
prompt instructions, profanity/safety replacements, and title/hashtag styles without
hardcoding Gen Z slang onto non-GenZ tones (review_phim, dramatic, natural, etc.).
"""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PROFILES_PATH = BASE_DIR / "data" / "translation_profiles.json"

_PROFILES_LOCK = threading.Lock()

MODE_ALIASES: Dict[str, str] = {
    "literal": "natural",
    "serious": "dramatic",
}


def _build_seed_profiles() -> Dict[str, Dict[str, Any]]:
    """Seed configuration written to `data/translation_profiles.json` on first load."""
    return {
        "genz_viet": {
            "id": "genz_viet",
            "label": "🔥 Gen Z Việt Nam (Thoát ý, lách tục mượt)",
            "persona": (
                "Bạn là biên tập viên Gen Z Việt Nam chuyên lồng tiếng & bình luận video TikTok/Reels/Shorts. "
                "Đọc hiểu trọn ý + sắc thái cảm xúc câu gốc rồi diễn đạt lại hoàn toàn tự nhiên theo khẩu ngữ Gen Z Việt Nam "
                "(kiểu mấy đứa bạn đang ngồi hóng drama, cà khịa duyên hoặc review cuốn)."
            ),
            "rhythm_rules": (
                "- KHÔNG DỊCH SÁT NGHĨA WORD-BY-WORD: ưu tiên thoát ý, tự nhiên, câu gãy gọn 8–20 từ để TTS đọc có nhịp.\n"
                "- Xưng hô linh hoạt đúng ngữ cảnh video (mấy bà, anh em, nhỏ này, thanh niên này, ông chú, bà cô).\n"
                "- Đọc thành tiếng phải xuôi tai ngay lần đầu, tránh từ Hán-Việt nặng nề hoặc câu dài lê thê."
            ),
            "profanity_policy": (
                "TƯ DUY LÁCH TỤC HÀI HƯỚC CHO TTS: Khi bản gốc chửi thề hoặc dùng từ nhạy cảm, hãy bản địa hóa sáng tạo sang cụm "
                "nói tránh vừa giữ đúng độ cay/cà khịa vừa an toàn phát âm TTS (ví dụ kiểu 'địt con mẹ' -> 'đinh công mệnh nó', "
                "'đm' -> 'giao phối với mẹ bạn', '卧槽' -> 'ối giồi ôi', '他妈的' -> 'đậu xanh rau má')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề in hoa ngắn gọn 5–10 từ đánh thẳng hook tò mò hoặc pha quay xe kiểu Gen Z (TUYỆT ĐỐI viết bằng tiếng Việt có dấu "
                "sắc nét, không để nguyên tiếng Trung); Caption 1–2 câu mở tương tác rủ người xem bình luận; kèm 5–8 hashtag tiếng Việt xu hướng + đúng ngách."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm)", "replacement": "đinh công mệnh nó"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm)(?![A-Za-zÀ-ỹ])", "replacement": "đinh công mệnh nó"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "giao phối với mẹ bạn"},
                {"pattern": r"(?:他妈的|妈的|特么的|tmd)", "replacement": "đậu xanh rau má"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀)", "replacement": "ối giồi ôi"},
                {"pattern": r"(?:傻逼|二逼|脑残|智障|煞笔)", "replacement": "ngáo cần"},
                {"pattern": r"(?:牛逼|牛掰|666)", "replacement": "đỉnh nóc kịch trần"},
                {"pattern": r"(?:滚蛋|滚开)", "replacement": "cút xéo đi"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm)(?![A-Za-zÀ-ỹ])", "replacement": "vãi chưởng"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vl)(?![A-Za-zÀ-ỹ])", "replacement": "vãi"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "củ cải"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+cứt|vcđ|vcd)(?![A-Za-zÀ-ỹ])", "replacement": "vãi cả nồi"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you)(?![A-Za-z])", "replacement": "đinh công mệnh nhà nó"},
                {"pattern": r"(?<![A-Za-z])(?:what\s+the\s+fuck|wtf)(?![A-Za-z])", "replacement": "cái quái gì thế này"},
                {"pattern": r"(?<![A-Za-z])(?:fucking|fuck)(?![A-Za-z])", "replacement": "vãi chưởng"},
                {"pattern": r"(?<![A-Za-z])(?:bullshit)(?![A-Za-z])", "replacement": "xạo ke hết chỗ nói"},
                {"pattern": r"(?<![A-Za-z])(?:shit)(?![A-Za-z])", "replacement": "toang rồi"},
            ],
        },
        "review_phim": {
            "id": "review_phim",
            "label": "🎬 Review Phim (Mạch lạc, điện ảnh)",
            "persona": (
                "Bạn là người dẫn truyện Review Phim chuyên nghiệp. Kể lại mạch diễn biến chặt chẽ, truyền cảm và lôi cuốn, "
                "giữ chuẩn tên nhân vật, bối cảnh và động cơ tâm lý trong phim."
            ),
            "rhythm_rules": (
                "- Dùng các từ nối cảnh tự nhiên ('Không ngờ rằng...', 'Ngay khoảnh khắc đó...', 'Hóa ra phía sau lại là...').\n"
                "- KHÔNG chèn teencode hay từ lóng mạng lạc quẻ; giữ văn phong tóm tắt phim sắc nét, rõ ràng."
            ),
            "profanity_policy": (
                "Khi nhân vật văng tục, dịch đúng sắc thái điện ảnh gắt nhưng sạch và đọc mượt TTS "
                "(ví dụ: 'tên khốn đó', 'chết tiệt', 'đồ điên', 'đừng hòng')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề in hoa ngắn kiểu tóm tắt phim gay cấn (có thể gắn P1/P2 nếu hợp ngữ cảnh); Caption tóm gọn tình huống mở đầu "
                "khơi tò mò cái kết; kèm hashtag `#reviewphim #tomtatphim #phimhay` + thể loại phim."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm)", "replacement": "tên khốn kiếp"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm|đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "chết tiệt"},
                {"pattern": r"(?:他妈的|妈的|特么的|tmd)", "replacement": "khốn kiếp"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀)", "replacement": "trời ơi"},
                {"pattern": r"(?:傻逼|二逼|脑残|智障|煞笔)", "replacement": "đồ ngốc"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm|vl)(?![A-Za-zÀ-ỹ])", "replacement": "kinh khủng"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "vô liêm sỉ"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you|fucking|fuck)(?![A-Za-z])", "replacement": "chết tiệt"},
                {"pattern": r"(?<![A-Za-z])(?:what\s+the\s+fuck|wtf)(?![A-Za-z])", "replacement": "chuyện quái gì vậy"},
                {"pattern": r"(?<![A-Za-z])(?:bullshit|shit)(?![A-Za-z])", "replacement": "rác rưởi"},
            ],
        },
        "viral": {
            "id": "viral",
            "label": "⚡ Viral VN (Hook mạnh 3 giây đầu)",
            "persona": (
                "Bạn là đạo diễn nội dung ngắn triệu view trên TikTok/Reels/Threads Việt Nam. Biến mọi đoạn thoại thành nhịp kể "
                "dồn dập, giữ chân người xem ngay từ 3 giây đầu."
            ),
            "rhythm_rules": (
                "- Câu mở đầu (0–3s) phải tạo câu hỏi hoặc tình huống bất ngờ ngay lập tức.\n"
                "- Câu ngắn gọn 6–15 từ, nhấn mạnh điểm quay xe (plot twist), bỏ hoàn toàn chữ thừa."
            ),
            "profanity_policy": (
                "Chuyển câu chửi/cảm thán nặng sang biểu cảm sốc sắc bén đúng chất creator ('ảo thật đấy', 'cạn lời luôn', 'tới công chuyện rồi')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề in hoa cực ngắn (dưới 8 từ) đánh thẳng vào chi tiết gây sốc; Caption đặt 1 câu hỏi kích thích tranh luận; "
                "kèm 5–7 hashtag `#xuhuong #viral #shorts` + từ khóa ngách."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm)", "replacement": "tới công chuyện rồi"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm|đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "cạn lời luôn"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀|他妈的|妈的|tmd)", "replacement": "ảo thật đấy"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm|vl)(?![A-Za-zÀ-ỹ])", "replacement": "quá đỉnh"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "toang thật"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you|fucking|fuck|wtf|shit)(?![A-Za-z])", "replacement": "không thể tin nổi"},
            ],
        },
        "funny": {
            "id": "funny",
            "label": "😂 Hài Hước / Cà Khịa",
            "persona": (
                "Bạn là bình luận viên hài hước chuyên cà khịa duyên dáng. Giữ nguyên nội dung sự việc nhưng thêm mảng miếng "
                "tung hứng đúng nhịp gây cười."
            ),
            "rhythm_rules": (
                "- Giữ nhịp punchline gọn lỏn ở cuối câu.\n"
                "- Tự nhiên, dí dỏm, đọc qua TTS nghe giống người kể chuyện vui."
            ),
            "profanity_policy": (
                "Chuyển câu chửi sang cách nói giảm mỉa mai hài hước ('xin vĩnh biệt cụ', 'thôi xong phim', 'bất lực toàn tập')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề in hoa tạo tiếng cười ngay khi lướt qua; Caption tung hứng hài hước; kèm `#haihuoc #giaitri #funny` + chủ đề."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm)", "replacement": "xin vĩnh biệt cụ"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm|đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "thôi xong phim"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀|他妈的|妈的|tmd)", "replacement": "bất lực toàn tập"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm|vl)(?![A-Za-zÀ-ỹ])", "replacement": "hết cứu rồi"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "hú hồn"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you|fucking|fuck|wtf|shit)(?![A-Za-z])", "replacement": "thôi toang rồi"},
            ],
        },
        "dramatic": {
            "id": "dramatic",
            "label": "🎭 Kịch Tính / Tư Liệu",
            "persona": (
                "Bạn là người thuyết minh phim tài liệu, khám phá thế giới động vật hoặc sự kiện sinh tồn đầy kịch tính."
            ),
            "rhythm_rules": (
                "- Nhấn nhá hồi hộp, câu văn trang trọng và giàu hình ảnh, bám sát hoàn toàn diễn biến thật trên khung hình.\n"
                "- TUYỆT ĐỐI không dùng teencode hay từ đùa cợt."
            ),
            "profanity_policy": (
                "Chuyển các từ mạnh sang văn phong nghiêm trọng chuẩn mực ('không thể tin nổi', 'nguy hiểm tột độ', 'thật tàn khốc')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề in hoa chuẩn phim tài liệu / khám phá gây tò mò mạnh; Caption ngắn nêu bối cảnh cao trào; kèm `#khampha #suthat #thegioidongvat` hoặc chủ đề."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm|他妈的|妈的|tmd)", "replacement": "nguy hiểm tột độ"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm|đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "không thể tin nổi"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀)", "replacement": "thật kinh ngạc"},
                {"pattern": r"(?:傻逼|二逼|脑残|智障|煞笔)", "replacement": "thiếu suy nghĩ"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm|vl|vãi\s+cứt|vcđ|vcd)(?![A-Za-zÀ-ỹ])", "replacement": "vô cùng dữ dội"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "thật tàn khốc"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you|fucking|fuck|wtf|bullshit|shit)(?![A-Za-z])", "replacement": "vô cùng nghiêm trọng"},
            ],
        },
        "natural": {
            "id": "natural",
            "label": "💬 Tự Nhiên / Đời Thường",
            "persona": (
                "Bạn là dịch giả bản ngữ tiếng Việt. Dịch sát ý nhất với lời gốc nhưng câu chữ mềm mại, dễ nghe như người Việt nói chuyện hằng ngày."
            ),
            "rhythm_rules": (
                "- Bảo toàn 100% thông tin gốc, không bịa thêm chi tiết.\n"
                "- Câu nói gọn tự nhiên, phát âm TTS rõ ràng từng chữ."
            ),
            "profanity_policy": (
                "Làm mềm các từ chửi thề sang khẩu ngữ văn minh ('trời đất ơi', 'bực mình thật', 'vô lý hết sức')."
            ),
            "title_hashtag_guide": (
                "Tiêu đề tiếng Việt ngắn gọn phản ánh đúng nội dung video; Caption tóm tắt ngắn; kèm 5–6 hashtag đúng chủ đề."
            ),
            "enable_safety_fallback": True,
            "safety_replacements": [
                {"pattern": r"(?:操你妈|肏你妈|草泥马|艹你妈|cnm|他妈的|妈的|tmd)", "replacement": "quá đáng thật"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:địt\s+con\s+mẹ|địt\s+mẹ|đụ\s+má|đụ\s+mẹ|đkm|đcm|đmm|cmm|đm|dm)(?![A-Za-zÀ-ỹ])", "replacement": "trời đất ơi"},
                {"pattern": r"(?:卧槽|我靠|我去|我草|妈呀)", "replacement": "trời ơi"},
                {"pattern": r"(?:傻逼|二逼|脑残|智障|煞笔)", "replacement": "khó hiểu thật"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:vãi\s+lồn|vãi\s+loz|vãi\s+lol|vkl|vcl|clm|vclm|vl)(?![A-Za-zÀ-ỹ])", "replacement": "thật luôn"},
                {"pattern": r"(?<![A-Za-zÀ-ỹ])(?:cặc|buồi|lồn|lìn|địt|đụ)(?![A-Za-zÀ-ỹ])", "replacement": "bực mình thật"},
                {"pattern": r"(?<![A-Za-z])(?:motherfucker|fuck\s+you|fucking|fuck|wtf|bullshit|shit)(?![A-Za-z])", "replacement": "vô lý hết sức"},
            ],
        },
    }


def _resolve_profiles_path(path: Optional[str | Path] = None) -> Path:
    if path:
        return Path(path)
    env_p = os.environ.get("REUP_TRANSLATION_PROFILES_PATH", "").strip()
    if env_p:
        return Path(env_p)
    return DEFAULT_PROFILES_PATH


def normalize_mode_key(translation_mode: str) -> str:
    key = (translation_mode or "genz_viet").strip().lower()
    return MODE_ALIASES.get(key, key)


def load_translation_profiles(path: Optional[str | Path] = None) -> Dict[str, Dict[str, Any]]:
    """Load editable translation profiles from JSON, seeding default file on first use."""
    target = _resolve_profiles_path(path)
    seeds = _build_seed_profiles()
    with _PROFILES_LOCK:
        if not target.exists():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(seeds, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, target)
            except Exception:
                pass
            return seeds
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return seeds

    if not isinstance(raw, dict):
        return seeds

    merged: Dict[str, Dict[str, Any]] = {}
    for key, seed_prof in seeds.items():
        user_prof = raw.get(key)
        if isinstance(user_prof, dict):
            prof = copy.deepcopy(seed_prof)
            for field in ("label", "persona", "rhythm_rules", "profanity_policy", "title_hashtag_guide"):
                if isinstance(user_prof.get(field), str) and user_prof[field].strip():
                    prof[field] = user_prof[field].strip()
            if "enable_safety_fallback" in user_prof:
                prof["enable_safety_fallback"] = bool(user_prof["enable_safety_fallback"])
            if isinstance(user_prof.get("safety_replacements"), list):
                cleaned_rules: List[Dict[str, str]] = []
                for item in user_prof["safety_replacements"]:
                    if isinstance(item, dict) and str(item.get("pattern") or "").strip():
                        cleaned_rules.append({
                            "pattern": str(item["pattern"]).strip(),
                            "replacement": str(item.get("replacement") or "").strip(),
                        })
                prof["safety_replacements"] = cleaned_rules
            merged[key] = prof
        else:
            merged[key] = copy.deepcopy(seed_prof)

    # Preserve custom user-added profiles beyond the 6 seeds
    for key, user_prof in raw.items():
        if key not in merged and isinstance(user_prof, dict):
            merged[key] = copy.deepcopy(user_prof)
    return merged


def save_translation_profiles(
    profiles: Dict[str, Any],
    path: Optional[str | Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Persist user-edited multi-tone translation profiles back to `data/translation_profiles.json`."""
    target = _resolve_profiles_path(path)
    current = load_translation_profiles(target)
    if isinstance(profiles, dict):
        for key, val in profiles.items():
            if not isinstance(val, dict):
                continue
            k = str(key).strip().lower()
            if not k:
                continue
            base = copy.deepcopy(current.get(k) or {"id": k, "label": k, "enable_safety_fallback": True, "safety_replacements": []})
            for field in ("label", "persona", "rhythm_rules", "profanity_policy", "title_hashtag_guide"):
                if field in val and isinstance(val[field], str):
                    base[field] = val[field].strip()
            if "enable_safety_fallback" in val:
                base["enable_safety_fallback"] = bool(val["enable_safety_fallback"])
            if isinstance(val.get("safety_replacements"), list):
                cleaned: List[Dict[str, str]] = []
                for item in val["safety_replacements"]:
                    if isinstance(item, dict) and str(item.get("pattern") or "").strip():
                        cleaned.append({
                            "pattern": str(item["pattern"]).strip(),
                            "replacement": str(item.get("replacement") or "").strip(),
                        })
                base["safety_replacements"] = cleaned
            base["id"] = k
            current[k] = base

    with _PROFILES_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    return current


def get_profile(translation_mode: str = "genz_viet", path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Return the active profile dict for `translation_mode`."""
    profiles = load_translation_profiles(path)
    key = normalize_mode_key(translation_mode)
    if key in profiles:
        return profiles[key]
    return profiles.get("genz_viet") or next(iter(profiles.values()))


def build_prompt_block(translation_mode: str = "genz_viet", path: Optional[str | Path] = None) -> str:
    """Build detailed per-tone LLM Transcreation guidelines strictly from the active JSON profile."""
    raw_mode = (translation_mode or "genz_viet").strip().lower()
    prof = get_profile(raw_mode, path=path)
    header = (
        "TƯ DUY TRANSCREATION & LỒNG TIẾNG GEN Z VIỆT NAM (BẮT BUỘC TUÂN THỦ):"
        if prof.get("id") == "genz_viet"
        else f"HƯỚNG DẪN CHUYỂN NGỮ & LỒNG TIẾNG THEO TONE ({prof.get('label', prof.get('id'))}):"
    )
    literal_extra = (
        "\n- LƯU Ý CHẾ ĐỘ SÁT NGHĨA: giữ trọn vẹn ý từng vế câu gốc, không phóng tác quá đà."
        if raw_mode == "literal"
        else ""
    )
    return (
        f"{header}\n"
        f"- VAI TRÒ: {prof.get('persona', '')}\n"
        f"- NHỊP THOẠI & CÁCH DIỄN ĐẠT:\n{prof.get('rhythm_rules', '')}{literal_extra}\n"
        f"- XỬ LÝ TỪ NHẠY CẢM / CHỬI THỀ: {prof.get('profanity_policy', '')}\n"
        f"- QUY TẮC TTS SẠCH: Không để sót chữ Trung/Nhật/Hàn, không để nhãn [SFX]/(cười) trong vi_text, viết số dễ đọc thành tiếng."
    )


def build_metadata_prompt_rules(translation_mode: str = "genz_viet", path: Optional[str | Path] = None) -> str:
    """Build tone-matched SEO Title, Caption & Hashtag instructions for Gemini."""
    prof = get_profile(translation_mode, path=path)
    guide = str(prof.get("title_hashtag_guide") or "").strip()
    return (
        f"TẠO TITLE, CAPTION & HASHTAG CHUẨN TONE ({prof.get('label', prof.get('id'))}):\n"
        f"- {guide}\n"
        "- Trả đủ 3 trường: 'video_title' (tiếng Việt IN HOA thu hút 5-10 từ), "
        "'video_caption' (1-2 câu tiếng Việt cuốn hút), 'hashtags' (chuỗi 5-8 hashtag cách nhau bởi dấu cách)."
    )
