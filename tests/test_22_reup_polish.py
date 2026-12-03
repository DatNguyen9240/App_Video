import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def test_subtitle_detector_opencv_heuristic(tmp_path):
    import cv2
    import numpy as np
    from reup_studio.subtitle_detector import _detect_with_opencv_heuristic

    frame_path = tmp_path / "sample_001.jpg"
    img = np.full((1280, 720, 3), 95, dtype=np.uint8)
    # Draw bright horizontal subtitle band around 76%-83% height
    y1, y2 = int(1280 * 0.76), int(1280 * 0.83)
    cv2.rectangle(img, (120, y1), (600, y2), (245, 245, 245), -1)
    cv2.imwrite(str(frame_path), img)

    res = _detect_with_opencv_heuristic([frame_path])
    assert res is not None
    assert res["detected"] is True
    assert res["source"] == "opencv_heuristic"
    assert 0.65 <= res["mask_y_percent"] <= 0.85
    assert 0.05 <= res["mask_height_percent"] <= 0.25


def test_synthesize_reup_tts_emits_per_sentence_callbacks(tmp_path, monkeypatch):
    import reup_pipeline
    from pydub import AudioSegment

    tts_mod = __import__("03_tts")

    def fake_tts(text: str, output_path: str, voice: str = "", rate: str = "+0%"):
        AudioSegment.silent(duration=400).export(output_path, format="mp3")
        return output_path

    monkeypatch.setattr(tts_mod, "text_to_speech", fake_tts)

    events = []
    segs = [
        {"start_ms": 0, "end_ms": 1000, "vi_text": "Câu thoại thứ nhất"},
        {"start_ms": 1200, "end_ms": 2200, "vi_text": "Câu thoại thứ hai"},
    ]
    out = reup_pipeline.synthesize_reup_tts(
        segs,
        str(tmp_path),
        voice="capcut:BV075_streaming",
        on_segment_done=lambda done, total, idx, txt, sec: events.append((done, total, idx, txt)),
    )
    assert len(out) == 2
    assert len(events) == 2
    assert {e[2] for e in events} == {1, 2}
    assert events[-1][0] == 2 and events[-1][1] == 2


def test_creator_storage_facets_and_pagination(tmp_path):
    from creator_reup.storage import CreatorReupStore

    store = CreatorReupStore(data_dir=str(tmp_path))
    r1 = store.create_crawl_request({
        "request_id": "req_1",
        "crawl_id": "run_1",
        "platform": "douyin",
        "profile_url": "https://www.douyin.com/user/c_dy",
        "creator_id": "c_dy",
        "requested_count": 5,
        "prompt_text": "prompt1",
    })
    r2 = store.create_crawl_request({
        "request_id": "req_2",
        "crawl_id": "run_2",
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/123456",
        "creator_id": "123456",
        "requested_count": 5,
        "prompt_text": "prompt2",
    })
    run_1 = r1["crawl_id"]
    run_2 = r2["crawl_id"]

    store.ingest_creator_json(
        raw_payload={
            "schema_version": "1.0",
            "platform": "douyin",
            "request_id": r1["request_id"],
            "crawl_id": run_1,
            "creator": {
                "creator_id": "c_dy",
                "creator_name": "Creator A",
                "profile_url": "https://www.douyin.com/user/c_dy",
            },
            "items": [
                {
                    "video_id": "7312345678901234567",
                    "title": "Video A1",
                    "video_url": "https://www.douyin.com/video/7312345678901234567",
                    "likes": 10000,
                },
                {
                    "video_id": "7312345678901234568",
                    "title": "Video A2",
                    "video_url": "https://www.douyin.com/video/7312345678901234568",
                    "likes": 9000,
                },
            ],
        },
        crawl_id=run_1,
        request_id=r1["request_id"],
        file_name="dy_run1.json",
        source_kind="manual",
    )
    store.ingest_creator_json(
        raw_payload={
            "schema_version": "1.0",
            "platform": "bilibili",
            "request_id": r2["request_id"],
            "crawl_id": run_2,
            "creator": {
                "creator_id": "123456",
                "creator_name": "Creator B",
                "profile_url": "https://space.bilibili.com/123456",
            },
            "items": [
                {
                    "video_id": "BV1xx",
                    "title": "Video B1",
                    "video_url": "https://www.bilibili.com/video/BV1xx",
                    "views": 80000,
                    "likes": 6000,
                },
            ],
        },
        crawl_id=run_2,
        request_id=r2["request_id"],
        file_name="bili_run2.json",
        source_kind="manual",
    )

    facets = store.list_facets()
    assert len(facets["crawl_runs"]) == 2
    assert len(facets["creators"]) == 2

    p1 = store.query_videos_paged(crawl_id=run_1, page=1, page_size=1)
    assert p1["total"] == 2
    assert p1["total_pages"] == 2
    assert len(p1["videos"]) == 1

    p2 = store.query_videos_paged(crawl_id=run_2, page=1, page_size=10)
    assert p2["total"] == 1
    assert p2["videos"][0]["creator_name"] == "Creator B"


def test_app_ui_polish_and_routes():
    import app_ui

    client = app_ui.app.test_client()
    html = client.get("/").get_data(as_text=True)
    assert "Member Tool &amp; Cookie Crawl" in html
    assert "showLegacyAiThreadsGenerator" in html
    assert "showThreadsAiDirectorConfig" in html
    assert "auto_detect_sub_box" in html
    assert "⚡ Tạo Video" not in html

    r_vid = client.get("/api/creator_reup/videos?page=1&page_size=5")
    assert r_vid.status_code == 200
    data = r_vid.get_json()
    assert data["ok"] is True
    assert "facets" in data and "pagination" in data
