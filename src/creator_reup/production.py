"""Durable, sequential Creator Reup production queues."""

import hashlib
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pipeline_tracker

from .models import utc_now_iso, verify_local_mp4_output


class CreatorProductionRunner:
    """Run one durable queue at a time and resume verified renders at Drive upload."""

    def __init__(self, store, drive_output, *, pipeline_loader: Callable[[], Any], tracker=None):
        self.store = store
        self.drive_output = drive_output
        self.pipeline_loader = pipeline_loader
        self.tracker = tracker or pipeline_tracker
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._active_queue_id: Optional[str] = None
        self._runtime_auth: Dict[str, Dict[str, str]] = {}

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._active_queue_id is not None or (self._thread is not None and self._thread.is_alive())

    def start_queue(self, queue_id: str, runtime_auth: Optional[Dict[str, str]] = None) -> bool:
        with self._lock:
            queue = self.store.get_production_queue(queue_id)
            if not queue:
                raise ValueError("Không tìm thấy production queue.")
            if queue["status"] == "running":
                if self._active_queue_id == queue_id and self._thread and self._thread.is_alive():
                    return True
                raise RuntimeError("Queue đã được một production runner khác nhận.")
            if queue["status"] == "paused":
                self.store.update_queue_status(queue_id, "queued")
            elif queue["status"] != "queued":
                raise ValueError(f"Queue đang ở trạng thái {queue['status']} và không thể start.")
            if runtime_auth:
                self._runtime_auth[queue_id] = {
                    "browser_cookies": str(runtime_auth.get("browser_cookies") or ""),
                    "custom_cookies": str(runtime_auth.get("custom_cookies") or ""),
                }
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._drain_queues, name="CreatorProductionQueue", daemon=True)
                self._thread.start()
            return True

    def pause_queue(self, queue_id: str) -> bool:
        queue = self.store.get_production_queue(queue_id)
        if not queue:
            return False
        with self._lock:
            active = self._active_queue_id == queue_id
        if queue["status"] == "running":
            target = "pause_requested" if active else "paused"
        elif queue["status"] == "queued":
            target = "paused"
        else:
            return queue["status"] == "paused"
        return self.store.update_queue_status(queue_id, target)

    def cancel_queue(self, queue_id: str) -> bool:
        queue = self.store.get_production_queue(queue_id)
        if not queue:
            return False
        if queue["status"] not in ("queued", "running", "paused", "pause_requested", "cancel_requested"):
            return False
        with self._lock:
            active = self._active_queue_id == queue_id
        if active:
            self.store.update_queue_status(queue_id, "cancel_requested", error_message="Đang hủy theo yêu cầu.")
            self.tracker.request_cancel("Đang hủy Creator Reup queue theo yêu cầu.")
        else:
            self.store.cancel_production_queue(queue_id)
        return True

    def retry_queue(self, queue_id: str, runtime_auth: Optional[Dict[str, str]] = None) -> int:
        queue = self.store.get_production_queue(queue_id)
        if not queue:
            raise ValueError("Không tìm thấy production queue.")
        if queue.get("status") in ("running", "queued", "pause_requested", "cancel_requested"):
            raise RuntimeError("Tạm dừng hoặc chờ queue hiện tại kết thúc trước khi retry.")
        retried = self.store.retry_failed_queue_items(queue_id)
        if retried:
            self.start_queue(queue_id, runtime_auth)
        return retried

    def run_queue_sync(self, queue_id: str, runtime_auth: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Synchronous entry point for deterministic tests; production uses start_queue."""
        queue = self.store.get_production_queue(queue_id)
        if not queue:
            raise ValueError("Không tìm thấy production queue.")
        if queue["status"] not in ("queued", "paused"):
            raise ValueError(f"Queue đang ở trạng thái {queue['status']} và không thể chạy đồng bộ.")
        with self._lock:
            if self._active_queue_id:
                raise RuntimeError("Một Creator Reup queue khác đang chạy.")
            claimed = self.store.claim_production_queue(queue_id)
            if not claimed:
                raise RuntimeError("Queue đã được runner khác nhận hoặc không còn ở trạng thái có thể chạy.")
            self._active_queue_id = queue_id
            self._runtime_auth[queue_id] = {
                "browser_cookies": str((runtime_auth or {}).get("browser_cookies") or ""),
                "custom_cookies": str((runtime_auth or {}).get("custom_cookies") or ""),
            }
        try:
            self._process_queue(queue_id)
            return self.store.get_production_queue(queue_id) or {}
        finally:
            with self._lock:
                self._active_queue_id = None
                self._runtime_auth.pop(queue_id, None)

    def _drain_queues(self) -> None:
        current = threading.current_thread()
        while True:
            with self._lock:
                queue = self.store.claim_next_production_queue()
                if not queue:
                    self._thread = None
                    return
                queue_id = queue["queue_id"]
                self._active_queue_id = queue_id
            try:
                self._process_queue(queue_id)
            except Exception as exc:
                self.store.update_queue_status(queue_id, "failed", error_message=str(exc)[:500])
                self.tracker.set_error(f"Creator Reup queue thất bại: {type(exc).__name__}")
            finally:
                with self._lock:
                    self._active_queue_id = None
                    queue_now = self.store.get_production_queue(queue_id) or {}
                    if queue_now.get("status") not in ("paused", "pause_requested", "cancel_requested", "queued"):
                        self._runtime_auth.pop(queue_id, None)

    def _process_queue(self, queue_id: str) -> None:
        self.tracker.reset()
        queue = self.store.get_production_queue(queue_id)
        if not queue:
            raise ValueError("Production queue đã bị xóa.")
        config = queue.get("config") or {}
        auth = self._runtime_auth.get(queue_id) or {}
        if not auth.get("browser_cookies"):
            cookie_ref = str(config.get("cookie_credential_ref") or "")
            if cookie_ref.startswith("browser_profile:"):
                auth["browser_cookies"] = cookie_ref.split(":", 1)[1]
        pipeline = self.pipeline_loader()
        self.tracker.log(f"🚀 Bắt đầu production queue {queue_id} ({queue['total_jobs']} video).")

        while True:
            queue = self.store.get_production_queue(queue_id) or {}
            if queue.get("status") == "pause_requested":
                self.store.update_queue_status(queue_id, "paused")
                self.tracker.pause_for_review("Creator Reup queue đã tạm dừng sau video hiện tại.")
                return
            if queue.get("status") == "cancel_requested":
                self.store.cancel_production_queue(queue_id)
                return

            item = next((row for row in queue.get("items", []) if row["status"] == "queued"), None)
            if item is None:
                failed_count = sum(row["status"] == "failed" for row in queue.get("items", []))
                status = "completed_with_errors" if failed_count else "completed"
                self.store.update_queue_status(queue_id, status)
                self.tracker.update_progress(100, f"Hoàn tất production queue: {queue['completed_count']} video uploaded, {failed_count} lỗi.")
                last_item = next((row for row in reversed(queue.get("items", [])) if row["status"] == "completed"), None)
                last_job = self.store.get_job(last_item["job_id"]) if last_item else {}
                last_video = self.store.get_video(last_item["video_key"]) if last_item else {}
                self.tracker.finish_pipeline(
                    video_filename=(last_job or {}).get("output_filename") or "",
                    caption=(last_job or {}).get("caption") or "",
                    total_duration=float((last_video or {}).get("duration_seconds") or 0),
                )
                return

            job_id = item["job_id"]
            ok, job, reason = self.store.reverify_and_start_job(job_id)
            if not ok or not job:
                message = f"revalidate_blocked:{reason}"
                self.store.update_queue_item(job_id, stage="rights_check", status="failed", error_message=message)
                continue

            try:
                output_path = job.get("output_path")
                if not output_path:
                    output_path = os.path.join(pipeline.FINAL_DIR, f"{job_id}.mp4")
                valid, _validation_error = verify_local_mp4_output(output_path)
                if not valid:
                    self.store.update_queue_item(job_id, stage="render", status="running")
                    work_dir = os.path.join(self.store.data_dir, "work", job_id)
                    self._remove_work_dir(work_dir)
                    os.makedirs(work_dir, exist_ok=True)
                    self.tracker.log(f"🎬 Render {item['video_key']}: {item['source_platform']} {item['source_video_id']}")
                    result = pipeline.run_reup_pipeline(
                        source_url=job["source_url"],
                        voice=config.get("voice", "nam_hai"),
                        translation_mode=config.get("translation_mode", "viral"),
                        frame_mode=config.get("frame_mode", "blur_bg"),
                        mask_old_sub=config.get("mask_old_sub", True),
                        anti_reup=config.get("anti_reup", False),
                        mirror_video=config.get("mirror_video", False),
                        original_volume=config.get("original_volume", 0.0),
                        custom_prompt=config.get("custom_prompt", ""),
                        bgm_choice=config.get("bgm_choice", "random"),
                        browser_cookies=auth.get("browser_cookies", ""),
                        custom_cookies=auth.get("custom_cookies", ""),
                        output_filename=f"{job_id}.mp4",
                        work_dir=work_dir,
                    )
                    output_path = str(result.get("video_path") or os.path.join(pipeline.FINAL_DIR, f"{job_id}.mp4"))
                    job = self.store.update_reup_job_status(
                        job_id, status="completed", output_filename=f"{job_id}.mp4",
                        output_path=output_path, caption=result.get("caption", ""),
                    ) or job
                    if job.get("status") != "completed":
                        raise RuntimeError(job.get("error_message") or "MP4 thành phẩm không hợp lệ.")
                else:
                    self.store.update_reup_job_status(
                        job_id, status="completed", output_filename=job.get("output_filename") or os.path.basename(output_path),
                        output_path=output_path, caption=job.get("caption"),
                    )
                    job = self.store.get_job(job_id) or job

                self.store.update_queue_item(job_id, stage="cover", status="running")
                work_dir = os.path.join(self.store.data_dir, "work", job_id)
                os.makedirs(work_dir, exist_ok=True)
                cover_path = os.path.join(work_dir, "cover.jpg")
                if not self._is_jpeg(cover_path):
                    self._create_cover(pipeline, output_path, cover_path)

                self.store.update_queue_item(job_id, stage="upload", status="running")
                metadata = self._build_metadata(job, output_path)
                self.drive_output.upload_product(job, cover_path, metadata)
                product = self.store.get_video_product(job["video_key"])
                if (product or {}).get("status") != "ready_for_publish":
                    raise RuntimeError("Drive upload chưa được xác minh đầy đủ.")
                self.store.update_queue_item(job_id, stage="uploaded", status="completed")
                self._remove_work_dir(work_dir)
                self.tracker.update_progress(
                    round(100 * (item["position"]) / max(1, queue["total_jobs"])),
                    f"Đã upload {item['position']}/{queue['total_jobs']} video lên Google Drive.",
                )
            except Exception as exc:
                if "PipelineCancelledError" in type(exc).__name__:
                    self.store.cancel_production_queue(queue_id, "Đã hủy bởi người dùng.")
                    return
                latest = self.store.get_job(job_id) or {}
                if latest.get("status") == "running":
                    self.store.update_reup_job_status(job_id, status="failed", error_message=str(exc)[:500])
                stage = latest.get("production_stage") or item.get("stage") or "render"
                self.store.update_queue_item(job_id, stage=stage, status="failed", error_message=str(exc)[:500])
                self.tracker.log(f"⚠️ {item['video_key']} lỗi tại {stage}; queue sẽ tiếp tục: {type(exc).__name__}", level="WARN")

    def _build_metadata(self, job: Dict[str, Any], output_path: str) -> Dict[str, Any]:
        video = self.store.get_video(job["video_key"]) or {}
        raw = video.get("raw_item") if isinstance(video.get("raw_item"), dict) else {}
        hashtags = raw.get("hashtags") or raw.get("hashtag") or []
        if isinstance(hashtags, str):
            hashtags = [tag for tag in hashtags.split() if tag.startswith("#")]
        if not isinstance(hashtags, list):
            hashtags = []
        digest = hashlib.sha256()
        with open(output_path, "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return {
            "schema_version": "creator_reup_product_1.0",
            "source_video_id": job["source_video_id"],
            "source_platform": job["source_platform"],
            "source_url": job["canonical_url"],
            "creator_id": video.get("creator_id"),
            "creator_name": video.get("creator_name"),
            "caption": job.get("caption") or video.get("title") or "",
            "hashtags": hashtags,
            "duration_seconds": video.get("duration_seconds"),
            "checksum": {"algorithm": "sha256", "value": digest.hexdigest()},
            "rights": {
                "status": video.get("rights_status", "pending_review"),
                "note": video.get("rights_note"),
                "updated_at": video.get("rights_updated_at"),
            },
            "product": {
                "file_name": "final.mp4",
                "mime_type": "video/mp4",
                "produced_at": job.get("completed_at") or job.get("created_at") or utc_now_iso(),
                "production_job_id": job["job_id"],
            },
        }

    @staticmethod
    def _is_jpeg(path: str) -> bool:
        try:
            with open(path, "rb") as stream:
                return stream.read(2) == b"\xff\xd8" and os.path.getsize(path) > 512
        except OSError:
            return False

    @staticmethod
    def _create_cover(pipeline, video_path: str, cover_path: str) -> None:
        result = subprocess.run(
            [pipeline.get_ffmpeg_exe(), "-y", "-nostdin", "-loglevel", "error", "-ss", "0", "-i", video_path,
             "-frames:v", "1", "-q:v", "2", cover_path],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode or not CreatorProductionRunner._is_jpeg(cover_path):
            raise RuntimeError("Không tạo được ảnh bìa JPEG hợp lệ từ video thành phẩm.")

    def _remove_work_dir(self, path: str) -> None:
        target = Path(path).resolve()
        root = (Path(self.store.data_dir) / "work").resolve()
        if target.parent != root or target.name in ("", ".", ".."):
            raise ValueError("Từ chối dọn thư mục tạm nằm ngoài thư mục work của Creator Reup.")
        if target.exists():
            shutil.rmtree(target)

    def cleanup_uploaded_work_dirs(self) -> int:
        """Remove scratch folders left behind by a crash after the Drive product was verified."""
        removed = 0
        for job_id in self.store.list_uploaded_job_ids():
            work_dir = Path(self.store.data_dir) / "work" / job_id
            if work_dir.exists():
                try:
                    self._remove_work_dir(str(work_dir))
                    removed += 1
                except OSError:
                    continue
        return removed
