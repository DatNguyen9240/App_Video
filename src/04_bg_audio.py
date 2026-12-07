"""
MODULE 4: QUẢN LÝ VIDEO NỀN & HIỆU ỨNG ÂM THANH (BG & SFX Manager)
=====================================================================
Chức năng:
  - TẠO HIỆU ỨNG ĐƯỜNG HẦM VÔ CỰC (3D INFINITY TUNNEL / WORMHOLE)
    -> Hiệu ứng thôi miên cực cuốn hút, chuẩn xu hướng TikTok / Reels!
  - Cắt video nền Minecraft Parkour nếu người dùng thích dạng gameplay
  - Tạo nền màu Gradient chuyển động mượt mà
  - Ghép giọng đọc + Hiệu ứng âm thanh meme (laugh, boom, ting, bruh)
  - Trộn nhạc nền lofi nhẹ nhàng
"""

import os
import random
import re
import shutil
import subprocess
import sys
from PIL import Image, ImageDraw

SRC_DIR      = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SRC_DIR)
import config as config_mod

BASE_DIR     = os.path.dirname(SRC_DIR)
ASSETS_DIR   = os.path.join(BASE_DIR, "assets")
BG_DIR       = os.path.join(ASSETS_DIR, "backgrounds")
SFX_DIR      = os.path.join(ASSETS_DIR, "sfx")
OUT_DIR      = os.path.join(BASE_DIR, "output")

INFINITY_BASE_FILE = os.path.join(BG_DIR, "infinity_base.mp4")

# BỘ BẢNG MÀU ĐƯỜNG HẦM VÔ CỰC (3D INFINITY TUNNEL)
INFINITY_THEMES = {
    "neon": {
        "name": "🌀 Cyberpunk Neon Tunnel (Xanh Cyan - Tím Dạ Quang)",
        "bg": (6, 5, 16),
        "center_rgb": (30, 240, 255),
        "edge_rgb": (230, 30, 250),
    },
    "dark": {
        "name": "🌑 Dark Mirror Room (Gương vô cực LED xám sang trọng)",
        "bg": (5, 5, 8),
        "center_rgb": (180, 190, 210),
        "edge_rgb": (60, 65, 85),
    },
    "gold": {
        "name": "✨ Golden Matrix (Đường hầm Vàng Kim quyền lực)",
        "bg": (12, 8, 4),
        "center_rgb": (255, 230, 120),
        "edge_rgb": (240, 120, 20),
    }
}


def get_ffmpeg_exe() -> str:
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def run_ffmpeg(*args) -> subprocess.CompletedProcess:
    exe = get_ffmpeg_exe()
    cmd = [exe, "-y"] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"Lỗi FFmpeg:\n{result.stderr[-1000:]}")
    return result


def get_media_duration(filepath: str) -> float:
    exe = get_ffmpeg_exe()
    result = subprocess.run([exe, "-i", filepath], capture_output=True, text=True)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def generate_solid_fallback_background(duration_sec: float, output_path: str, color_hex: str = "0x111913") -> str:
    """Minimal static dark FFmpeg canvas used ONLY when Drive & local caches are unavailable."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    exe = get_ffmpeg_exe()
    cmd = [
        exe, "-y",
        "-f", "lavfi",
        "-i", f"color=c={color_hex}:s=1080x1920:r=30",
        "-t", f"{max(1.0, float(duration_sec)):.2f}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        output_path,
    ]
    subprocess.run(cmd, capture_output=True, text=True)
    return output_path


def ensure_infinity_base_loop(theme: str = "neon") -> str:
    """Deprecated alias: resolves a real Drive background or minimal solid fallback (no procedural spam)."""
    try:
        import bg_drive_sync
        drv = bg_drive_sync.fetch_background_from_drive("random_gameplay")
        if drv and os.path.exists(drv):
            return drv
    except Exception:
        pass
    out_p = os.path.join(OUT_DIR, "bg_fallback_dark.mp4")
    if not os.path.exists(out_p):
        generate_solid_fallback_background(5.0, out_p)
    return out_p


def ensure_wireframe_grid_loop() -> str:
    """Deprecated alias: resolves a real Drive gameplay background (no procedural wireframe MP4)."""
    return ensure_infinity_base_loop("neon")


def generate_wireframe_grid_background(duration_sec: float, output_path: str) -> str:
    """Route legacy wireframe_grid requests to real Drive random gameplay backgrounds."""
    return cut_background_video(duration_sec, output_path, category="random_gameplay")


def generate_infinity_background(duration_sec: float, output_path: str, theme: str = "neon") -> str:
    """Route legacy infinity background requests to real Drive backgrounds or clean solid fallback."""
    return cut_background_video(duration_sec, output_path, category="random_gameplay")


def cut_background_video(duration_sec: float, output_path: str, bg_video_path: str = None, category: str = None) -> str:
    """Cắt ngẫu nhiên 1 video từ kho Google Drive (loop mượt nếu clip ngắn hơn duration_sec) chuẩn 9:16 1080x1920."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    if bg_video_path is None:
        # 1. Fetch & randomize from Drive manifest + tmp_bg cache first
        try:
            import bg_drive_sync
            bg_video_path = bg_drive_sync.fetch_background_from_drive(category or "random_gameplay")
        except Exception:
            bg_video_path = None

    if bg_video_path is None:
        cand_dirs = []
        if category:
            cat_dir = os.path.join(BG_DIR, category)
            if os.path.exists(cat_dir):
                cand_dirs.append(cat_dir)
        cand_dirs.append(BG_DIR)

        all_videos = []
        for d in cand_dirs:
            if os.path.exists(d):
                all_videos.extend([
                    os.path.join(d, f) for f in os.listdir(d)
                    if f.lower().endswith((".mp4", ".mkv", ".mov", ".webm")) and "base" not in f.lower()
                ])
        if all_videos:
            bg_video_path = random.choice(all_videos)

    if bg_video_path and os.path.exists(bg_video_path):
        print(f"  🎬 Dùng video nền ({category or 'drive'}): {os.path.basename(bg_video_path)}")
        total_duration = get_media_duration(bg_video_path)
        dur_req = max(1.0, float(duration_sec))
        vf_expr = "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920:flags=lanczos,eq=brightness=-0.04:contrast=1.05"
        if total_duration > 0.5 and total_duration < (dur_req + 0.5):
            print(f"     Lặp clip ({total_duration:.1f}s) đủ {dur_req:.1f}s")
            run_ffmpeg(
                "-stream_loop", "-1",
                "-i", bg_video_path,
                "-t", f"{dur_req:.2f}",
                "-vf", vf_expr,
                "-an",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "18",
                "-pix_fmt", "yuv420p",
                output_path,
            )
        else:
            max_start = max(0.0, total_duration - dur_req - 0.5)
            start_sec = random.uniform(0.0, max_start) if max_start > 0 else 0.0
            print(f"     Cắt từ {start_sec:.1f}s đến {start_sec + dur_req:.1f}s ({dur_req:.1f}s)")
            run_ffmpeg(
                "-ss", f"{start_sec:.2f}",
                "-t", f"{dur_req:.2f}",
                "-i", bg_video_path,
                "-vf", vf_expr,
                "-an",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "18",
                "-pix_fmt", "yuv420p",
                output_path,
            )
    else:
        generate_solid_fallback_background(duration_sec, output_path)

    print(f"  [✓] Video nền sẵn sàng: {output_path}")
    return output_path


def generate_split_screen_background(duration_sec: float, output_path: str) -> str:
    """Lấy ngẫu nhiên 1 video từ Tag `split_gameplay` trong kho Drive (cắt & loop chuẩn 9:16)."""
    return cut_background_video(duration_sec, output_path, category="split_gameplay")


def generate_gradient_background(duration_sec: float, output_path: str, theme: str = "cyber") -> str:
    """Fallback tĩnh gọn nhẹ nếu người dùng không dùng video nền Drive."""
    color_hex = "0x111913" if theme == "cyber" else "0x160e0a"
    return generate_solid_fallback_background(duration_sec, output_path, color_hex=color_hex)


def prepare_background(duration_sec: float, output_path: str, mode: str = "random_gameplay", theme: str = "neon") -> str:
    """Chuẩn bị video nền thật theo Tag từ kho Google Drive (random mọi clip cùng tag)."""
    m = (mode or "random_gameplay").strip().lower()
    if m in ("random_all", "random", "auto"):
        return cut_background_video(duration_sec, output_path, category="random_all")
    if m in ("random_gameplay", "gameplay", "video", "parkour", "wireframe", "wireframe_grid", "threads_split_meme", "infinity", "infinity_neon", "infinity_dark", "infinity_gold"):
        return cut_background_video(duration_sec, output_path, category="random_gameplay")
    if m in ("split", "split_gameplay", "split_screen"):
        return cut_background_video(duration_sec, output_path, category="split_gameplay")
    if m in ("gradient_cyber", "cyber", "gradient_lofi", "lofi"):
        mapped = "city" if "cyber" in m else "forest"
        return cut_background_video(duration_sec, output_path, category=mapped)
    return cut_background_video(duration_sec, output_path, category=m)


def compute_perceptual_meme_gain(meme_vol: float) -> float:
    """Convert linear UI slider fraction (0.0..1.5) to psychoacoustic audio gain.

    Raw meme MP4s from TikTok/CapCut are brickwall-mastered (~ -6 LUFS vs TTS at ~ -16 LUFS),
    and human loudness perception follows a power curve rather than linear amplitude.
    """
    v = max(0.0, float(meme_vol or 0.0))
    if v <= 0.01:
        return 0.0
    if v <= 1.0:
        return round((v ** 1.65) * 0.65, 4)
    return round((v ** 1.30) * 0.65, 4)


def build_mixed_audio_with_sfx(audio_sequence: list[str], output_path: str, bg_music_path: str = None, overlay_sfx: list[dict] = None, bg_volume: float = None) -> str:
    """
    Nối tuần tự các file âm thanh (giọng đọc + hiệu ứng âm thanh meme SFX)
    và trộn nhạc nền lofi nhẹ. Đảm bảo an toàn 100% trước file hỏng.
    Hỗ trợ lồng ghép hiệu ứng âm thanh Foley chuyển cảnh (Whoosh, Pop, Camera shutter) đồng bộ timeline.
    Hỗ trợ tùy chỉnh âm lượng nhạc nền và Dynamic Ducking tự nhiên.
    """
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    audio_dir = os.path.join(OUT_DIR, "audio")
    voice_sfx_merged = os.path.join(audio_dir, "_voice_sfx_merged.mp3")
    exe = get_ffmpeg_exe()

    # Kiểm định từng file âm thanh trước khi đưa vào concat
    valid_sequence = []
    for path in audio_sequence:
        if path and os.path.exists(path) and os.path.getsize(path) > 100:
            chk = subprocess.run([exe, "-i", path, "-f", "null", "-"], capture_output=True)
            if chk.returncode == 0:
                valid_sequence.append(path)
            else:
                print(f"  ⚠️ File audio {os.path.basename(path)} không hợp lệ, đang tự động sửa...")
                # Thử tự động chuẩn hóa bằng FFmpeg
                fix_path = path + ".fix.mp3"
                fix_res = subprocess.run([exe, "-y", "-i", path, "-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", fix_path], capture_output=True)
                if fix_res.returncode == 0 and os.path.exists(fix_path):
                    shutil.move(fix_path, path)
                    valid_sequence.append(path)

    if not valid_sequence:
        # Nếu không có audio nào, tạo audio im lặng 3s
        run_ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3", voice_sfx_merged)
        valid_sequence = [voice_sfx_merged]

    cmd = []
    filter_parts = []
    for i, path in enumerate(valid_sequence):
        cmd.extend(["-i", path])
        filter_parts.append(f"[{i}:a]aformat=sample_rates=44100:channel_layouts=stereo[a{i}]")

    concat_inputs = "".join(f"[a{i}]" for i in range(len(valid_sequence)))
    filter_parts.append(f"{concat_inputs}concat=n={len(valid_sequence)}:v=0:a=1[out]")

    run_ffmpeg(
        *cmd,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[out]",
        "-c:a", "libmp3lame",
        "-q:a", "2",
        voice_sfx_merged
    )

    # Chèn hiệu ứng âm thanh chuyển cảnh Foley (Whoosh, Pop, Camera shutter) & âm thanh Video Meme
    if overlay_sfx:
        def _has_audio_track(fpath: str) -> bool:
            low = fpath.lower()
            if low.endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg")):
                return True
            try:
                p = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", fpath],
                    capture_output=True, text=True, timeout=6
                )
                return bool((p.stdout or "").strip())
            except Exception:
                return True

        valid_overlays = [
            item for item in overlay_sfx
            if item.get("file") and os.path.exists(item["file"]) and _has_audio_track(item["file"])
        ]
        if valid_overlays:
            foley_cmd = [exe, "-y", "-i", voice_sfx_merged]
            foley_filters = []
            for j, item in enumerate(valid_overlays):
                if item.get("loop"):
                    foley_cmd.extend(["-stream_loop", "-1", "-i", item["file"]])
                else:
                    foley_cmd.extend(["-i", item["file"]])
                delay_ms = max(0, int(item.get("time", 0.0) * 1000))
                raw_vol = float(item.get("vol", 0.35))
                is_meme_item = bool(item.get("is_meme"))
                vol = compute_perceptual_meme_gain(raw_vol) if is_meme_item else raw_vol
                max_dur = item.get("max_dur")
                trim_chain = ""
                if max_dur and float(max_dur) > 0.25:
                    md = float(max_dur)
                    fade_st = max(0.05, md - 0.15)
                    trim_chain = f"atrim=0:{md:.2f},asetpts=PTS-STARTPTS,afade=t=out:st={fade_st:.2f}:d=0.15,"
                tame_chain = "acompressor=threshold=-16dB:ratio=3.5:attack=5:release=60," if is_meme_item else ""
                foley_filters.append(f"[{j+1}:a]{trim_chain}aformat=sample_rates=44100:channel_layouts=stereo,{tame_chain}volume={vol},adelay={delay_ms}|{delay_ms}[ov{j}]")
            ov_streams = "".join(f"[ov{j}]" for j in range(len(valid_overlays)))
            # QUAN TRỌNG: normalize=0 giữ nguyên 100% âm lượng giọng đọc, kèm alimiter ngăn ngừa triệt để méo rè/clipping
            foley_filters.append(f"[0:a]{ov_streams}amix=inputs={1+len(valid_overlays)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=-1.0dB:attack=5:release=50[v_foley]")
            foley_out = os.path.join(audio_dir, "_voice_foley_merged.mp3")
            foley_cmd.extend(["-filter_complex", ";".join(foley_filters), "-map", "[v_foley]", "-c:a", "libmp3lame", "-b:a", "192k", foley_out])
            res_foley = subprocess.run(foley_cmd, capture_output=True)
            if res_foley.returncode == 0 and os.path.exists(foley_out):
                voice_sfx_merged = foley_out
                print(f"  ✨ Đã lồng ghép {len(valid_overlays)} hiệu ứng âm thanh Foley (Whoosh/Pop/Camera) chuyển cảnh cực sống động!")

    temp_pre_master = os.path.join(audio_dir, "_temp_pre_master.mp3")
    if bg_music_path and os.path.exists(bg_music_path):
        cfg = config_mod.load_config()
        pacing = cfg.get("emotional_pacing", {})
        if bg_volume is not None:
            bg_vol = float(bg_volume)
        else:
            bg_vol = pacing.get("bgm_volume_normal", 0.60)
        bg_vol = max(0.0, min(1.0, bg_vol))

        duck_enabled = pacing.get("enable_bgm_ducking", True)

        if bg_vol > 0.01:
            print(f"  🎵 Trộn nhạc nền êm dịu (volume={bg_vol:.2f}, ducking={duck_enabled}): {os.path.basename(bg_music_path)}")

            if duck_enabled:
                # Dynamic ducking qua sidechaincompress:
                # highpass=f=80 cắt dải siêu trầm gây rung ù tai
                # lowpass=f=9500 giữ âm sắc piano/lofi ấm áp, mộc mạc
                # threshold=0.08, ratio=1.8: giảm vừa phải để BGM vẫn nghe rõ ràng du dương dưới nền giọng đọc
                # attack=30ms, release=750ms: chuyển tiếp nhịp nhàng, êm ái
                filter_str = (
                    f"[1:a]highpass=f=80,lowpass=f=9500,volume={bg_vol:.3f}[bg];"
                    f"[0:a]asplit=2[v_main][v_side];"
                    f"[bg][v_side]sidechaincompress=threshold=0.08:ratio=1.8:attack=30:release=750[ducked_bg];"
                    f"[v_main][ducked_bg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[out]"
                )
            else:
                filter_str = f"[1:a]highpass=f=80,lowpass=f=9500,volume={(bg_vol * 0.90):.3f}[bg];[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[out]"

            run_ffmpeg(
                "-i", voice_sfx_merged,
                "-stream_loop", "-1",
                "-i", bg_music_path,
                "-filter_complex", filter_str,
                "-map", "[out]",
                "-c:a", "libmp3lame",
                "-b:a", "192k",
                temp_pre_master
            )
        else:
            shutil.copy(voice_sfx_merged, temp_pre_master)
    else:
        shutil.copy(voice_sfx_merged, temp_pre_master)

    # MASTERING ÂM THANH CHUẨN TIKTOK/REELS:
    # Áp dụng peak limiter trong suốt để bảo vệ chống méo rè (clipping), không nén bẹp tiếng
    try:
        run_ffmpeg(
            "-i", temp_pre_master,
            "-af", "alimiter=limit=-1.0dB:attack=5:release=50",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            output_path
        )
        if os.path.exists(temp_pre_master):
            try: os.remove(temp_pre_master)
            except OSError: pass
    except Exception as e:
        print(f"  ⚠️ Limiter fallback: {e}")
        shutil.copy(temp_pre_master, output_path)

    print(f"  [✓] Audio tổng Studio Mastered (Clean Limiter -1.0dB): {output_path}")

    print(f"  [✓] Audio tổng (đã có SFX meme): {output_path}")
    return output_path


def get_satisfying_video_path(category: str = "puzzle") -> str:
    """
    Lấy video thỏa mãn thị giác (Ghép hình, Ăn uống/Mukbang, Cắt xà phòng ASMR, Gameplay).
    Ủy quyền cho satisfying_manager xử lý thư viện chuyên sâu và tự động đổi mới liên tục.
    """
    try:
        import satisfying_manager
        return satisfying_manager.get_satisfying_video_path(category)
    except Exception:
        pass

    sat_dir = os.path.join(ASSETS_DIR, "satisfying")
    cat = (category or "puzzle").lower()
    if cat == "random":
        valid_cats = ["puzzle", "food", "asmr", "gameplay", "hypnotic"]
        cat = random.choice(valid_cats)

    target_dir = os.path.join(sat_dir, cat)
    if os.path.exists(target_dir):
        files = [os.path.join(target_dir, f) for f in os.listdir(target_dir) if f.lower().endswith((".mp4", ".mov", ".mkv", ".webm")) and os.path.getsize(os.path.join(target_dir, f)) > 100000]
        if files:
            return random.choice(files)

    # Fallback kiểm tra assets/backgrounds/<cat>
    bg_cand = os.path.join(BG_DIR, cat)
    if os.path.exists(bg_cand):
        files = [os.path.join(bg_cand, f) for f in os.listdir(bg_cand) if f.lower().endswith((".mp4", ".mov", ".mkv", ".webm"))]
        if files:
            return random.choice(files)

    try:
        import bg_drive_sync
        drv = bg_drive_sync.fetch_background_from_drive(cat)
        if drv and os.path.exists(drv):
            return drv
    except Exception:
        pass

    return os.path.join(BG_DIR, "input.mp4")


if __name__ == "__main__":
    out_test = os.path.join(OUT_DIR, "test_infinity_out.mp4")
    generate_infinity_background(5.0, out_test, "neon")
    print(f"Test infinity background OK: {out_test}")
