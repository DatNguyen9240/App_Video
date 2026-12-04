"""Automatic subtitle band detector for Reup Studio (Gemini Vision + OpenCV heuristic fallback)."""

from __future__ import annotations

import json
import math
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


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
    """Combine up to 4 frames into a single 2x2 contact sheet with Y% guide ticks."""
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
            # Draw subtle horizontal ruler ticks at 60%, 70%, 80%, 90% on each tile
            for pct in (0.60, 0.70, 0.80, 0.90):
                yy = int(y0 + h * pct)
                draw.line([(x0 + w - 42, yy), (x0 + w, yy)], fill=(255, 80, 80), width=2)
                draw.text((x0 + w - 40, max(y0, yy - 12)), f"{int(pct * 100)}%", fill=(255, 220, 80))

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


def _detect_with_gemini_vision(sheet_path: Path) -> Optional[Dict[str, Any]]:
    """Ask Gemini Flash to locate the burned-in subtitle band on the contact sheet."""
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
        "Inspect this 2x2 grid of frames from a video (red/yellow ticks on the right edge of each frame mark 60%, 70%, 80%, 90% height).\n"
        "Determine if there are burned-in subtitles/captions in the lower half of the frames.\n"
        "Return STRICT JSON only:\n"
        '{"has_subtitle": true/false, "y_top_percent": 0.72, "y_bottom_percent": 0.86, "confidence": 0.9}\n'
        "Rules: y_top_percent and y_bottom_percent are fractions of frame height (0.0=top, 1.0=bottom) covering ALL burned-in subtitle lines with small padding. "
        "If no burned-in subtitles exist, set has_subtitle=false."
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
                    if not isinstance(data, dict) or not data.get("has_subtitle"):
                        return {"detected": False, "source": "gemini_vision", "confidence": float(data.get("confidence") or 0.7)}
                    y_top = float(data.get("y_top_percent") or 0.0)
                    y_bot = float(data.get("y_bottom_percent") or 0.0)
                    if 0.35 <= y_top < y_bot <= 0.98:
                        height_pct = max(0.10, min(0.36, (y_bot - y_top) + 0.045))
                        y_pct = max(0.35, min(0.88, y_top - 0.025))
                        return {
                            "detected": True,
                            "source": "gemini_vision",
                            "mask_y_percent": round(y_pct, 3),
                            "mask_height_percent": round(height_pct, 3),
                            "confidence": round(min(1.0, max(0.1, float(data.get("confidence") or 0.85))), 2),
                        }
                except Exception:
                    continue
        except Exception:
            continue
    return None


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

    if not boxes or frame_h <= 0:
        return None

    y_centers = sorted((b[1] + b[3]) / 2.0 for b in boxes)
    median_y = y_centers[len(y_centers) // 2]
    filtered = [b for b in boxes if abs(((b[1] + b[3]) / 2.0) - median_y) < frame_h * 0.16]
    if not filtered:
        filtered = boxes

    y1 = max(0, min(b[1] for b in filtered) - int(frame_h * 0.012))
    y2 = min(frame_h, max(b[3] for b in filtered) + int(frame_h * 0.015))
    y_pct = max(0.45, min(0.90, y1 / float(frame_h)))
    h_pct = max(0.06, min(0.32, (y2 - y1) / float(frame_h)))
    return {
        "detected": True,
        "source": "opencv_heuristic",
        "mask_y_percent": round(y_pct, 3),
        "mask_height_percent": round(h_pct, 3),
        "confidence": round(min(1.0, len(filtered) / max(3.0, float(len(frames)))), 2),
    }


def _detect_with_pillow_heuristic(frames: List[Path], crop_bottom_ratio: float = 0.45) -> Optional[Dict[str, Any]]:
    """Pure-Pillow fallback to locate horizontal high-contrast subtitle bands when OpenCV is absent."""
    try:
        from PIL import Image
    except Exception:
        return None

    row_scores: List[float] = []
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
                # Downscale to fast fixed grid preserving vertical proportions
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

    y_pct = max(0.50, min(0.84, (b_top / float(bins)) - 0.06))
    y_end = min(0.97, ((b_bot + 1) / float(bins)) + 0.03)
    h_pct = max(0.16, min(0.35, y_end - y_pct))
    return {
        "detected": True,
        "source": "pillow_heuristic",
        "mask_y_percent": round(y_pct, 3),
        "mask_height_percent": round(h_pct, 3),
        "confidence": round(min(0.95, max(0.35, peak_val * 2.5)), 2),
    }


def detect_subtitle_band(
    video_path: str,
    work_dir: str,
    *,
    duration_sec: float = 0.0,
    use_gemini: bool = True,
    ffmpeg_exe: str = "",
) -> Dict[str, Any]:
    """Detect burned-in subtitle vertical band and return mask_y_percent & mask_height_percent."""
    if not video_path or not os.path.exists(video_path):
        return {"detected": False, "source": "missing_video"}

    if not ffmpeg_exe:
        try:
            import reup_pipeline
            ffmpeg_exe = reup_pipeline.get_ffmpeg_exe()
        except Exception:
            ffmpeg_exe = "ffmpeg"

    detect_dir = Path(work_dir) / "sub_detect"
    frames = _extract_sample_frames(video_path, detect_dir, duration_sec=duration_sec, ffmpeg_exe=ffmpeg_exe)
    if not frames:
        return {"detected": False, "source": "no_frames"}

    if use_gemini:
        sheet = _build_contact_sheet(frames, detect_dir / "contact_sheet.jpg")
        if sheet is not None:
            gem = _detect_with_gemini_vision(sheet)
            if gem is not None:
                return gem

    heur = _detect_with_opencv_heuristic(frames)
    if heur is not None:
        return heur

    pil_heur = _detect_with_pillow_heuristic(frames)
    if pil_heur is not None:
        return pil_heur

    return {"detected": False, "source": "none_found"}
