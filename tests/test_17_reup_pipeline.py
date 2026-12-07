"""
Test Case Suite 17: Reup & Crawl Pipeline (src/reup_pipeline.py & app_ui.py)
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, SRC_DIR)

import _loader

reup_mod = _loader.load_module("reup_pipeline", os.path.join(SRC_DIR, "reup_pipeline.py"))


class TestReupPipeline(unittest.TestCase):
    def test_crawl_video_links_parses_ytdlp_json(self):
        fake_stdout = json.dumps({
            "extractor_key": "YoutubeTab",
            "uploader": "DemoChannel",
            "entries": [
                {
                    "id": "abc123",
                    "title": "Test Short Video",
                    "url": "abc123",
                    "duration": 42,
                    "thumbnails": [{"url": "https://img.example.com/1.jpg"}],
                    "view_count": 1200,
                }
            ],
        })
        mock_proc = MagicMock(returncode=0, stdout=fake_stdout, stderr="")
        with patch("subprocess.run", return_value=mock_proc):
            items = reup_mod.crawl_video_links("https://www.youtube.com/@demo/shorts", limit=5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(items[0]["duration_str"], "0:42")
        self.assertEqual(items[0]["platform"], "YouTube")

    def test_write_reup_ass_subtitles_creates_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = os.path.join(tmp, "test.ass")
            segs = [
                {"start_ms": 0, "end_ms": 2500, "vi_text": "Xin chào các bạn đến với câu chuyện hôm nay"},
                {"start_ms": 2700, "end_ms": 5000, "vi_text": "Cú lật kèo cực gắt ở phút cuối"},
            ]
            out = reup_mod.write_reup_ass_subtitles(segs, ass_path, video_title="Bí ẩn lịch sử")
            self.assertTrue(os.path.exists(out))
            content = open(out, "r", encoding="utf-8").read()
            self.assertIn("Dialogue: 1,", content)
            self.assertIn("Dialogue: 0,0:00:00.00,0:00:02.50", content)

    def test_flask_reup_endpoints_validation_and_crawl(self):
        os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
        import app_ui
        client = app_ui.app.test_client()

        resp_empty = client.post("/api/reup/crawl", json={"query": ""})
        self.assertEqual(resp_empty.status_code, 400)

        with patch.object(reup_mod, "crawl_video_links", return_value=[{"id": "1", "title": "V1", "url": "https://youtu.be/1"}]):
            with patch.object(app_ui, "load_mod", return_value=reup_mod):
                resp_ok = client.post("/api/reup/crawl", json={"query": "test", "limit": 5})
                self.assertEqual(resp_ok.status_code, 200)
                data = resp_ok.get_json()
                self.assertTrue(data["success"])
                self.assertEqual(len(data["items"]), 1)

        resp_run_empty = client.post("/api/reup/run", json={"urls": []})
        self.assertEqual(resp_run_empty.status_code, 400)

    def test_normalize_douyin_and_bilibili_urls(self):
        share_text = "5.89 Copy打开抖音，看看【作者】的作品！ https://v.douyin.com/iRNBxyz/ 复制此链接"
        self.assertEqual(reup_mod.normalize_video_url(share_text), "https://v.douyin.com/iRNBxyz/")
        modal_url = "https://www.douyin.com/jingxuan?modal_id=7647094786759865807"
        self.assertEqual(reup_mod.normalize_video_url(modal_url), "https://www.douyin.com/video/7647094786759865807")

    def test_crawl_bilibili_search_parses_response(self):
        mock_spi = MagicMock(status_code=200)
        mock_spi.json.return_value = {"data": {"b_3": "test_b3", "b_4": "test_b4"}}
        mock_search = MagicMock(status_code=200)
        mock_search.json.return_value = {
            "data": {
                "result": [
                    {
                        "bvid": "BV1pWhre4EBc",
                        "title": "<em class=\"keyword\">Cat</em> Funny Moment &amp; Dog",
                        "pic": "//i0.hdslb.com/bfs/archive/test.jpg",
                        "duration": "1:0",
                        "author": "BiliUser",
                        "play": 9500,
                    }
                ]
            }
        }
        with patch.object(reup_mod, "_translate_search_keyword_to_zh", return_value="钓鱼"):
            with patch("requests.Session") as mock_sess_cls:
                sess = mock_sess_cls.return_value
                sess.headers = {}
                sess.get.side_effect = [mock_spi, mock_search]
                items = reup_mod.crawl_video_links("cần câu", limit=5, platform_source="bilibili")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["platform"], "Bilibili")
        self.assertEqual(items[0]["url"], "https://www.bilibili.com/video/BV1pWhre4EBc")
        self.assertEqual(items[0]["title"], "Cat Funny Moment & Dog")
        self.assertEqual(items[0]["duration_str"], "1:00")
        self.assertEqual(items[0]["thumbnail"], "https://i0.hdslb.com/bfs/archive/test.jpg")

    def test_run_reup_pipeline_updates_tracker_correctly(self):
        import pipeline_tracker as tracker
        tracker.reset()
        with tempfile.TemporaryDirectory() as tmp:
            fake_src = os.path.join(tmp, "source.mp4")
            open(fake_src, "wb").write(b"fake")
            with patch.object(reup_mod, "download_video_from_url", return_value=fake_src), \
                 patch.object(reup_mod, "probe_video_info", return_value={"width": 1080, "height": 1920, "duration": 5.0}), \
                 patch.object(reup_mod, "extract_and_translate_segments", return_value={
                     "video_title": "Test",
                     "video_caption": "Cap",
                     "hashtags": "#reup",
                     "segments": [{"id": 1, "start_ms": 0, "end_ms": 2000, "vi_text": "Xin chào"}],
                 }), \
                 patch.object(reup_mod, "synthesize_reup_tts", return_value=[
                     {"id": 1, "start_ms": 0, "end_ms": 2000, "duration_ms": 2000, "vi_text": "Xin chào", "tts_path": fake_src}
                 ]), \
                 patch.object(reup_mod, "mix_reup_audio", return_value=os.path.join(tmp, "mix.wav")), \
                 patch.object(reup_mod, "render_reup_video", return_value=os.path.join(tmp, "out.mp4")):
                res = reup_mod.run_reup_pipeline("https://www.bilibili.com/video/BV1test", output_filename="unit_reup.mp4")
        self.assertEqual(res["video_filename"], "unit_reup.mp4")
        st = tracker.get_state()
        self.assertEqual(st["progress_percent"], 96)

    def test_mix_reup_audio_preserves_full_duration_across_crossfades(self):
        from pydub import AudioSegment
        with tempfile.TemporaryDirectory() as tmp:
            seg1 = os.path.join(tmp, "s1.wav")
            seg2 = os.path.join(tmp, "s2.wav")
            AudioSegment.silent(duration=1500).export(seg1, format="wav")
            AudioSegment.silent(duration=1500).export(seg2, format="wav")
            segs = [
                {"id": 1, "start_ms": 1000, "end_ms": 2500, "tts_path": seg1},
                {"id": 2, "start_ms": 7000, "end_ms": 8500, "tts_path": seg2},
            ]
            out_wav = os.path.join(tmp, "mixed.wav")
            reup_mod.mix_reup_audio(segs, "", out_wav, video_duration_ms=10000)
            mixed = AudioSegment.from_wav(out_wav)
            self.assertEqual(len(mixed), 10000)

    def test_voice_preview_endpoint_returns_cached_mp3(self):
        os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
        import app_ui
        client = app_ui.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(app_ui, "AUDIO_DIR", tmp):
                def _fake_tts(text, output_path, voice="nam_hai", rate="+15%"):
                    os.makedirs(os.path.dirname(output_path), exist_ok=True)
                    with open(output_path, "wb") as f:
                        f.write(b"ID3" + b"\x00" * 2048)
                    return output_path

                with patch.object(app_ui.tts_mod, "text_to_speech", side_effect=_fake_tts) as mock_tts:
                    r1 = client.get("/api/voice_preview?voice=nam_hai&rate=%2B15%25")
                    self.assertEqual(r1.status_code, 200)
                    r1.close()
                    self.assertEqual(mock_tts.call_count, 1)
                    # Lần 2 phải dùng cache, không gọi lại TTS
                    r2 = client.get("/api/voice_preview?voice=nam_hai&rate=%2B15%25")
                    self.assertEqual(r2.status_code, 200)
                    r2.close()
                    self.assertEqual(mock_tts.call_count, 1)

    def test_manual_cookie_normalization_and_flask_endpoints(self):
        import http.cookiejar
        import app_ui

        os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = os.path.join(tmp, "reup_cookies.txt")
            # 1) Raw header format -> Netscape loadable by MozillaCookieJar
            ns_txt, meta = reup_mod.normalize_cookie_text_to_netscape(
                "Cookie: ttwid=abc123; sessionid=sec999; odin_tt=xyz",
                target_url="https://www.douyin.com/user/demo",
            )
            self.assertEqual(meta["format"], "header")
            self.assertEqual(meta["cookie_count"], 3)
            self.assertIn(".douyin.com", meta["domains"])
            with open(cookie_file, "w", encoding="utf-8", newline="\n") as f:
                f.write(ns_txt)
            jar = http.cookiejar.MozillaCookieJar(cookie_file)
            jar.load(ignore_discard=True, ignore_expires=True)
            self.assertEqual({c.name for c in jar}, {"ttwid", "sessionid", "odin_tt"})

            # 2) JSON Cookie-Editor export format
            ns_json, meta_json = reup_mod.normalize_cookie_text_to_netscape(
                '[{"name":"SESSDATA","value":"bili_val","domain":".bilibili.com","path":"/","secure":true}]',
                platform_source="bilibili",
            )
            self.assertEqual(meta_json["format"], "json")
            self.assertEqual(meta_json["domains"], [".bilibili.com"])
            self.assertIn("SESSDATA\tbili_val", ns_json)

            # 3) Flask GET/POST/DELETE /api/reup/cookies + /api/reup/crawl custom_cookies passthrough + UI HTML hooks
            client = app_ui.app.test_client()
            with patch.object(app_ui, "load_mod", return_value=reup_mod):
                with patch.object(reup_mod, "REUP_MANUAL_COOKIES_PATH", cookie_file), \
                     patch.object(reup_mod, "BASE_DIR", tmp), \
                     patch.object(reup_mod, "_hydrate_cookies_from_supabase", lambda *a, **k: None):
                    if os.path.exists(cookie_file):
                        os.remove(cookie_file)

                    # Invalid empty input -> HTTP 400
                    bad_res = client.post("/api/reup/cookies", json={"cookies_text": "not_a_valid_cookie"})
                    self.assertEqual(bad_res.status_code, 400)

                    # Save header cookies -> 200 without leaking raw secret value in API response
                    save_res = client.post(
                        "/api/reup/cookies",
                        json={"cookies_text": "ttwid=secret_tok_value; s_v_web_id=web123", "platform": "douyin"},
                    )
                    self.assertEqual(save_res.status_code, 200)
                    save_json = save_res.get_json()
                    self.assertTrue(save_json["has_cookies"])
                    self.assertEqual(save_json["cookie_count"], 2)
                    self.assertNotIn("secret_tok_value", json.dumps(save_json))

                    get_res = client.get("/api/reup/cookies").get_json()
                    self.assertTrue(get_res["has_cookies"])
                    self.assertEqual(get_res["cookie_count"], 2)
                    self.assertNotIn("secret_tok_value", json.dumps(get_res))

                    # _build_ytdlp_auth_and_net_args uses saved manual cookies file without DPAPI Chrome dependency
                    args = reup_mod._build_ytdlp_auth_and_net_args("https://www.douyin.com/user/123", browser_cookies="manual")
                    self.assertIn("--cookies", args)
                    self.assertIn(cookie_file, args)

                    # /api/reup/crawl passes custom_cookies cleanly
                    with patch.object(reup_mod, "crawl_video_links", return_value=[]) as mock_crawl:
                        cr_res = client.post(
                            "/api/reup/crawl",
                            json={
                                "query": "https://www.douyin.com/user/demo",
                                "platform": "douyin",
                                "browser_cookies": "manual",
                                "custom_cookies": "ttwid=direct_val",
                            },
                        )
                        self.assertEqual(cr_res.status_code, 200)
                        self.assertEqual(mock_crawl.call_args.kwargs.get("custom_cookies"), "ttwid=direct_val")

                    del_res = client.delete("/api/reup/cookies").get_json()
                    self.assertFalse(del_res["has_cookies"])

        html = app_ui.app.test_client().get("/").get_data(as_text=True)
        for token in ("sharedReupCookiesText", "saveReupCookies", "Cookie nền tảng", "/api/reup/cookies"):
            self.assertIn(token, html)

    def test_get_ytdlp_base_cmd_prefers_python_module_over_blocked_exe(self):
        with patch("shutil.which", return_value=r"C:\blocked\Scripts\yt-dlp.exe"), \
             patch("importlib.util.find_spec", return_value=object()):
            self.assertEqual(reup_mod._get_ytdlp_base_cmd(), [sys.executable, "-m", "yt_dlp"])

        with patch("shutil.which", return_value=r"C:\tools\yt-dlp.exe"), \
             patch("importlib.util.find_spec", return_value=None):
            self.assertEqual(reup_mod._get_ytdlp_base_cmd(), ["yt-dlp"])

    def test_compute_subtitle_mask_rect_maps_landscape_into_blur_bg(self):
        # 1882x1080 scaled into 1080x1920 blur_bg -> fg height ~620 centered at y=650
        bx, by, bw, bh = reup_mod._compute_subtitle_mask_rect(
            1882, 1080, 1080, 1920, "blur_bg", 1.0, 0.80, 0.14
        )
        self.assertGreaterEqual(by, 1130)
        self.assertLessEqual(by + bh, 1280)
        self.assertGreaterEqual(bw, 950)
        self.assertGreaterEqual(bh, 80)

    def test_pillow_subtitle_detector_finds_bright_band(self):
        from pathlib import Path
        from PIL import Image, ImageDraw
        from reup_studio.subtitle_detector import _detect_with_pillow_heuristic

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "sample_001.jpg"
            im = Image.new("RGB", (640, 360), (45, 55, 65))
            draw = ImageDraw.Draw(im)
            draw.rectangle([120, int(360 * 0.80), 520, int(360 * 0.90)], fill=(250, 250, 250))
            im.save(fp)
            res = _detect_with_pillow_heuristic([fp])
            self.assertIsNotNone(res)
            self.assertTrue(res["detected"])
            self.assertEqual(res["source"], "pillow_heuristic")
            self.assertGreaterEqual(res["mask_y_percent"], 0.70)
            self.assertLessEqual(res["mask_y_percent"], 0.85)
            self.assertGreaterEqual(res["mask_y_percent"] + res["mask_height_percent"], 0.88)

    def test_extract_and_translate_segments_chunks_long_audio_and_clamps_timestamps(self):
        from pydub import AudioSegment
        from pydub.generators import Sine

        with tempfile.TemporaryDirectory() as tmp:
            src_mp4 = os.path.join(tmp, "source.mp4")
            with open(src_mp4, "wb") as f:
                f.write(b"fake")

            # Generate 95s non-silent WAV so chunking splits into 3 chunks (45s + 45s + 5s)
            wav_95s = Sine(440).to_audio_segment(duration=95000).apply_gain(-18)

            def fake_subproc_run(cmd, *a, **kw):
                out_p = cmd[-1]
                os.makedirs(os.path.dirname(out_p), exist_ok=True)
                if out_p.endswith(".wav"):
                    wav_95s.export(out_p, format="wav")
                elif out_p.endswith(".mp3"):
                    AudioSegment.silent(duration=1000).export(out_p, format="mp3")
                return MagicMock(returncode=0, stdout="", stderr="")

            call_idx = {"n": 0}

            class FakeModels:
                def generate_content(self, model=None, contents=None, config=None):
                    call_idx["n"] += 1
                    idx = call_idx["n"]
                    # Intentionally emit an out-of-bounds end_ms (999999) to verify clamping per chunk
                    payload = {
                        "video_title": "TEST TITLE" if idx == 1 else "",
                        "video_caption": "Cap" if idx == 1 else "",
                        "hashtags": "#reup" if idx == 1 else "",
                        "segments": [
                            {"id": 1, "start_ms": 1000, "end_ms": 999999, "original_text": f"orig {idx}", "vi_text": f"Câu {idx}"}
                        ],
                    }
                    return MagicMock(text=json.dumps(payload))

            class FakeClient:
                def __init__(self, api_key=None):
                    self.models = FakeModels()

            with patch.object(reup_mod, "_get_gemini_keys", return_value=["AIzaFakeKey"]), \
                 patch("subprocess.run", side_effect=fake_subproc_run), \
                 patch("google.genai.Client", FakeClient):
                res = reup_mod.extract_and_translate_segments(src_mp4, tmp, duration_sec=95.0)

            self.assertEqual(call_idx["n"], 3)
            self.assertEqual(len(res["segments"]), 3)
            # Chunk 1 offset=0, clamped <=45000; Chunk 2 offset=45000, clamped <=90000; Chunk 3 offset=90000, clamped <=95000
            self.assertEqual(res["segments"][0]["start_ms"], 1000)
            self.assertEqual(res["segments"][0]["end_ms"], 45000)
            self.assertEqual(res["segments"][1]["start_ms"], 46000)
            self.assertEqual(res["segments"][1]["end_ms"], 90000)
            self.assertEqual(res["segments"][2]["start_ms"], 91000)
            self.assertEqual(res["segments"][2]["end_ms"], 95000)

    def test_synthesize_reup_tts_recovers_transient_failures(self):
        from pydub import AudioSegment
        import importlib
        tts_mod = importlib.import_module("03_tts")

        attempts = {}

        def flaky_tts(text, output_path, voice="", rate=""):
            attempts[output_path] = attempts.get(output_path, 0) + 1
            if output_path.endswith("seg_001.mp3") and attempts[output_path] == 1:
                # Simulate Edge-TTS leaving a 0-byte file on transient failure
                with open(output_path, "wb") as f:
                    pass
                raise RuntimeError("transient burst error")
            AudioSegment.silent(duration=500).export(output_path, format="mp3")
            return output_path

        segs = [
            {"start_ms": 0, "end_ms": 1000, "vi_text": "Câu một"},
            {"start_ms": 1200, "end_ms": 2200, "vi_text": "Câu hai"},
            {"start_ms": 2400, "end_ms": 3400, "vi_text": "Câu ba"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(tts_mod, "text_to_speech", side_effect=flaky_tts):
                out = reup_mod.synthesize_reup_tts(segs, tmp, voice="capcut:BV075_streaming")
            self.assertEqual(len(out), 3)
            self.assertEqual([s["id"] for s in out], [1, 2, 3])
            self.assertEqual(attempts[os.path.join(tmp, "tts_segments", "seg_001.mp3")], 2)

    def test_tts_falls_back_to_gtts_when_capcut_vieneu_edge_fail(self):
        import importlib
        import tts_providers
        tts_mod = importlib.import_module("03_tts")

        called = []

        def fake_gtts(text, out_p, extra_filter=""):
            called.append("gtts")
            with open(out_p, "wb") as f:
                f.write(b"ID3" + b"\x00" * 600)
            return True

        with tempfile.TemporaryDirectory() as tmp:
            out_p = os.path.join(tmp, "fb.mp3")
            with patch.object(tts_providers, "synthesize_capcut_tts", return_value=False), \
                 patch.object(tts_providers, "synthesize_vieneu_tts", return_value=False), \
                 patch.object(tts_providers, "synthesize_edge_tts", return_value=False), \
                 patch.object(tts_mod, "synthesize_gtts", side_effect=fake_gtts):
                res = tts_mod.text_to_speech("Xin chào kiểm tra dự phòng", out_p, voice="capcut:BV075_streaming")
            self.assertEqual(res, out_p)
            self.assertEqual(called, ["gtts"])

    def test_extract_and_translate_segments_handles_gemini_list_json(self):
        from pydub import AudioSegment
        from pydub.generators import Sine

        with tempfile.TemporaryDirectory() as tmp:
            src_mp4 = os.path.join(tmp, "source.mp4")
            with open(src_mp4, "wb") as f:
                f.write(b"fake")

            wav_95s = Sine(440).to_audio_segment(duration=95000).apply_gain(-18)

            def fake_subproc_run(cmd, *a, **kw):
                out_p = cmd[-1]
                os.makedirs(os.path.dirname(out_p), exist_ok=True)
                if out_p.endswith(".wav"):
                    wav_95s.export(out_p, format="wav")
                elif out_p.endswith(".mp3"):
                    AudioSegment.silent(duration=1000).export(out_p, format="mp3")
                return MagicMock(returncode=0, stdout="", stderr="")

            call_idx = {"n": 0}

            class FakeModels:
                def generate_content(self, model=None, contents=None, config=None):
                    call_idx["n"] += 1
                    # Simulate Gemini returning a JSON list instead of {"segments": [...]}
                    payload = [
                        {"id": 1, "start_ms": 500, "end_ms": 2500, "original_text": "hi", "vi_text": f"Xin chào {call_idx['n']}"}
                    ]
                    return MagicMock(text=json.dumps(payload))

            class FakeClient:
                def __init__(self, api_key=None):
                    self.models = FakeModels()

            with patch.object(reup_mod, "_get_gemini_keys", return_value=["AIzaFakeKey"]), \
                 patch("subprocess.run", side_effect=fake_subproc_run), \
                 patch("google.genai.Client", FakeClient):
                res = reup_mod.extract_and_translate_segments(src_mp4, tmp, duration_sec=95.0)

            self.assertEqual(len(res["segments"]), 3)
            self.assertEqual(res["segments"][1]["vi_text"], "Xin chào 2")

    def test_url_source_cache_reuses_previously_downloaded_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            cached_mp4 = os.path.join(tmp, "source.mp4")
            with open(cached_mp4, "wb") as f:
                f.write(b"\x00" * 20480)
            url = "https://www.douyin.com/jingxuan?modal_id=999888777"
            with patch.object(reup_mod, "REUP_WORK_DIR", tmp), \
                 patch.object(reup_mod, "probe_video_info", return_value={"width": 1080, "height": 1920, "duration": 12.0}):
                reup_mod._save_cached_source_for_url(url, cached_mp4)
                found = reup_mod._find_cached_source_for_url("https://www.douyin.com/video/999888777")
                self.assertEqual(found, os.path.abspath(cached_mp4))

    def test_extract_and_translate_retries_429_and_reports_primary_error(self):
        from pydub import AudioSegment

        with tempfile.TemporaryDirectory() as tmp:
            src_mp4 = os.path.join(tmp, "source.mp4")
            with open(src_mp4, "wb") as f:
                f.write(b"fake")

            def fake_subproc_run(cmd, *a, **kw):
                out_p = cmd[-1]
                os.makedirs(os.path.dirname(out_p), exist_ok=True)
                if out_p.endswith(".wav"):
                    AudioSegment.silent(duration=5000).export(out_p, format="wav")
                elif out_p.endswith(".mp3"):
                    AudioSegment.silent(duration=5000).export(out_p, format="mp3")
                return MagicMock(returncode=0, stdout="", stderr="")

            seen_models = []

            class FakeModels:
                def generate_content(self, model=None, contents=None, config=None):
                    seen_models.append(model)
                    if model == "gemini-3.5-flash":
                        if seen_models.count("gemini-3.5-flash") == 1:
                            raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limited")
                        return MagicMock(text=json.dumps({
                            "video_title": "OK",
                            "video_caption": "Cap",
                            "hashtags": "#test",
                            "segments": [{"id": 1, "start_ms": 0, "end_ms": 2000, "original_text": "hi", "vi_text": "Xin chào"}],
                        }))
                    raise RuntimeError(f"404 NOT_FOUND: models/{model} is no longer available")

            class FakeClient:
                def __init__(self, api_key=None):
                    self.models = FakeModels()

            with patch.object(reup_mod, "_get_gemini_keys", return_value=["AIzaFakeKey"]), \
                 patch("subprocess.run", side_effect=fake_subproc_run), \
                 patch("time.sleep"), \
                 patch("google.genai.Client", FakeClient):
                res = reup_mod.extract_and_translate_segments(src_mp4, tmp, duration_sec=5.0)

            self.assertEqual(len(res["segments"]), 1)
            self.assertEqual(res["segments"][0]["vi_text"], "Xin chào")
            self.assertGreaterEqual(seen_models.count("gemini-3.5-flash"), 2)

    def test_douyin_playwright_ssr_and_network_cdn_fallback(self):
        import types
        from creator_reup import playwright_media_downloader as pmd

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._payload = payload
                self.headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=65536):
                yield self._payload

        def _make_factory(eval_fn, responses=None):
            class _FakePage:
                def __init__(self):
                    self._handlers = {}

                def set_default_timeout(self, ms):
                    pass

                def on(self, ev, fn):
                    self._handlers[ev] = fn

                def goto(self, url, **kw):
                    for r in (responses or []):
                        if "response" in self._handlers:
                            self._handlers["response"](r)

                def reload(self, **kw):
                    pass

                def evaluate(self, script):
                    return eval_fn(script)

                def wait_for_timeout(self, ms):
                    pass

                def title(self):
                    return "SSR Douyin - 抖音"

                def close(self):
                    pass

            class _FakeCtx:
                def add_cookies(self, c):
                    pass

                def new_page(self):
                    return _FakePage()

                def cookies(self):
                    return []

                def clear_cookies(self):
                    pass

                def close(self):
                    pass

            class _FakeBrowser:
                def new_context(self, **kw):
                    return _FakeCtx()

                def close(self):
                    pass

            class _FakeCM:
                def __enter__(self):
                    return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda **kw: _FakeBrowser()))

                def __exit__(self, *a):
                    return False

            return lambda: _FakeCM()

        seen = []

        def fake_http_get(url, **kw):
            seen.append(url)
            return _FakeResp(b"mp4data" * 10000)

        with tempfile.TemporaryDirectory() as tmp:
            # 1) SSR _ROUTER_DATA payload
            ssr_payload = {
                "kind": "router",
                "data": {
                    "loaderData": {
                        "video_page": {
                            "aweme_detail": {
                                "desc": "SSR Clip",
                                "video": {
                                    "duration": 9000,
                                    "play_addr": {"url_list": ["https://v26-web.douyinvod.com/ssr/play/video.mp4"]},
                                },
                            }
                        }
                    }
                },
            }
            with patch.object(pmd.shutil, "which", return_value=None), \
                 patch.object(pmd, "_resolve_ffprobe_exe", return_value="nonexistent_ffprobe"):
                res = pmd.download_douyin_with_playwright(
                    "https://www.douyin.com/video/7713045223508610338",
                    os.path.join(tmp, "ssr"),
                    playwright_factory=_make_factory(lambda s: ssr_payload if "_ROUTER_DATA" in s else None),
                    http_get=fake_http_get,
                )
            self.assertEqual(res["title"], "SSR Clip")
            self.assertEqual(seen[0], "https://v26-web.douyinvod.com/ssr/play/video.mp4")

            # 2) MSE blob DOM + network CDN response fallback (filters uuu_265.mp4)
            seen.clear()
            net_resps = [
                types.SimpleNamespace(url="https://lf-douyin-pc-web.douyinstatic.com/obj/douyin-pc-web/uuu_265.mp4", status=200),
                types.SimpleNamespace(url="https://v5-dy-ov-experiment.zjcdn.com/abc/video/tos/cn/tos-cn-ve-15/xyz/?__vid=7713045223508610338", status=206),
            ]
            with patch.object(pmd.shutil, "which", return_value=None), \
                 patch.object(pmd, "_resolve_ffprobe_exe", return_value="nonexistent_ffprobe"):
                res2 = pmd.download_douyin_with_playwright(
                    "https://www.douyin.com/video/7713045223508610338",
                    os.path.join(tmp, "mse"),
                    playwright_factory=_make_factory(lambda s: None, responses=net_resps),
                    http_get=fake_http_get,
                )
            self.assertTrue(seen[0].startswith("https://v5-dy-ov-experiment.zjcdn.com/"))
            self.assertTrue(os.path.exists(res2["video_path"]))

            # 3) Missing cookies + no stream gives explicit missing-cookie guidance
            with patch.object(pmd, "load_platform_cookies_for_playwright", return_value=[]):
                with self.assertRaises(RuntimeError) as ctx:
                    pmd.download_douyin_with_playwright(
                        "https://www.douyin.com/video/7713045223508610338",
                        os.path.join(tmp, "empty"),
                        timeout_sec=0.1,
                        playwright_factory=_make_factory(lambda s: None),
                    )
                self.assertIn("Chưa có cookie Douyin hợp lệ", str(ctx.exception))

    def test_app_ui_cookie_status_sync_helpers_present(self):
        with open(os.path.join(BASE_DIR, "app_ui.py"), "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn("const { createApp } = Vue;", html)
        self.assertIn("}).mount('#app');", html)
        self.assertIn("this.sharedReupCookiesText = '';", html)
        self.assertIn("await this.loadReupCookieStatus(false);", html)
        self.assertIn("platforms: (data.platforms && typeof data.platforms === 'object') ? data.platforms : {}", html)
        self.assertIn("startBrowserCookieLogin('douyin')", html)
        self.assertIn("/api/reup/cookies/browser_login", html)

    def test_capture_and_save_platform_cookies_and_endpoint(self):
        import time
        import types
        from creator_reup import playwright_media_downloader as pmd

        secret_val = "SECRET_SESSIONID_12345"

        def _make_login_factory(cookies_list):
            class _FakePage:
                def set_default_timeout(self, ms):
                    pass

                def goto(self, url, **kw):
                    pass

                def is_closed(self):
                    return False

                def close(self):
                    pass

            class _FakeCtx:
                def add_cookies(self, c):
                    pass

                def new_page(self):
                    return _FakePage()

                def cookies(self):
                    return cookies_list

                def clear_cookies(self):
                    pass

                def close(self):
                    pass

            class _FakeBrowser:
                def new_context(self, **kw):
                    return _FakeCtx()

                def close(self):
                    pass

            class _FakeCM:
                def __enter__(self):
                    return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda **kw: _FakeBrowser()))

                def __exit__(self, *a):
                    return False

            return lambda: _FakeCM()

        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = os.path.join(tmp, "reup_cookies.txt")
            fake_cookies = [
                {"name": "ttwid", "value": "ttw_val", "domain": ".douyin.com", "path": "/", "secure": True},
                {"name": "sessionid", "value": secret_val, "domain": ".douyin.com", "path": "/", "secure": True},
            ]
            with patch("time.sleep"):
                res = reup_mod.capture_and_save_platform_cookies(
                    platform="douyin",
                    timeout_sec=15.0,
                    cookies_path=cookie_file,
                    playwright_factory=_make_login_factory(fake_cookies),
                )
            self.assertTrue(res["has_cookies"])
            self.assertTrue(res["has_login_cookie"])
            self.assertEqual(res["cookie_count"], 2)
            self.assertNotIn(secret_val, json.dumps(res))
            self.assertTrue(os.path.exists(cookie_file))

            # Reject if no auth/guest cookies captured
            with self.assertRaises(RuntimeError):
                pmd.capture_platform_cookies_via_browser(
                    platform="douyin",
                    timeout_sec=0.2,
                    poll_interval=0.1,
                    playwright_factory=_make_login_factory([]),
                )

            # Flask endpoint validation + async start
            os.environ["APP_VIDEO_DISABLE_BG_WORKERS"] = "1"
            import app_ui
            client = app_ui.app.test_client()

            bad_resp = client.post("/api/reup/cookies/browser_login", json={"platform": "youtube"})
            self.assertEqual(bad_resp.status_code, 400)

            with app_ui._browser_cookie_login_lock:
                app_ui._browser_cookie_login_state.update({
                    "status": "idle",
                    "platform": "",
                    "message": "",
                    "cookie_status": None,
                })

            with patch.object(reup_mod, "capture_and_save_platform_cookies", return_value=res), \
                 patch.object(app_ui, "load_mod", return_value=reup_mod):
                ok_resp = client.post("/api/reup/cookies/browser_login", json={"platform": "douyin", "timeout_sec": 30})
                self.assertEqual(ok_resp.status_code, 200)
                self.assertTrue(ok_resp.get_json()["success"])
                for _ in range(20):
                    st = client.get("/api/reup/cookies/browser_login").get_json()
                    if st["status"] == "completed":
                        break
                    time.sleep(0.05)
                self.assertEqual(st["status"], "completed")
                self.assertNotIn(secret_val, json.dumps(st))


if __name__ == "__main__":
    unittest.main()
