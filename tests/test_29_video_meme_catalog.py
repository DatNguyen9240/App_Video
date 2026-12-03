import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))


def test_no_legacy_gif_memes_remain():
    memes_dir = ROOT / "assets" / "memes"
    gifs = list(memes_dir.glob("*.gif")) if memes_dir.is_dir() else []
    assert gifs == [], f"Legacy GIF memes still exist: {gifs}"


def test_video_meme_catalog_and_context_picker():
    import meme_sound_manager

    catalog = meme_sound_manager.list_memes_with_audio()
    assert len(catalog) >= 150
    assert all(m["is_video"] is True for m in catalog)
    assert all(m["filename"].endswith(".mp4") for m in catalog)
    assert all(not m["filename"].endswith(".gif") for m in catalog)

    sad_pick = meme_sound_manager.pick_meme_with_audio(
        emotion="sad",
        keywords="khóc thét mất tiền toang rồi huhu 😭",
        require_audio=True,
    )
    assert sad_pick is not None
    assert sad_pick["has_audio"] is True

    # Verify /api/memes & /api/meme/<filename> serve MP4 cleanly
    import app_ui

    client = app_ui.app.test_client()
    r_list = client.get("/api/memes")
    assert r_list.status_code == 200
    payload = r_list.get_json()
    assert payload["success"] is True
    assert len(payload["memes"]) == len(catalog)

    first_file = payload["memes"][0]["filename"]
    r_vid = client.get(f"/api/meme/{first_file}")
    assert r_vid.status_code == 200
    r_vid.close()

    r_set = client.get("/api/settings")
    assert r_set.status_code == 200
    assert "meme_volume" in r_set.get_json()
