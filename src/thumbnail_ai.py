"""Gemini AI 9:16 Photorealistic Thumbnail Generator (threads_video_thumbnail_vertical_v1)."""

from __future__ import annotations

import copy
import io
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

THREADS_THUMBNAIL_TEMPLATE: Dict[str, Any] = {
    "template_name": "threads_video_thumbnail_vertical_v1",
    "version": "1.0",
    "style_lock": {
        "format": "Vertical 9:16 (1080x1920), video thumbnail for Shorts/Reels/TikTok",
        "base_style": (
            "PHOTOREALISTIC — must look like a real photo shot on a phone at the actual location. "
            "Natural skin texture, real-world lighting, believable props and environment. "
            "The photo is the base; only the meme is a cartoon sticker pasted on top."
        ),
        "selection_by_emotion": [
            {
                "post_emotion": "kiệt sức, tội nghiệp, đáng thương (exhausted, pitiful)",
                "meme": "Cheems — sad Shiba Inu sitting with a teary, pitiful expression",
                "approved_default": True,
            },
            {
                "post_emotion": "hỗn loạn nhưng giả vờ ổn (chaos but pretending to be fine)",
                "meme": "'This is fine' dog — cartoon dog drinking coffee while everything burns behind it",
            },
            {
                "post_emotion": "cạn lời, muốn khóc, bất lực (speechless, about to cry)",
                "meme": "Crying cat — white cat face with big teary eyes and a wobbly mouth",
            },
            {
                "post_emotion": "sốc, không tin nổi (shocked, unbelievable)",
                "meme": "Surprised Pikachu face",
            },
            {
                "post_emotion": "tự tin, ngầu, áp đảo (confident, dominant)",
                "meme": "Buff Doge — muscular Shiba with arms crossed",
            },
        ],
    },
    "prompt_skeleton": (
        "Create a vertical 9:16 video thumbnail in a PHOTOREALISTIC style — it must look like a real photo shot on a phone, "
        "NOT a cartoon, NOT a 3D render, no plastic AI look, natural skin texture and realistic lighting. "
        "Scene: {{scene}}. Main character: {{main_character}}, {{emotion_pose}}. Key prop: {{key_prop}}. "
        "Bold Vietnamese text at the top: '{{headline_top}}' in huge yellow capital letters with thick black outline. "
        "Bold Vietnamese text at the bottom: '{{headline_bottom}}' in huge white capital letters with thick red outline. "
        "Add ONE meme sticker on the right side of the image at the main character's shoulder height, sized about one third of the image height: "
        "{{meme_choice}}, rendered as a flat 2D cartoon sticker with a thick white border, clearly pasted on top of the photo. "
        "The sticker must not cover the character's face, the key prop, or any text. "
        "Keep the composition clean and uncluttered — one subject, one prop, one meme. "
        "Both text lines must stay large and readable at small phone size. No other text, no watermark."
    ),
    "negative_prompt": [
        "cartoon base image", "3d render", "cgi", "plastic skin", "beauty filter",
        "distorted hands", "extra fingers", "deformed face", "floating objects",
        "cluttered composition", "more than one meme", "meme covering the face",
        "misspelled Vietnamese text", "missing diacritics", "small text", "watermark", "logo",
    ],
    "quality_checklist": [
        "Nhìn xa 1 mét vẫn đọc được cả 2 dòng chữ?",
        "Mặt nhân vật thấy rõ MỘT cảm xúc mạnh trong 1 giây đầu?",
        "Meme nhận ra ngay là meme nào, kích thước ~1/3 chiều cao ảnh, không che mặt/đạo cụ/chữ?",
        "Ảnh nền trông như ảnh chụp thật (da, ánh sáng, vật thể đều tự nhiên)?",
        "Chữ tiếng Việt đúng chính tả và đủ dấu 100%?",
        "Toàn ảnh chỉ có 3 điểm nhìn: mặt nhân vật — đạo cụ — meme?",
    ],
}


def _get_gemini_keys() -> List[str]:
    try:
        import reup_pipeline
        return reup_pipeline._get_gemini_keys()
    except Exception:
        k = os.environ.get("GEMINI_API_KEY", "").strip()
        return [k] if k else []


def _default_variables(post_text: str) -> Dict[str, str]:
    clean = re.sub(r"\s+", " ", (post_text or "").strip())
    words = clean.split()
    top_words = " ".join(words[:4]).upper() if words else "CHUYỆN THREADS HOT"
    return {
        "scene": "in a busy Vietnamese street cafe at dusk with warm practical lights and realistic everyday background",
        "main_character": "a young Vietnamese office worker in casual everyday clothes",
        "emotion_pose": "holding their forehead with an overwhelmed, shocked expression",
        "key_prop": "a smartphone glowing in one hand",
        "headline_top": top_words[:32],
        "headline_bottom": "CHUYỆN GÌ ĐÂY?!",
        "meme_choice": "Cheems — sad Shiba Inu sitting with a teary, pitiful, exhausted expression",
    }


def extract_thumbnail_variables(
    post_text: str,
    *,
    author_handle: str = "",
    comments: Optional[List[str]] = None,
) -> Dict[str, str]:
    """Use Gemini Flash to fill the 7 locked-style thumbnail variables from a Threads post."""
    defaults = _default_variables(post_text)
    keys = _get_gemini_keys()
    if not keys or not (post_text or "").strip():
        return defaults

    try:
        from google import genai
    except Exception:
        return defaults

    cmt_preview = "\n".join(f"- {c[:140]}" for c in (comments or [])[:4] if c)
    emotion_table = json.dumps(
        THREADS_THUMBNAIL_TEMPLATE["style_lock"]["selection_by_emotion"],
        ensure_ascii=False,
    )
    sys_prompt = (
        "Bạn là Art Director cho kênh Threads Storytelling 9:16. "
        "Đọc bài đăng và điền ĐÚNG 7 biến JSON theo template threads_video_thumbnail_vertical_v1:\n"
        "- scene: 1-2 câu tiếng Anh mô tả bối cảnh thật như chụp bằng điện thoại.\n"
        "- main_character: 1 câu tiếng Anh mô tả nhân vật chính (tuổi, ngoại hình, trang phục nghề nghiệp nếu có).\n"
        "- emotion_pose: 1 câu tiếng Anh mô tả MỘT cảm xúc mạnh duy nhất + tư thế cơ thể.\n"
        "- key_prop: 1 câu tiếng Anh mô tả ĐÚNG 1 đạo cụ kể chuyện.\n"
        "- headline_top: Tiếng Việt đủ dấu, <= 5 từ, VIẾT HOA, nêu chủ thể câu chuyện.\n"
        "- headline_bottom: Tiếng Việt đủ dấu, <= 5 từ, VIẾT HOA, câu hook tò mò kết thúc bằng '?!' hoặc '...'.\n"
        f"- meme_choice: chọn 1 mô tả meme phù hợp nhất từ bảng: {emotion_table}.\n"
        "Trả về STRICT JSON gồm đúng 7 key trên."
    )
    user_msg = f"Tác giả: @{author_handle}\nBài đăng:\n{post_text}\n\nBình luận nổi bật:\n{cmt_preview}"

    for key in keys[:2]:
        try:
            client = genai.Client(api_key=key)
            for m in ("gemini-2.5-flash", "gemini-3.5-flash", "gemini-2.5-flash-lite"):
                try:
                    res = client.models.generate_content(
                        model=m,
                        contents=f"{sys_prompt}\n\n{user_msg}",
                        config={"response_mime_type": "application/json"},
                    )
                    parsed = json.loads((getattr(res, "text", None) or "").strip())
                    merged = copy.deepcopy(defaults)
                    for k in defaults:
                        if isinstance(parsed.get(k), str) and parsed[k].strip():
                            merged[k] = parsed[k].strip()
                    merged["headline_top"] = merged["headline_top"].upper()
                    merged["headline_bottom"] = merged["headline_bottom"].upper()
                    return merged
                except Exception:
                    continue
        except Exception:
            continue
    return defaults


def build_thumbnail_prompt(variables: Dict[str, str]) -> str:
    """Substitute the 7 variables into prompt_skeleton cleanly."""
    prompt = THREADS_THUMBNAIL_TEMPLATE["prompt_skeleton"]
    for key, val in variables.items():
        prompt = prompt.replace(f"{{{{{key}}}}}", str(val or "").strip())
    neg = ", ".join(THREADS_THUMBNAIL_TEMPLATE.get("negative_prompt") or [])
    if neg:
        prompt = f"{prompt} Avoid: {neg}."
    return prompt


def _save_vertical_9x16_jpeg(raw_bytes: bytes, out_jpg: str) -> bool:
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        fitted = ImageOps.fit(im, (1080, 1920), method=Image.Resampling.LANCZOS)
        os.makedirs(os.path.dirname(os.path.abspath(out_jpg)), exist_ok=True)
        fitted.save(out_jpg, format="JPEG", quality=92)
        return os.path.exists(out_jpg) and os.path.getsize(out_jpg) > 2000
    except Exception:
        return False


def render_styled_fallback_thumbnail(
    out_jpg: str,
    variables: Dict[str, str],
    video_path: Optional[str] = None,
) -> bool:
    """Render a clean 9:16 (1080x1920) styled thumbnail from a video frame + AI headlines when Image API is quota-limited."""
    try:
        import subprocess
        from PIL import Image, ImageDraw, ImageFont, ImageOps

        w, h = 1080, 1920
        base_img = None
        if video_path and os.path.exists(video_path):
            tmp_frame = out_jpg + ".frame.jpg"
            try:
                ffmpeg_exe = "ffmpeg"
                try:
                    import bg_audio
                    ffmpeg_exe = bg_audio.get_ffmpeg_exe()
                except Exception:
                    pass
                subprocess.run(
                    [ffmpeg_exe, "-y", "-ss", "1.5", "-i", video_path, "-vframes", "1", "-q:v", "2", tmp_frame],
                    capture_output=True,
                    timeout=15,
                )
                if os.path.exists(tmp_frame) and os.path.getsize(tmp_frame) > 1000:
                    with Image.open(tmp_frame) as raw:
                        base_img = ImageOps.fit(raw.convert("RGB"), (w, h), method=Image.Resampling.LANCZOS)
            finally:
                if os.path.exists(tmp_frame):
                    try:
                        os.remove(tmp_frame)
                    except OSError:
                        pass

        if base_img is None:
            base_img = Image.new("RGB", (w, h), (18, 22, 36))

        draw = ImageDraw.Draw(base_img)

        def _load_font(size: int):
            for fp in (
                "C:/Windows/Fonts/arialbd.ttf",
                "C:/Windows/Fonts/segoeui.ttf",
                "C:/Windows/Fonts/tahomabd.ttf",
            ):
                if os.path.exists(fp):
                    return ImageFont.truetype(fp, size)
            return ImageFont.load_default()

        def _draw_outlined_text(text: str, y_center: int, fill_color, stroke_color):
            txt = (text or "").strip().upper()
            if not txt:
                return
            font = _load_font(86)
            words = txt.split()
            lines = []
            cur = ""
            for wd in words:
                cand = f"{cur} {wd}".strip()
                bbox = draw.textbbox((0, 0), cand, font=font, stroke_width=8)
                if bbox[2] - bbox[0] <= w - 90 or not cur:
                    cur = cand
                else:
                    lines.append(cur)
                    cur = wd
            if cur:
                lines.append(cur)
            line_h = 98
            y0 = y_center - (len(lines) * line_h) // 2
            for idx, ln in enumerate(lines[:2]):
                bbox = draw.textbbox((0, 0), ln, font=font, stroke_width=8)
                tw = bbox[2] - bbox[0]
                x = (w - tw) // 2
                draw.text((x, y0 + idx * line_h), ln, font=font, fill=fill_color, stroke_width=8, stroke_fill=stroke_color)

        _draw_outlined_text(variables.get("headline_top", ""), 160, (255, 224, 32), (0, 0, 0))
        _draw_outlined_text(variables.get("headline_bottom", ""), h - 220, (255, 255, 255), (210, 20, 20))

        os.makedirs(os.path.dirname(os.path.abspath(out_jpg)), exist_ok=True)
        base_img.save(out_jpg, format="JPEG", quality=92)
        return os.path.exists(out_jpg) and os.path.getsize(out_jpg) > 2000
    except Exception:
        return False


def generate_gemini_thumbnail(
    post_text: str,
    out_jpg: str,
    *,
    author_handle: str = "",
    comments: Optional[List[str]] = None,
    video_path: Optional[str] = None,
    fallback_card_fn: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Generate a 9:16 photorealistic + meme sticker thumbnail with Gemini AI (with styled fallback)."""
    variables = extract_thumbnail_variables(post_text, author_handle=author_handle, comments=comments)
    prompt = build_thumbnail_prompt(variables)
    keys = _get_gemini_keys()
    last_error = ""

    if keys:
        try:
            from google import genai
            from google.genai import types
        except Exception as exc:
            genai = None
            types = None
            last_error = str(exc)

        if genai is not None:
            for key in keys:
                client = genai.Client(api_key=key)
                # 1. Try Gemini multimodal image generation models (available on current Gemini API keys)
                for img_model in (
                    "gemini-2.5-flash-image",
                    "gemini-3.1-flash-image-preview",
                    "gemini-3.1-flash-image",
                    "gemini-3.1-flash-lite-image",
                    "gemini-3-pro-image-preview",
                ):
                    try:
                        res = client.models.generate_content(
                            model=img_model,
                            contents=prompt,
                            config=types.GenerateContentConfig(
                                response_modalities=["IMAGE"],
                                image_config=types.ImageConfig(aspect_ratio="9:16"),
                            ),
                        )
                        for cand in getattr(res, "candidates", None) or []:
                            for part in getattr(getattr(cand, "content", None), "parts", None) or []:
                                inline = getattr(part, "inline_data", None)
                                if inline and getattr(inline, "data", None):
                                    if _save_vertical_9x16_jpeg(inline.data, out_jpg):
                                        return {
                                            "ok": True,
                                            "source": img_model,
                                            "thumbnail_path": out_jpg,
                                            "variables": variables,
                                            "prompt": prompt,
                                        }
                    except Exception as exc:
                        last_error = f"{img_model}: {str(exc)[:180]}"
                        continue

                # 2. Try Imagen 3 as secondary fallback
                try:
                    img_res = client.models.generate_images(
                        model="imagen-3.0-generate-002",
                        prompt=prompt,
                        config=types.GenerateImagesConfig(
                            number_of_images=1,
                            aspect_ratio="9:16",
                            output_mime_type="image/jpeg",
                        ),
                    )
                    gen_list = getattr(img_res, "generated_images", None) or []
                    if gen_list and getattr(gen_list[0], "image", None) and getattr(gen_list[0].image, "image_bytes", None):
                        if _save_vertical_9x16_jpeg(gen_list[0].image.image_bytes, out_jpg):
                            return {
                                "ok": True,
                                "source": "gemini_imagen3",
                                "thumbnail_path": out_jpg,
                                "variables": variables,
                                "prompt": prompt,
                            }
                except Exception as exc:
                    if not last_error:
                        last_error = f"imagen-3.0: {str(exc)[:180]}"

    # Styled 9:16 fallback using AI-extracted headline_top + headline_bottom on real video frame
    if video_path and os.path.exists(video_path) and render_styled_fallback_thumbnail(out_jpg, variables, video_path=video_path):
        return {
            "ok": True,
            "source": "styled_frame_fallback",
            "thumbnail_path": out_jpg,
            "variables": variables,
            "prompt": prompt,
            "error": last_error,
        }

    # Final fallback to existing card thumbnail renderer if requested
    if fallback_card_fn is not None:
        try:
            fallback_card_fn(out_jpg)
            if os.path.exists(out_jpg) and os.path.getsize(out_jpg) > 500:
                return {
                    "ok": True,
                    "source": "fallback_card",
                    "thumbnail_path": out_jpg,
                    "variables": variables,
                    "prompt": prompt,
                    "error": last_error,
                }
        except Exception:
            pass

    if render_styled_fallback_thumbnail(out_jpg, variables, video_path=None):
        return {
            "ok": True,
            "source": "styled_frame_fallback",
            "thumbnail_path": out_jpg,
            "variables": variables,
            "prompt": prompt,
            "error": last_error,
        }

    return {
        "ok": False,
        "source": "none",
        "thumbnail_path": out_jpg,
        "variables": variables,
        "prompt": prompt,
        "error": last_error,
    }
