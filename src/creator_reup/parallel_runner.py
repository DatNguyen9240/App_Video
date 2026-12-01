"""Parallel Approved Reup Queue runner (default 2 independent workers, configurable 1..3)."""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .models import sanitize_job_config, utc_now_iso
from .storage import CreatorReupStore

MAX_CONCURRENT_REUP = 2


class ParallelReupPool:
    """Thread-safe worker pool running full download -> edit -> export lifecycle per video."""

    def __init__(
        self,
        store: CreatorReupStore,
        *,
        pipeline_runner: Optional[Callable[..., Dict[str, Any]]] = None,
        base_work_dir: Optional[str] = None,
        final_dir: Optional[str] = None,
        max_workers: int = MAX_CONCURRENT_REUP,
    ) -> None:
        self.store = store
        self._pipeline_runner = pipeline_runner
        root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.base_work_dir = base_work_dir or os.path.join(root_dir, "output", "reup_work")
        self.final_dir = final_dir or os.path.join(root_dir, "output", "final")
        self._max_workers = max(1, min(int(max_workers or MAX_CONCURRENT_REUP), 3))
        self._paused = False
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.Lock()
        self._threads: Dict[str, threading.Thread] = {}
        self._worker_state: Dict[str, Dict[str, Any]] = {}
        self._runtime_auth: Dict[str, str] = {"browser_cookies": "", "custom_cookies": ""}

        # Recover any stale running/interrupted jobs from a previous App restart without losing the queue
        self.store.requeue_interrupted_jobs()

    @property
    def max_workers(self) -> int:
        with self._lock:
            return self._max_workers

    def set_max_workers(self, count: int) -> int:
        val = max(1, min(int(count or MAX_CONCURRENT_REUP), 3))
        with self._lock:
            self._max_workers = val
        self._ensure_workers()
        self._wake_event.set()
        return val

    def set_runtime_auth(self, *, browser_cookies: str = "", custom_cookies: str = "") -> None:
        with self._lock:
            if browser_cookies:
                self._runtime_auth["browser_cookies"] = str(browser_cookies)
            if custom_cookies:
                self._runtime_auth["custom_cookies"] = str(custom_cookies)

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            self._paused = True
        return self.get_status()

    def resume(self) -> Dict[str, Any]:
        with self._lock:
            self._paused = False
        self._ensure_workers()
        self._wake_event.set()
        return self.get_status()

    def wake(self) -> None:
        self._ensure_workers()
        self._wake_event.set()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            threads = list(self._threads.values())
        for t in threads:
            if t.is_alive():
                t.join(timeout=timeout)

    def _get_runner(self) -> Callable[..., Dict[str, Any]]:
        if self._pipeline_runner is not None:
            return self._pipeline_runner
        import reup_pipeline
        return reup_pipeline.run_reup_pipeline

    def _ensure_workers(self) -> None:
        with self._lock:
            target = self._max_workers
            for idx in range(1, target + 1):
                wid = f"worker-{idx:02d}"
                t = self._threads.get(wid)
                if t is None or not t.is_alive():
                    self._worker_state.setdefault(wid, {"worker_id": wid, "state": "idle", "job_id": None})
                    nt = threading.Thread(
                        target=self._worker_loop,
                        args=(wid, idx),
                        name=f"ParallelReup_{wid}",
                        daemon=True,
                    )
                    self._threads[wid] = nt
                    nt.start()

    @staticmethod
    def _append_job_log(log_path: str, msg: str) -> None:
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{utc_now_iso()}] {msg}\n")
        except OSError:
            pass

    def _worker_loop(self, wid: str, slot_index: int) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                if slot_index > self._max_workers:
                    self._worker_state[wid] = {"worker_id": wid, "state": "stopped", "job_id": None}
                    return
                paused = self._paused

            if paused:
                with self._lock:
                    self._worker_state[wid] = {"worker_id": wid, "state": "paused", "job_id": None}
                self._wake_event.wait(timeout=1.0)
                self._wake_event.clear()
                continue

            job = self.store.claim_next_queued_job(wid)
            if not job:
                with self._lock:
                    self._worker_state[wid] = {"worker_id": wid, "state": "idle", "job_id": None}
                self._wake_event.wait(timeout=1.0)
                self._wake_event.clear()
                continue

            self._process_job(wid, job)

    def _process_job(self, wid: str, job: Dict[str, Any]) -> None:
        job_id = job["job_id"]
        job_work_dir = str(job.get("work_dir") or os.path.join(self.base_work_dir, job_id))
        os.makedirs(job_work_dir, exist_ok=True)
        log_path = str(job.get("log_path") or os.path.join(job_work_dir, "job.log"))
        cfg = sanitize_job_config(job.get("config") or {})
        with self._lock:
            browser_cookies = str(self._runtime_auth.get("browser_cookies") or "")
            custom_cookies = str(self._runtime_auth.get("custom_cookies") or "")

        def _set_state(state_name: str, pct: int, msg: str) -> None:
            with self._lock:
                self._worker_state[wid] = {
                    "worker_id": wid,
                    "state": state_name,
                    "job_id": job_id,
                    "video_key": job["video_key"],
                    "source_platform": job["source_platform"],
                    "source_url": job["source_url"],
                    "progress_percent": pct,
                    "progress_message": msg,
                }

        _set_state("downloading", 10, f"Đang tải {job['video_key']}...")
        self._append_job_log(log_path, f"[{wid}] Start job {job_id} ({job['video_key']}) work_dir={job_work_dir}")

        def _on_stage(stage: str, local_path: Optional[str] = None) -> None:
            if stage == "downloading":
                pct, msg, mapped_stage = 15, "Đang tải video nguồn...", "downloading"
            elif stage == "downloaded":
                pct, msg, mapped_stage = 35, "Đã tải xong, chuẩn bị xử lý...", "processing"
            else:
                pct, msg, mapped_stage = 55, "Đang xử lý AI / OmniVoice / FFmpeg...", "processing"
            _set_state(mapped_stage, pct, msg)
            self._append_job_log(log_path, f"[{wid}] Stage={stage} ({pct}%)")
            self.store.update_reup_job_stage(
                job_id,
                job_stage=mapped_stage,
                work_dir=job_work_dir,
                source_local_path=local_path,
                worker_id=wid,
                progress_percent=pct,
                progress_message=msg,
                log_path=log_path,
            )

        try:
            runner = self._get_runner()
            res = runner(
                source_url=job["source_url"],
                voice=cfg.get("voice", "nam_hai"),
                translation_mode=cfg.get("translation_mode", "viral"),
                frame_mode=cfg.get("frame_mode", "blur_bg"),
                mask_old_sub=bool(cfg.get("mask_old_sub", True)),
                anti_reup=bool(cfg.get("anti_reup", False)),
                mirror_video=bool(cfg.get("mirror_video", False)),
                original_volume=float(cfg.get("original_volume", 0.0) or 0.0),
                custom_prompt=cfg.get("custom_prompt", ""),
                output_filename=f"{job_id}.mp4",
                browser_cookies=browser_cookies,
                bgm_choice=cfg.get("bgm_choice", "random"),
                custom_cookies=custom_cookies,
                work_dir=job_work_dir,
                stage_cb=_on_stage,
            )
            out_path = str(res.get("video_path") or (os.path.join(self.final_dir, res["video_filename"]) if res.get("video_filename") else ""))
            updated = self.store.update_reup_job_status(
                job_id,
                status="completed",
                job_stage="completed",
                work_dir=job_work_dir,
                source_local_path=res.get("source_video"),
                output_filename=res.get("video_filename") or f"{job_id}.mp4",
                output_path=out_path,
                caption=res.get("caption", ""),
                progress_percent=100,
                progress_message="Hoàn thành xuất video",
            )
            if updated and updated["status"] == "completed":
                self._append_job_log(log_path, f"[{wid}] Completed -> {out_path}")
            else:
                err_msg = (updated or {}).get("error_message") or "MP4 output verification failed"
                self._append_job_log(log_path, f"[{wid}] Failed MP4 gate: {err_msg}")
        except Exception as exc:
            err_txt = str(exc)
            self._append_job_log(log_path, f"[{wid}] Failed: {err_txt}")
            self.store.update_reup_job_status(
                job_id,
                status="failed",
                job_stage="failed",
                work_dir=job_work_dir,
                error_message=err_txt,
                progress_message=f"Lỗi: {err_txt[:140]}",
            )
        finally:
            with self._lock:
                self._worker_state[wid] = {"worker_id": wid, "state": "idle", "job_id": None}

    def get_status(self) -> Dict[str, Any]:
        jobs = self.store.list_reup_jobs(limit=100)
        queued_jobs = [j for j in jobs if j.get("status") == "queued"]
        queued_jobs.sort(key=lambda x: x.get("created_at") or "")
        with self._lock:
            workers = [
                dict(self._worker_state.get(f"worker-{i:02d}", {"worker_id": f"worker-{i:02d}", "state": "idle", "job_id": None}))
                for i in range(1, self._max_workers + 1)
            ]
            paused = self._paused
            max_w = self._max_workers
        return {
            "max_workers": max_w,
            "paused": paused,
            "workers": workers,
            "queued_count": len(queued_jobs),
            "next_job": queued_jobs[0] if queued_jobs else None,
            "warehouse": self.store.get_warehouse_summary(),
        }
