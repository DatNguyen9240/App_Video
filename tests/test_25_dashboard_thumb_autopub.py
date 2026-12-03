import importlib
import io
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def test_fixed_sidebar_css():
    css = (ROOT / "static" / "css" / "dashboard_theme.css").read_text(encoding="utf-8")
    assert "position: fixed;" in css
    assert "margin-left: 256px;" in css


def test_threads_split_meme_full_size_and_sfx_keys(tmp_path):
    p05 = importlib.import_module("05_pipeline")

    post_png = tmp_path / "post.png"
    post_png.write_bytes(b"png")
    post_mp3 = tmp_path / "post.mp3"
    post_mp3.write_bytes(b"mp3")

    old_cards = p05.CARDS_DIR
    p05.CARDS_DIR = str(tmp_path)
    try:
        post_obj = SimpleNamespace(content="Bài test meme full size và âm thanh", meme_file="", comments=[])
        timing = {"post": {"path": str(post_mp3), "duration_ms": 6000}, "comments": []}
        timeline, _aseq, overlay_sfx, _tot, _arc = p05._build_threads_split_meme_timeline(post_obj, timing)
        meme_clips = [t for t in timeline if t.get("type") == "threads_split_meme_clip"]
        assert len(meme_clips) >= 1
        assert "height" not in meme_clips[0]
        assert int(meme_clips[0]["max_height"]) >= 360
        assert meme_clips[0]["x"] == "(W-w)/2"
        if overlay_sfx:
            assert "file" in overlay_sfx[0]
            assert "time" in overlay_sfx[0]
            assert "vol" in overlay_sfx[0]
    finally:
        p05.CARDS_DIR = old_cards


def test_thumbnail_ai_prompt_and_fallback(tmp_path, monkeypatch):
    import thumbnail_ai
    from PIL import Image

    monkeypatch.setattr(thumbnail_ai, "_get_gemini_keys", lambda: [])
    vars_dict = thumbnail_ai.extract_thumbnail_variables("Rốt cuộc thì nhân viên Winmart+ đã trải qua những gì vậy?")
    prompt = thumbnail_ai.build_thumbnail_prompt(vars_dict)
    assert "PHOTOREALISTIC" in prompt
    assert "{{" not in prompt

    out_jpg = tmp_path / "thumbnail.jpg"

    def fake_fb(dest):
        Image.new("RGB", (1080, 1920), (30, 40, 50)).save(dest, format="JPEG")

    res = thumbnail_ai.generate_gemini_thumbnail("Test post", str(out_jpg), fallback_card_fn=fake_fb)
    assert res["ok"] is True
    assert res["source"] == "fallback_card"
    assert out_jpg.exists() and out_jpg.stat().st_size > 500


def test_dashboard_autopub_and_folder_security():
    import app_ui

    client = app_ui.app.test_client()
    html = client.get("/").get_data(as_text=True)
    assert "Account Pool &amp; Đăng Đa Kênh" in html
    assert "Member Tool &amp; Cookie Crawl" in html
    assert "Mở Thư Mục Output" in html

    ov = client.get("/api/dashboard/overview")
    assert ov.status_code == 200
    data = ov.get_json()["overview"]
    assert "recent_outputs" in data
    assert "active_tasks" in data
    assert "autopub_online" in data

    bad_dir = client.post("/api/open_output_folder", json={"folder": "../../Windows"})
    assert bad_dir.status_code == 400

    hp = client.get("/api/autopub/health")
    assert hp.status_code == 200
    assert "online" in hp.get_json()
