"""Automatic multi-region AI OCR & subtitle band detector for Reup Studio.

Supports Gemini Vision OCR (full-frame top/mid/bottom persistent text boxes),
local EasyOCR (`ch_sim` + `en`) pixel bounding-box clustering, and OpenCV/Pillow
high-contrast band heuristics as offline fallbacks.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_EASYOCR_LOCK = threading.Lock()
_EASYOCR_READER = None


def _extract_sample_frames(
    video_path: str,
    frame_dir: Path,
    duration_sec: float = 0.0,
    max_samples: int = 6,
    ffmpeg_exe: str = "ffmpeg",
) -> List[Path]:
    """Extract evenly spaced sample frames across the video using FFmpeg."""
    frame_dir.mkdir(parents=True, exist_ok=True)
    for old in frame_dir.glob("sub_sample_*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass

    dur = float(duration_sec or 0.0)
    if dur > 1.0:
        fps = max(0.05, min(2.0, max_samples / dur))
    else:
        fps = 1.0

    pattern = str(frame_dir / "sub_sample_%03d.jpg")
    cmd = [
        ffmpeg_exe or "ffmpeg",
        "-y",
        "-nostdin",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps:.4f}",
        "-frames:v",
        str(max_samples),
        "-q:v",
        "4",
        pattern,
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    except Exception:
        return []
    return sorted(frame_dir.glob("sub_sample_*.jpg"))


def _build_contact_sheet(frames: List[Path], out_path: Path) -> Optional[Path]:
    """Combine up to 4 frames into a single 2x2 contact sheet with full X & Y% guide ticks."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    picked = frames[:4]
    if not picked:
        return None

    opened: List[Image.Image] = []
    try:
        for p in picked:
            im = Image.open(p).convert("RGB")
            im.thumbnail((540, 960))
            opened.append(im)

        w, h = opened[0].size
        cols = 2 if len(opened) > 1 else 1
        rows = math.ceil(len(opened) / cols)
        sheet = Image.new("RGB", (w * cols, h * rows), (15, 23, 42))
        draw = ImageDraw.Draw(sheet)

        for idx, im in enumerate(opened):
            r, c = divmod(idx, cols)
            x0, y0 = c * w, r * h
            resized = im.resize((w, h))
            sheet.paste(resized, (x0, y0))
            # Draw full vertical Y% guide ticks (10%..90%) so Gemini sees top titles & bottom subs accurately
            for pct in (0.10, 0.20, 0.30, 0.50, 0.60, 0.70, 0.80, 0.90):
                yy = int(y0 + h * pct)
                draw.line([(x0 + w - 42, yy), (x0 + w, yy)], fill=(255, 80, 80), width=2)
                draw.text((x0 + w - 40, max(y0, yy - 12)), f"{int(pct * 100)}%", fill=(255, 220, 80))
            # Draw horizontal X% ticks along top
            for xp in (0.20, 0.50, 0.80):
                xx = int(x0 + w * xp)
                draw.line([(xx, y0), (xx, y0 + 18)], fill=(80, 220, 255), width=2)

        sheet.save(out_path, quality=88)
        return out_path
    except Exception:
        return None
    finally:
        for im in opened:
            try:
                im.close()
            except Exception:
                pass


def _normalize_region_box(raw_box: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Clamp & pad a detected normalized OCR bounding box dict."""
    try:
        x = float(raw_box.get("x_percent") if raw_box.get("x_percent") is not None else 0.04)
        w = float(raw_box.get("width_percent") if raw_box.get("width_percent") is not None else 0.92)
        if "y_top_percent" in raw_box and "y_bottom_percent" in raw_box:
            yt = float(raw_box.get("y_top_percent") or 0.0)
            yb = float(raw_box.get("y_bottom_percent") or 0.0)
            y = yt
            h = yb - yt
        else:
            y = float(raw_box.get("y_percent") or 0.0)
            h = float(raw_box.get("height_percent") or 0.0)
    except (TypeError, ValueError):
        return None

    if h <= 0.015 or h > 0.55 or w <= 0.04 or y < 0.0 or y >= 0.98:
        return None

    # Gentle padding so font stroke/shadow edges are completely covered
    x_pad = max(0.0, x - 0.025)
    y_pad = max(0.0, y - 0.018)
    w_pad = min(1.0 - x_pad, w + 0.05)
    h_pad = min(1.0 - y_pad, max(0.06, min(0.40, h + 0.036)))
    yc = y_pad + h_pad / 2.0
    default_region = "top_title" if yc < 0.34 else ("mid_text" if yc < 0.56 else "bottom_sub")
    return {
        "x_percent": round(x_pad, 3),
        "y_percent": round(y_pad, 3),
        "width_percent": round(w_pad, 3),
        "height_percent": round(h_pad, 3),
        "region": str(raw_box.get("region") or default_region),
        "sample_text": str(raw_box.get("sample_text") or "")[:60],
        "confidence": round(min(1.0, max(0.1, float(raw_box.get("confidence") or 0.85))), 2),
    }


def _summarize_boxes_result(boxes: List[Dict[str, Any]], source: str) -> Dict[str, Any]:
    """Build unified detector response from >=1 validated `mask_boxes`."""
    # Sort so bottom_sub becomes the primary mask_y_percent/mask_height_percent for backward compatibility
    bottom_cands = [b for b in boxes if (b["y_percent"] + b["height_percent"] / 2.0) >= 0.50]
    primary = max(bottom_cands, key=lambda b: b["confidence"]) if bottom_cands else max(boxes, key=lambda b: b["width_percent"] * b["height_percent"])
    conf = round(max(b["confidence"] for b in boxes), 2)
    return {
        "detected": True,
        "source": source,
        "mask_boxes": boxes,
        "mask_y_percent": primary["y_percent"],
        "mask_height_percent": primary["height_percent"],
        "confidence": conf,
    }


def _detect_with_gemini_vision(sheet_path: Path) -> Optional[Dict[str, Any]]:
    """Ask Gemini Vision OCR to locate ALL persistent burned-in text/subtitle boxes across the whole frame."""
    try:
        from google import genai
        from google.genai import types
        import reup_pipeline
    except Exception:
        return None

    keys = reup_pipeline._get_gemini_keys()
    if not keys:
        return None

    img_bytes = sheet_path.read_bytes()
    prompt = (
        "Inspect this 2x2 grid of video frames (red ruler ticks mark Y=10%..90% height; cyan ticks mark X=20%,50%,80%).\n"
        "Act as a precise OCR detector. Find ALL persistent burned-in text overlays/banners/subtitles in the frames "
        "(including top titles/captions, bottom Chinese/English/Vietnamese subtitles, or persistent mid-screen text bars).\n"
        "Ignore incidental background signs on buildings/clothes that move away.\n"
        "Return STRICT JSON only:\n"
        '{"has_text": true, "regions": ['
        '{"x_percent": 0.06, "y_percent": 0.75, "width_percent": 0.88, "height_percent": 0.13, "region": "bottom_sub", "sample_text": "...", "confidence": 0.92}'
        '], "has_subtitle": true, "y_top_percent": 0.75, "y_bottom_percent": 0.88, "confidence": 0.92}\n'
        "If there is NO persistent text overlay or subtitle anywhere, return {\"has_text\": false, \"has_subtitle\": false, \"regions\": [], \"confidence\": 0.8}."
    )

    for key in keys[:2]:
        try:
            client = genai.Client(api_key=key)
            for model_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-flash"):
                try:
                    res = client.models.generate_content(
                        model=model_name,
                        contents=[
                            types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
                            prompt,
                        ],
                        config={"response_mime_type": "application/json"},
                    )
                    raw = (getattr(res, "text", None) or "").strip()
                    data = json.loads(raw)
                    if isinstance(data, list):
                        data = data[0] if data and isinstance(data[0], dict) else {}
                    if not isinstance(data, dict):
                        continue

                    boxes: List[Dict[str, Any]] = []
                    for r in (data.get("regions") or []):
                        if isinstance(r, dict):
                            norm = _normalize_region_box(r)
                            if norm:
                                boxes.append(norm)

                    if not boxes and data.get("has_subtitle"):
                        y_top = float(data.get("y_top_percent") or 0.0)
                        y_bot = float(data.get("y_bottom_percent") or 0.0)
                        if 0.05 <= y_top < y_bot <= 0.98:
                            norm = _normalize_region_box({
                                "x_percent": 0.04,
                                "y_top_percent": y_top,
                                "y_bottom_percent": y_bot,
                                "width_percent": 0.92,
                                "confidence": data.get("confidence", 0.85),
                            })
                            if norm:
                                boxes.append(norm)

                    if not boxes:
                        if data.get("has_text") is False or data.get("has_subtitle") is False:
                            return {"detected": False, "source": "gemini_vision_ocr", "mask_boxes": [], "confidence": float(data.get("confidence") or 0.7)}
                        continue

                    return _summarize_boxes_result(boxes, "gemini_vision_ocr")
                except Exception:
                    continue
        except Exception:
            continue
    return None


def _get_easyocr_reader():
    global _EASYOCR_READER
    if _EASYOCR_READER is not None:
        return _EASYOCR_READER
    with _EASYOCR_LOCK:
        if _EASYOCR_READER is not None:
            return _EASYOCR_READER
        import easyocr  # type: ignore
        use_gpu = False
        try:
            import torch  # type: ignore
            use_gpu = bool(torch.cuda.is_available())
        except Exception:
            use_gpu = False
        _EASYOCR_READER = easyocr.Reader(["ch_sim", "en"], gpu=use_gpu, verbose=False)
        return _EASYOCR_READER


def _detect_with_easyocr(frames: List[Path]) -> Optional[Dict[str, Any]]:
    """Run local EasyOCR (`ch_sim+en`) across sample frames and cluster persistent text regions."""
    try:
        from PIL import Image
        import numpy as np
        reader = _get_easyocr_reader()
    except Exception:
        return None

    hits: List[Tuple[int, float, float, float, float, str, float]] = []
    for f_idx, fp in enumerate(frames[:4]):
        try:
            with Image.open(fp) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                if w <= 0 or h <= 0:
                    continue
                if w > 540:
                    nh = max(64, int(round(h * (540.0 / w))))
                    rgb = rgb.resize((540, nh))
                    w, h = 540, nh
                arr = np.array(rgb)
            results = reader.readtext(arr, detail=1, paragraph=False)
            for box, txt, conf in results:
                c_val = float(conf or 0.0)
                if c_val < 0.35 or not str(txt or "").strip():
                    continue
                xs = [pt[0] for pt in box]
                ys = [pt[1] for pt in box]
                x1 = max(0.0, min(xs) / float(w))
                y1 = max(0.0, min(ys) / float(h))
                x2 = min(1.0, max(xs) / float(w))
                y2 = min(1.0, max(ys) / float(h))
                if (x2 - x1) < 0.04 or (y2 - y1) < 0.015:
                    continue
                hits.append((f_idx, x1, y1, x2, y2, str(txt).strip(), c_val))
        except Exception:
            continue

    if not hits:
        return None

    # Cluster into vertical bands: top_title (<0.33), mid_text (0.33..0.55), bottom_sub (>=0.55)
    bands: Dict[str, List[Tuple[int, float, float, float, float, str, float]]] = {}
    for item in hits:
        yc = (item[2] + item[4]) / 2.0
        bkey = "top_title" if yc < 0.33 else ("mid_text" if yc < 0.55 else "bottom_sub")
        bands.setdefault(bkey, []).append(item)

    min_frames = 2 if len(frames[:4]) >= 2 else 1
    boxes: List[Dict[str, Any]] = []
    for bkey, cluster in bands.items():
        frame_ids = {h[0] for h in cluster}
        max_conf = max(h[6] for h in cluster)
        if len(frame_ids) < min_frames and max_conf < 0.78:
            continue
        x1 = min(h[1] for h in cluster)
        y1 = min(h[2] for h in cluster)
        x2 = max(h[3] for h in cluster)
        y2 = max(h[4] for h in cluster)
        norm = _normalize_region_box({
            "x_percent": x1,
            "y_percent": y1,
            "width_percent": x2 - x1,
            "height_percent": y2 - y1,
            "region": bkey,
            "sample_text": cluster[0][5],
            "confidence": max_conf,
        })
        if norm:
            boxes.append(norm)

    if not boxes:
        return None
    return _summarize_boxes_result(boxes, "easyocr")


def _detect_with_opencv_heuristic(frames: List[Path], crop_bottom_ratio: float = 0.45) -> Optional[Dict[str, Any]]:
    """Offline OpenCV heuristic to detect horizontal subtitle bands in the lower 45% of frames."""
    try:
        import cv2
    except Exception:
        return None

    boxes: List[Tuple[int, int, int, int]] = []
    frame_w, frame_h = 0, 0
    for fp in frames:
        img = cv2.imread(str(fp))
        if img is None:
            continue
        frame_h, frame_w = img.shape[:2]
        if frame_w <= 0 or frame_h <= 0:
            continue
        crop_y = int(frame_h * (1.0 - crop_bottom_ratio))
        crop = img[crop_y:, :]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        bright = cv2.inRange(gray, 185, 255)
        dark = cv2.inRange(gray, 0, 70)
        mask = cv2.bitwise_or(bright, dark)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (18, 5))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        crop_h, crop_w = crop.shape[:2]
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            if w * h < crop_w * crop_h * 0.002:
                continue
            if w < crop_w * 0.14 or h < 12 or h > crop_h * 0.45:
                continue
            boxes.append((x, y + crop_y, x + w, y + h + crop_y))

    if not boxes or frame_h <= 0 or frame_w <= 0:
        return None

    y_centers = sorted((b[1] + b[3]) / 2.0 for b in boxes)
    median_y = y_centers[len(y_centers) // 2]
    filtered = [b for b in boxes if abs(((b[1] + b[3]) / 2.0) - median_y) < frame_h * 0.16]
    if not filtered:
        filtered = boxes

    x1 = max(0.02, (min(b[0] for b in filtered) / float(frame_w)) - 0.02)
    x2 = min(0.98, (max(b[2] for b in filtered) / float(frame_w)) + 0.02)
    y1 = max(0, min(b[1] for b in filtered) - int(frame_h * 0.012))
    y2 = min(frame_h, max(b[3] for b in filtered) + int(frame_h * 0.015))
    y_pct = round(max(0.45, min(0.90, y1 / float(frame_h))), 3)
    h_pct = round(max(0.06, min(0.32, (y2 - y1) / float(frame_h))), 3)
    conf = round(min(1.0, len(filtered) / max(3.0, float(len(frames)))), 2)
    return {
        "detected": True,
        "source": "opencv_heuristic",
        "mask_y_percent": y_pct,
        "mask_height_percent": h_pct,
        "mask_boxes": [{
            "x_percent": round(x1, 3),
            "y_percent": y_pct,
            "width_percent": round(max(0.20, x2 - x1), 3),
            "height_percent": h_pct,
            "region": "bottom_sub",
            "sample_text": "",
            "confidence": conf,
        }],
        "confidence": conf,
    }


def _detect_with_pillow_heuristic(frames: List[Path], crop_bottom_ratio: float = 0.45) -> Optional[Dict[str, Any]]:
    """Pure-Pillow fallback to locate horizontal high-contrast subtitle bands when OpenCV is absent."""
    try:
        from PIL import Image
    except Exception:
        return None

    bins = 100
    acc = [0.0] * bins
    used = 0

    for fp in frames:
        try:
            with Image.open(fp) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                if w < 32 or h < 32:
                    continue
                tw = 160
                th = max(90, int(round(160 * h / float(w))))
                small = rgb.resize((tw, th)).convert("L")
                px = small.load()
                y_start = int(th * (1.0 - crop_bottom_ratio))
                x_left = int(tw * 0.12)
                x_right = int(tw * 0.88)
                span_x = max(1, x_right - x_left)
                for y in range(y_start, th):
                    bright_edges = 0.0
                    bright_runs = 0.0
                    for x in range(x_left + 1, x_right):
                        val = px[x, y]
                        prev = px[x - 1, y]
                        diff = abs(val - prev)
                        if val >= 205 and diff >= 35:
                            bright_edges += 2.0
                        elif diff >= 65:
                            bright_edges += 1.0
                        if val >= 220:
                            bright_runs += 0.25
                    norm_y = y / float(th)
                    b_idx = min(bins - 1, max(0, int(norm_y * bins)))
                    acc[b_idx] += (bright_edges + bright_runs) / span_x
                used += 1
        except Exception:
            continue

    if used == 0:
        return None

    row_scores = [v / used for v in acc]
    start_bin = max(50, int((1.0 - crop_bottom_ratio) * bins))
    sub_slice = row_scores[start_bin:97]
    if not sub_slice:
        return None
    peak_val = max(sub_slice)
    if peak_val < 0.04:
        return None

    peak_bin = start_bin + sub_slice.index(peak_val)
    thresh = max(0.025, peak_val * 0.30)
    b_top = peak_bin
    while b_top > start_bin and row_scores[b_top - 1] >= thresh:
        b_top -= 1
    b_bot = peak_bin
    while b_bot < 96 and row_scores[b_bot + 1] >= thresh:
        b_bot += 1

    y_pct = round(max(0.50, min(0.84, (b_top / float(bins)) - 0.06)), 3)
    y_end = min(0.97, ((b_bot + 1) / float(bins)) + 0.03)
    h_pct = round(max(0.16, min(0.35, y_end - y_pct)), 3)
    conf = round(min(0.95, max(0.35, peak_val * 2.5)), 2)
    return {
        "detected": True,
        "source": "pillow_heuristic",
        "mask_y_percent": y_pct,
        "mask_height_percent": h_pct,
        "mask_boxes": [{
            "x_percent": 0.04,
            "y_percent": y_pct,
            "width_percent": 0.92,
            "height_percent": h_pct,
            "region": "bottom_sub",
            "sample_text": "",
            "confidence": conf,
        }],
        "confidence": conf,
    }


def detect_subtitle_band(
    video_path: str,
    work_dir: str,
    *,
    duration_sec: float = 0.0,
    use_gemini: bool = True,
    use_easyocr: bool = True,
    ocr_engine: str = "auto",
    ffmpeg_exe: str = "",
) -> Dict[str, Any]:
    """Detect persistent text/subtitle regions across video frames and return multi-box & primary coordinates."""
    if not video_path or not os.path.exists(video_path):
        return {"detected": False, "source": "missing_video", "mask_boxes": []}

    if not ffmpeg_exe:
        try:
            import reup_pipeline
            ffmpeg_exe = reup_pipeline.get_ffmpeg_exe()
        except Exception:
            ffmpeg_exe = "ffmpeg"

    detect_dir = Path(work_dir) / "sub_detect"
    frames = _extract_sample_frames(video_path, detect_dir, duration_sec=duration_sec, ffmpeg_exe=ffmpeg_exe)
    if not frames:
        return {"detected": False, "source": "no_frames", "mask_boxes": []}

    eng = (ocr_engine or "auto").strip().lower()
    if eng == "easyocr" and use_easyocr:
        ez = _detect_with_easyocr(frames)
        if ez is not None:
            return ez

    if use_gemini:
        sheet = _build_contact_sheet(frames, detect_dir / "contact_sheet.jpg")
        if sheet is not None:
            gem = _detect_with_gemini_vision(sheet)
            if gem is not None:
                if gem.get("detected"):
                    return gem
                # If Gemini said no text/subtitle at all, still double-check local EasyOCR once if requested
                if not use_easyocr:
                    return gem

    if eng != "easyocr" and use_easyocr:
        ez = _detect_with_easyocr(frames)
        if ez is not None:
            return ez

    heur = _detect_with_opencv_heuristic(frames)
    if heur is not None:
        return heur

    pil_heur = _detect_with_pillow_heuristic(frames)
    if pil_heur is not None:
        return pil_heur

    return {"detected": False, "source": "none_found", "mask_boxes": []}
