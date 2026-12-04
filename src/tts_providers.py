"""Multi-engine TTS providers (CapCut TTS, VieNeu-TTS, Edge-TTS) for App_Video.

Provides unified MP3 output (44100Hz Stereo) and clean error reporting so
`03_tts.py` and `reup_pipeline.py` can route and fall back reliably.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests

BASE_DIR = Path(__file__).resolve().parents[1]
VOICES_REF_DIR = BASE_DIR / "assets" / "voices"

CAPCUT_VI_VOICES: List[Dict[str, str]] = [
    {"id": "capcut:BV075_streaming", "name": "🎙️ [CapCut] Thanh Niên Tự Tin (Review Phim)"},
    {"id": "capcut:BV074_streaming", "name": "🎙️ [CapCut] Cô Gái Hoạt Ngôn (Thịnh hành)"},
    {"id": "capcut:multi_female_richgirl_uranus_bigtts", "name": "🎙️ [CapCut] Nữ Review Phim Hot"},
    {"id": "capcut:multi_male_felipe_uranus_bigtts", "name": "🎙️ [CapCut] Giọng Nam Trầm"},
    {"id": "capcut:BV421_vivn_streaming", "name": "🎙️ [CapCut] Nhỏ Ngọt Ngào"},
    {"id": "capcut:multi_female_yangguangnv_uranus_bigtts", "name": "🎙️ [CapCut] Nữ Ban Mai"},
    {"id": "capcut:BV074_streaming_dsp", "name": "🎙️ [CapCut] Giọng Bé Đáng Yêu"},
    {"id": "capcut:BV562_streaming", "name": "🎙️ [CapCut] Nữ Mai Trầm Ấm"},
    {"id": "capcut:multi_female_quanweinv_uranus_bigtts", "name": "🎙️ [CapCut] Nữ Bản Tin 1"},
    {"id": "capcut:BV075_streaming_demon_dsp", "name": "🎙️ [CapCut] Kenny Đại Đế (Biến giọng)"},
]

VIENEU_REF_ALIASES: Dict[str, str] = {
    "hoat_ngon": "hoat_ngon_ref.wav",
    "thanh_nien": "thanh_nien_tu_tin_ref.wav",
    "thanh_nien_tu_tin": "thanh_nien_tu_tin_ref.wav",
}

VIENEU_VOICES: List[Dict[str, str]] = [
    {"id": "vieneu:default", "name": "🧠 [VieNeu] Mặc định tiếng Việt"},
    {"id": "vieneu:thanh_nien", "name": "🧠 [VieNeu] Clone Thanh Niên Tự Tin"},
    {"id": "vieneu:hoat_ngon", "name": "🧠 [VieNeu] Clone Cô Gái Hoạt Ngôn"},
]

FALLBACK_VOICES: List[Dict[str, str]] = [
    {"id": "edge:vi-VN-HoaiMyNeural", "name": "🌸 [Edge-TTS] Hoài My (Nữ miền Nam)"},
    {"id": "edge:vi-VN-NamMinhNeural", "name": "🎙️ [Edge-TTS] Nam Minh (Nam miền Bắc)"},
    {"id": "gtts", "name": "🤖 Chị Google (Meme robot)"},
]


def get_all_tts_voices() -> List[Dict[str, str]]:
    """Return unified list of all CapCut, VieNeu (including custom WAV refs), and fallback voices."""
    voices: List[Dict[str, str]] = []
    seen = set()
    for v in CAPCUT_VI_VOICES:
        if v["id"] not in seen:
            voices.append({**v, "engine": "capcut"})
            seen.add(v["id"])
    for v in VIENEU_VOICES:
        if v["id"] not in seen:
            voices.append({**v, "engine": "vieneu"})
            seen.add(v["id"])
    # Auto-discover any extra .wav reference voices in assets/voices/
    if VOICES_REF_DIR.is_dir():
        known_files = set(VIENEU_REF_ALIASES.values())
        for wav in sorted(VOICES_REF_DIR.glob("*.wav")):
            if wav.name in known_files:
                continue
            vid = f"vieneu:{wav.stem}"
            if vid not in seen:
                pretty = wav.stem.replace("_ref", "").replace("_", " ").title()
                voices.append({"id": vid, "name": f"🧠 [VieNeu] Clone {pretty}", "engine": "vieneu"})
                seen.add(vid)
    for v in FALLBACK_VOICES:
        if v["id"] not in seen:
            voices.append({**v, "engine": "fallback"})
            seen.add(v["id"])
    return voices

LEGACY_TO_CAPCUT_MAP: Dict[str, str] = {
    "nam_hai": "capcut:BV075_streaming",
    "nam_minh": "capcut:BV075_streaming",
    "nam_tram_hai": "capcut:multi_male_felipe_uranus_bigtts",
    "nu_cakhia": "capcut:BV074_streaming",
    "nu_nhinhanh": "capcut:BV421_vivn_streaming",
    "chi_google": "capcut:multi_female_richgirl_uranus_bigtts",
    "hoai_my": "capcut:BV421_vivn_streaming",
}

_vieneu_lock = threading.Lock()
_vieneu_instance = None


def _get_ffmpeg_exe() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _default_standardize_mp3(filepath: str, extra_filter: str = "") -> bool:
    if not os.path.exists(filepath) or os.path.getsize(filepath) < 200:
        return False
    exe = _get_ffmpeg_exe()
    tmp_path = f"{filepath}.std.mp3"
    cmd = [
        exe, "-y", "-i", filepath,
        "-vn", "-ar", "44100", "-ac", "2",
        *(["-af", extra_filter] if extra_filter else []),
        "-c:a", "libmp3lame", "-b:a", "256k",
        tmp_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 400:
        os.replace(tmp_path, filepath)
        return True
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return False


def parse_capcut_rate(rate_str: str) -> str:
    """Convert '+15%' / '-10%' / '+0%' to CapCut float string ('1.15', '0.90', '1.00')."""
    if not rate_str:
        return "1.00"
    clean = str(rate_str).strip().replace("%", "").replace("+", "")
    try:
        val = float(clean)
        speed = max(0.5, min(1.0 + (val / 100.0), 2.0))
        return f"{speed:.2f}"
    except ValueError:
        return "1.00"


def clean_capcut_voice_id(voice: str) -> str:
    """Strip 'capcut:' prefix; default to BV075_streaming."""
    v = (voice or "").strip()
    if not v:
        return "BV075_streaming"
    if v.lower().startswith("capcut:"):
        v = v[7:].strip()
    return v or "BV075_streaming"


def _rate_to_atempo(rate_str: str) -> str:
    speed = float(parse_capcut_rate(rate_str))
    if abs(speed - 1.0) < 0.02:
        return ""
    return f"atempo={speed:.2f}"


def synthesize_capcut_tts(
    text: str,
    output_path: str,
    *,
    voice: str = "capcut:BV075_streaming",
    rate: str = "+0%",
    max_retries: int = 3,
    timeout_sec: float = 45.0,
    extra_filter: str = "",
    standardize_fn: Optional[Callable[..., bool]] = None,
    client_factory: Optional[Callable[[], object]] = None,
) -> bool:
    """Synthesize Vietnamese speech via CapCut TTS API and save standardized MP3."""
    clean_text = (text or "").strip()
    if not clean_text:
        return False

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    if client_factory is None:
        from vendor.capcut_tts_api.client import CapCutClient
        client = CapCutClient()
    else:
        client = client_factory()

    clean_voice = clean_capcut_voice_id(voice)
    speed = parse_capcut_rate(rate)
    std_fn = standardize_fn or _default_standardize_mp3

    last_err = "unknown error"
    tmp_out = f"{output_path}.capcut.{threading.get_ident()}.mp3"
    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            create_res = client.create_tts_task(texts=clean_text, voice=clean_voice, rate=speed)
            tasks = (create_res.get("data") or {}).get("tasks") or []
            if not tasks:
                raise RuntimeError(f"CapCut API returned no tasks: {create_res}")
            task_id = tasks[0]["id"]
            token = tasks[0]["token"]

            speech_url = None
            deadline = time.monotonic() + max(5.0, float(timeout_sec))
            while time.monotonic() < deadline:
                time.sleep(0.45)
                q_res = client.query_tts_task(task_id, token)
                q_tasks = (q_res.get("data") or {}).get("tasks") or []
                if not q_tasks:
                    continue
                st = q_tasks[0].get("status")
                if st in ("succeed", "success"):
                    payload_raw = q_tasks[0].get("payload", "{}")
                    payload = json.loads(payload_raw) if isinstance(payload_raw, str) else payload_raw
                    subs = (payload or {}).get("audio_subtitles") or []
                    if subs and subs[0].get("speech_url"):
                        speech_url = subs[0]["speech_url"]
                        break
                elif st == "failed":
                    raise RuntimeError(f"CapCut task failed: {q_res}")

            if not speech_url:
                raise RuntimeError(f"CapCut task {task_id} timed out without speech_url")

            resp = requests.get(speech_url, timeout=30)
            resp.raise_for_status()
            if len(resp.content) < 400:
                raise RuntimeError(f"CapCut audio too small ({len(resp.content)} bytes)")

            with open(tmp_out, "wb") as f:
                f.write(resp.content)

            if std_fn(tmp_out, extra_filter=extra_filter):
                os.replace(tmp_out, output_path)
                return True
            raise RuntimeError("Standardize MP3 failed for CapCut audio")
        except Exception as exc:
            last_err = str(exc)
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except OSError:
                    pass
            if attempt < max_retries:
                time.sleep(0.9 * attempt)

    print(f"  ⚠️ CapCut TTS lỗi ({clean_voice}): {last_err}")
    return False


def _resolve_vieneu_ref_audio(voice: str) -> Optional[str]:
    v = (voice or "").strip()
    if v.lower().startswith("vieneu:"):
        v = v[7:].strip()
    if not v or v.lower() in ("default", "preset"):
        return None

    alias = VIENEU_REF_ALIASES.get(v.lower())
    candidates = []
    if alias:
        candidates.append(VOICES_REF_DIR / alias)
    for ext in (".wav", ".mp3", ".flac"):
        candidates.append(VOICES_REF_DIR / f"{v}{ext}")
        candidates.append(VOICES_REF_DIR / f"{v}_ref{ext}")

    for cand in candidates:
        if cand.exists() and cand.stat().st_size > 2000:
            return str(cand)
    return None


def _get_vieneu_engine():
    global _vieneu_instance
    if _vieneu_instance is not None:
        return _vieneu_instance
    with _vieneu_lock:
        if _vieneu_instance is not None:
            return _vieneu_instance
        from vieneu import Vieneu
        _vieneu_instance = Vieneu()
        return _vieneu_instance


def synthesize_vieneu_tts(
    text: str,
    output_path: str,
    *,
    voice: str = "vieneu:default",
    rate: str = "+0%",
    extra_filter: str = "",
    standardize_fn: Optional[Callable[..., bool]] = None,
    engine_factory: Optional[Callable[[], object]] = None,
) -> bool:
    """Synthesize Vietnamese speech locally via VieNeu-TTS (supports zero-shot voice cloning)."""
    clean_text = (text or "").strip()
    if not clean_text:
        return False

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    tmp_wav = f"{output_path}.vieneu.wav"
    std_fn = standardize_fn or _default_standardize_mp3

    try:
        tts = engine_factory() if engine_factory is not None else _get_vieneu_engine()
        ref_audio = _resolve_vieneu_ref_audio(voice)
        if ref_audio:
            audio = tts.infer(clean_text, ref_audio=ref_audio)
        else:
            audio = tts.infer(clean_text)
        tts.save(audio, tmp_wav)

        if not os.path.exists(tmp_wav) or os.path.getsize(tmp_wav) < 400:
            raise RuntimeError("VieNeu did not produce valid WAV output")

        atempo = _rate_to_atempo(rate)
        combined_filter = ",".join(f for f in (atempo, extra_filter) if f)
        exe = _get_ffmpeg_exe()
        cmd = [
            exe, "-y", "-i", tmp_wav,
            "-ar", "44100", "-ac", "2",
            *(["-af", combined_filter] if combined_filter else []),
            "-c:a", "libmp3lame", "-b:a", "256k",
            output_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and std_fn(output_path):
            return True
        raise RuntimeError(f"FFmpeg convert VieNeu WAV failed: {(res.stderr or '')[-200:]}")
    except Exception as exc:
        print(f"  ⚠️ VieNeu-TTS lỗi ({voice}): {exc}")
        return False
    finally:
        if os.path.exists(tmp_wav):
            try:
                os.remove(tmp_wav)
            except OSError:
                pass


def synthesize_edge_tts(
    text: str,
    output_path: str,
    *,
    voice: str = "vi-VN-NamMinhNeural",
    rate: str = "+15%",
    pitch: str = "+0Hz",
    extra_filter: str = "",
    standardize_fn: Optional[Callable[..., bool]] = None,
) -> bool:
    """Synthesize speech via Microsoft Edge-TTS in a safe isolated asyncio loop."""
    clean_text = (text or "").strip()
    if not clean_text:
        return False

    clean_voice = (voice or "vi-VN-NamMinhNeural").strip()
    if clean_voice.lower().startswith("edge:"):
        clean_voice = clean_voice[5:].strip()
    if not clean_voice.startswith(("vi-VN-", "en-", "zh-")):
        clean_voice = "vi-VN-HoaiMyNeural" if any(k in clean_voice.lower() for k in ("nu", "female", "hoai", "chi")) else "vi-VN-NamMinhNeural"

    rate_val = (rate or "+15%").strip()
    if not rate_val.endswith("%"):
        rate_val = "+15%"
    if not rate_val.startswith(("+", "-")):
        rate_val = f"+{rate_val}"

    pitch_val = (pitch or "+0Hz").strip()
    if not pitch_val.endswith("Hz"):
        pitch_val = "+0Hz"

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    std_fn = standardize_fn or _default_standardize_mp3
    tmp_edge = f"{output_path}.edge.{threading.get_ident()}.mp3"

    async def _run():
        import edge_tts
        comm = edge_tts.Communicate(clean_text, clean_voice, rate=rate_val, pitch=pitch_val)
        await comm.save(tmp_edge)

    err_holder: List[str] = []

    def _thread_target():
        try:
            asyncio.run(_run())
        except Exception as exc:
            err_holder.append(str(exc))

    t = threading.Thread(target=_thread_target, daemon=True)
    t.start()
    t.join(timeout=45.0)
    try:
        if err_holder:
            print(f"  ⚠️ Edge-TTS lỗi ({clean_voice}): {err_holder[0]}")
            return False
        if os.path.exists(tmp_edge) and os.path.getsize(tmp_edge) > 400:
            if std_fn(tmp_edge, extra_filter=extra_filter):
                os.replace(tmp_edge, output_path)
                return True
        return False
    finally:
        if os.path.exists(tmp_edge):
            try:
                os.remove(tmp_edge)
            except OSError:
                pass
