import importlib
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def test_bg_drive_sync_matches_category_and_caches_in_tmp(tmp_path):
    import bg_drive_sync

    assert bg_drive_sync.DEFAULT_BG_DRIVE_FOLDER_ID == "1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4"
    fake_drive_files = [
        {"drive_id": "1abc123456789012345", "name": "kinetic_sand_satisfying_loop.mp4"},
        {"drive_id": "1def123456789012345", "name": "wireframe_grid_base.mp4"},
    ]

    def fake_dl(fid, dest):
        dest.write_bytes(b"\x00" * 20000)
        return True

    with patch.object(bg_drive_sync, "load_bg_manifest", return_value={"items": []}), \
         patch.object(bg_drive_sync, "list_drive_bg_files", return_value=fake_drive_files), \
         patch.object(bg_drive_sync, "_download_drive_bg_file", side_effect=fake_dl):
        out = bg_drive_sync.fetch_background_from_drive("kinetic_sand", cache_dir=tmp_path)

    assert out is not None
    assert Path(out).name == "kinetic_sand_satisfying_loop.mp4"
    assert Path(out).exists()


def test_bg_drive_sync_randomizes_within_tag_across_manifest(tmp_path):
    import bg_drive_sync

    fake_manifest = {
        "items": [
            {"drive_id": "id_mc_1", "drive_file_id": "id_mc_1", "filename": "bg_gameplay_minecraft_parkour_01.mp4", "category": "gameplay_minecraft", "tags": ["minecraft", "gameplay"]},
            {"drive_id": "id_mc_2", "drive_file_id": "id_mc_2", "filename": "bg_gameplay_minecraft_parkour_02.mp4", "category": "gameplay_minecraft", "tags": ["minecraft", "gameplay"]},
        ]
    }
    # Pre-populate clip 01 in cache; sync should still pick clip 02 when random.choice selects it
    (tmp_path / "bg_gameplay_minecraft_parkour_01.mp4").write_bytes(b"\x01" * 20000)

    def fake_dl(fid, dest):
        dest.write_bytes(b"\x02" * 20000)
        return True

    with patch.object(bg_drive_sync, "load_bg_manifest", return_value=fake_manifest), \
         patch.object(bg_drive_sync.random, "choice", side_effect=lambda seq: seq[-1]), \
         patch.object(bg_drive_sync, "_download_drive_bg_file", side_effect=fake_dl):
        out = bg_drive_sync.fetch_background_from_drive("gameplay_minecraft", cache_dir=tmp_path)

    assert out is not None
    assert Path(out).name == "bg_gameplay_minecraft_parkour_02.mp4"
    assert Path(out).exists()


def test_thumbnail_prompt_is_no_text_and_renders_viral_poster(tmp_path):
    import thumbnail_ai
    from PIL import Image

    vars_dict = thumbnail_ai._default_variables("Nhân viên Winmart+ khóc thét vì hóa đơn dài")
    prompt = thumbnail_ai.build_thumbnail_prompt(vars_dict)
    assert "STRICTLY NO text" in prompt
    assert "35mm" in prompt

    # Render composite using a fake AI base image + real Cheems sticker + Vietnamese headlines
    fake_base = tmp_path / "base.jpg"
    Image.new("RGB", (1080, 1920), (45, 55, 72)).save(fake_base, "JPEG")
    out_jpg = str(tmp_path / "thumb_viral.jpg")
    ok = thumbnail_ai.render_styled_fallback_thumbnail(
        out_jpg,
        {
            "headline_top": "NHÂN VIÊN WINMART+",
            "headline_bottom": "ĐÃ TRẢI QUA GÌ?!",
            "meme_choice": "Cheems — sad Shiba Inu",
        },
        ai_base_bytes=fake_base.read_bytes(),
    )
    assert ok is True
    with Image.open(out_jpg) as im:
        assert im.size == (1080, 1920)
