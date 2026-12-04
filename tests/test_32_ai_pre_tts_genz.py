import importlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def test_clean_for_tts_expands_user_sample_without_abbreviations():
    tts_mod = importlib.import_module("03_tts")
    sample = "Nói xấu mà vẫn chơi chung chứng tỏ ganh tị, t có một đứa bạn đh y z, nói xấu từ đưa này tới đứa khác bắt t phải nghe, t biết nó cũng nói xấu t =)))))"
    out = tts_mod.clean_for_tts(sample)
    assert "tao có một đứa bạn đại học y vậy" in out
    assert "bắt tao phải nghe" in out
    assert "nói xấu tao" in out
    assert "đh" not in out.split()
    assert "z" not in out.split()
    assert "t" not in out.split()
    assert "=)" not in out


def test_clean_for_tts_expands_time_distance_money_and_genz_slang():
    tts_mod = importlib.import_module("03_tts")
    sample = "Hqua lúc 12h-1h, mn đi 1km rồi 6-700m vs nyc, ko đc lấy 500k đâu cx bth r"
    out = tts_mod.clean_for_tts(sample)
    assert "Hôm qua" in out or "hôm qua" in out.lower()
    assert "12 giờ đến 1 giờ" in out
    assert "mọi người" in out
    assert "1 ki lô mét" in out
    assert "6 đến 700 mét" in out
    assert "với" in out
    assert "người yêu cũ" in out
    assert "không" in out
    assert "được" in out
    assert "500 nghìn" in out
    assert "cũng" in out
    assert "bình thường" in out
    assert "rồi" in out


def test_prepare_script_for_tts_ai_uses_gemini_and_falls_back_cleanly():
    tts_mod = importlib.import_module("03_tts")
    items = [
        {"key": "post", "text": "Sự tích cây tre Trump đốt"},
        {"key": "comment_1", "text": "t có đứa bạn đh y z, nói xấu từ đưa này tới đứa khác =)))"},
    ]

    class _FakeResp:
        text = json.dumps({
            "post": "Sự tích cây tre trăm đốt",
            "comment_1": "tao có đứa bạn đại học y vậy, nói xấu từ đứa này tới đứa khác",
        }, ensure_ascii=False)

    class _FakeModels:
        def generate_content(self, **kwargs):
            return _FakeResp()

    class _FakeClient:
        def __init__(self, **kwargs):
            self.models = _FakeModels()

    with patch.object(tts_mod, "_load_gemini_keys_for_tts", return_value=["fake-key"]), \
         patch("google.genai.Client", _FakeClient):
        res, meta = tts_mod.prepare_script_for_tts_ai(items, return_meta=True)

    assert meta["engine"] == "gemini_ai"
    assert res["post"] == "Sự tích cây tre trăm đốt"
    assert "từ đứa này tới đứa khác" in res["comment_1"]

    # Fallback when no keys are available still expands Gen Z abbreviations offline
    with patch.object(tts_mod, "_load_gemini_keys_for_tts", return_value=[]):
        res_fb, meta_fb = tts_mod.prepare_script_for_tts_ai(items, return_meta=True)
    assert meta_fb["engine"] == "rule_fallback"
    assert "tao có đứa bạn đại học y vậy" in res_fb["comment_1"]


def test_api_tts_prepare_script_endpoint():
    import app_ui

    client = app_ui.app.test_client()
    with patch.object(app_ui.tts_mod, "_load_gemini_keys_for_tts", return_value=[]):
        resp = client.post("/api/tts/prepare_script", json={
            "post_content": "Hqua t đi 1km lúc 12h-1h",
            "comments": [{"text": "ko đc đâu b ơi, cx bth r"}],
        })
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert "tao đi 1 ki lô mét" in data["post_tts_text"]
    assert "12 giờ đến 1 giờ" in data["post_tts_text"]
    assert "không được" in data["comment_tts_texts"][0]
    assert "cũng bình thường rồi" in data["comment_tts_texts"][0]
