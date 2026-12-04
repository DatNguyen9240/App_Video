"""
Non-blocking Market Intelligence Sync Service & Background Scheduler.

Handles:
  - Auto-sync on App_Video startup (daemon thread, non-blocking)
  - Periodic background sync (default 5 minutes, configurable)
  - Manual Sync Now & Telegram-triggered Sync Now under a single-flight lock
  - Incremental Drive synchronization (skips unchanged files via cursor + md5/mtime)
  - Optional local JSON file ingestion using the identical deduplication pipeline
"""

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .cloudflare_client import CloudflareBridgeClient
from .normalizer import is_archive_path
from .storage import MarketIntelligenceStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MarketSyncService:
    """Thread-safe incremental sync coordinator with background scheduler."""

    def __init__(
        self,
        store: MarketIntelligenceStore,
        client: CloudflareBridgeClient,
        default_interval_sec: int = 300,
        max_list_pages: int = 50,
    ):
        self.store = store
        self.client = client
        self.max_list_pages = max(1, int(max_list_pages))
        if self.store.get_state("sync_interval_seconds") is None:
            self.store.set_sync_interval_seconds(default_interval_sec)

        self._sync_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._auto_trigger_lock = threading.Lock()
        self._is_syncing = False
        self._last_auto_trigger_ts = 0.0
        self._seen_completed_markers: Dict[str, str] = {}
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None

    @property
    def is_syncing(self) -> bool:
        with self._state_lock:
            return self._is_syncing

    def get_interval_seconds(self) -> int:
        return self.store.get_sync_interval_seconds(300)

    def set_interval_seconds(self, seconds: int) -> int:
        updated = self.store.set_sync_interval_seconds(seconds)
        self._wake_event.set()
        return updated

    def start(self, sync_on_startup: bool = True):
        """Start periodic background sync thread (idempotent)."""
        if self._bg_thread and self._bg_thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._bg_thread = threading.Thread(
            target=self._background_loop,
            args=(sync_on_startup,),
            name="MarketSyncScheduler",
            daemon=True,
        )
        self._bg_thread.start()

    def stop(self, timeout: float = 2.0):
        self._stop_event.set()
        self._wake_event.set()
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=timeout)

    def _background_loop(self, sync_on_startup: bool):
        if sync_on_startup and not self._stop_event.is_set():
            try:
                if self.store.get_state("data_contract_v31_backfilled") != "1":
                    self.store.backfill_v31_metadata()
                    self.store.set_state("data_contract_v31_backfilled", "1")
            except Exception:
                pass
            try:
                self.sync_now(trigger_source="startup")
            except Exception:
                pass

        while not self._stop_event.is_set():
            interval = self.get_interval_seconds()
            self._wake_event.wait(timeout=interval)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            try:
                self.sync_now(trigger_source="scheduler")
            except Exception:
                pass

    def trigger_async_sync(self, trigger_source: str = "manual_ui") -> Dict[str, Any]:
        """Fire a non-blocking sync in a background thread so UI requests return immediately."""
        if self.is_syncing:
            return {"started": False, "already_running": True, "message": "Đang đồng bộ rồi."}

        t = threading.Thread(
            target=self.sync_now,
            kwargs={"trigger_source": trigger_source},
            name=f"MarketSync_{trigger_source}",
            daemon=True,
        )
        t.start()
        return {"started": True, "already_running": False}

    def maybe_trigger_sync_for_crawl_requests(
        self,
        crawl_items: Any,
        *,
        debounce_sec: float = 12.0,
    ) -> Dict[str, Any]:
        """Auto-trigger single-flight debounced background sync when Worker reports newly completed crawl artifacts."""
        if not isinstance(crawl_items, list) or not crawl_items:
            return {"triggered": False, "reason": "no_items"}
        if not self.client.is_configured():
            return {"triggered": False, "reason": "unconfigured"}

        with self._auto_trigger_lock:
            now_mono = time.monotonic()
            if self.is_syncing:
                return {"triggered": False, "reason": "already_syncing"}
            if self._last_auto_trigger_ts > 0.0 and (now_mono - self._last_auto_trigger_ts) < max(0.0, float(debounce_sec)):
                return {"triggered": False, "reason": "debounced"}

            last_sync_at = str(self.store.get_state("last_sync_at") or "").strip()
            last_sync_ts = 0.0
            if last_sync_at:
                try:
                    last_sync_ts = datetime.fromisoformat(last_sync_at.replace("Z", "+00:00")).timestamp()
                except Exception:
                    last_sync_ts = 0.0

            known_synced_fids = set()
            try:
                for rf in self.store.list_raw_files(limit=200, include_archived=True):
                    if rf.get("status") == "synced" and rf.get("file_id"):
                        known_synced_fids.add(str(rf["file_id"]))
            except Exception:
                pass

            candidate_updates: Dict[str, str] = {}
            for req in crawl_items:
                if not isinstance(req, dict):
                    continue
                req_status = str(req.get("status") or "").lower()
                exec_phase = str(req.get("execution_phase") or "").lower()
                req_id = str(req.get("id") or "").strip()
                if not req_id:
                    continue
                summary = {}
                raw_sum = req.get("result_summary_json")
                if isinstance(raw_sum, str) and raw_sum.strip():
                    try:
                        summary = json.loads(raw_sum)
                    except Exception:
                        summary = {}
                elif isinstance(req.get("result_summary"), dict):
                    summary = req.get("result_summary") or {}

                is_paused_checkpoint = (
                    req_status == "queued"
                    and exec_phase in ("paused", "blocked")
                    and bool(summary.get("run_id") or summary.get("is_checkpoint"))
                )
                if req_status != "completed" and not is_paused_checkpoint:
                    continue

                reg_status = str(summary.get("registry_sync_status") or "").lower().strip()
                if reg_status in ("pending", "error"):
                    continue

                rep_fid = str(req.get("report_file_id") or "").strip()
                data_fid = str((summary.get("drive_reconcile") or {}).get("data_file_id") or "").strip()
                upd_at = str(req.get("updated_at") or "").strip()
                run_id = str(summary.get("run_id") or "").strip()
                if not (rep_fid or run_id):
                    continue

                marker = f"{upd_at}|{rep_fid}|{data_fid}|{run_id}|{reg_status}"
                if self._seen_completed_markers.get(req_id) == marker:
                    continue

                needs_file_sync = bool(
                    (rep_fid and rep_fid not in known_synced_fids)
                    or (data_fid and data_fid not in known_synced_fids)
                )
                newer_than_sync = False
                if upd_at:
                    try:
                        req_ts = datetime.fromisoformat(upd_at.replace("Z", "+00:00")).timestamp()
                        if last_sync_ts <= 0.0 or req_ts > last_sync_ts:
                            newer_than_sync = True
                    except Exception:
                        newer_than_sync = not bool(last_sync_at)

                if needs_file_sync or newer_than_sync:
                    candidate_updates[req_id] = marker

            if not candidate_updates:
                return {"triggered": False, "reason": "up_to_date"}

            self._seen_completed_markers.update(candidate_updates)
            self._last_auto_trigger_ts = now_mono
            sync_res = self.trigger_async_sync(trigger_source="auto_crawl_result")
            return {
                "triggered": bool(sync_res.get("started")),
                "reason": "started" if sync_res.get("started") else "already_syncing",
                "matched_request_ids": sorted(candidate_updates.keys()),
            }

    def _paginate_drive_listing(
        self,
        list_fn,
        cursor: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[List[str]]]:
        """Paginate a Worker Drive file listing endpoint cleanly with duplicate-token guards."""
        all_files: List[Dict[str, Any]] = []
        seen_fids = set()
        seen_page_tokens = set()
        page_token = None
        pagination_error: Optional[str] = None
        active_file_ids: Optional[List[str]] = None
        for page_idx in range(self.max_list_pages):
            listing = list_fn(cursor=cursor, limit=100, page_token=page_token)
            if listing.get("status") == "partial_error" or listing.get("partial_error"):
                pagination_error = f"Worker pagination partial_error ({listing.get('partial_error') or 'incomplete'})"
            if not pagination_error and page_token is None and isinstance(listing.get("active_file_ids"), list):
                active_file_ids = [str(fid) for fid in listing.get("active_file_ids") if fid]
            page_files = listing.get("files", []) or []
            for fmeta in page_files:
                fid = fmeta.get("file_id") or fmeta.get("id")
                if fid and fid not in seen_fids:
                    seen_fids.add(fid)
                    all_files.append(fmeta)
            if pagination_error:
                break
            has_more = bool(listing.get("has_more"))
            next_pt = listing.get("next_page_token")
            if not has_more:
                break
            if not next_pt:
                pagination_error = "Pagination partial_error: has_more=true nhưng thiếu next_page_token"
                break
            if next_pt == page_token or next_pt in seen_page_tokens:
                pagination_error = f"Pagination partial_error: token phân trang bị lặp ({next_pt})"
                break
            if page_idx >= self.max_list_pages - 1:
                pagination_error = f"Pagination partial_error: vượt giới hạn {self.max_list_pages} trang"
                break
            seen_page_tokens.add(next_pt)
            page_token = next_pt
        return all_files, pagination_error, active_file_ids

    @staticmethod
    def _is_creator_crawler_threads_file(folder_path: Optional[str], file_name: str) -> bool:
        """Return True only for Threads folder JSON files in Creator_Crawler (excluding audit/checkpoint/Douyin/Bilibili)."""
        clean_folder = str(folder_path or "").strip("/").lower()
        top_folder = clean_folder.split("/")[0].strip() if clean_folder else ""
        if top_folder != "threads":
            return False
        low_name = str(file_name or "").strip().lower()
        if any(bad in low_name for bad in ("audit", "checkpoint", "douyin", "bilibili")):
            return False
        return True

    def _supports_reup_files(self) -> bool:
        if not (callable(getattr(self.client, "list_reup_files", None)) and callable(getattr(self.client, "download_reup_file", None))):
            return False
        if isinstance(self.client, CloudflareBridgeClient):
            if (
                type(self.client).list_market_files is not CloudflareBridgeClient.list_market_files
                and type(self.client).list_reup_files is CloudflareBridgeClient.list_reup_files
            ):
                return False
        return True

    def sync_now(
        self,
        trigger_source: str = "manual_ui",
        command_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute one full incremental sync pass under single-flight lock."""
        with self._sync_lock:
            with self._state_lock:
                self._is_syncing = True

            self.client.reload_config()
            run_id = self.store.create_sync_run(trigger_source=trigger_source, command_id=command_id)
            self.store.set_state("last_sync_status", "syncing")

            files_checked = 0
            files_downloaded = 0
            records_parsed = 0
            records_inserted = 0
            records_updated = 0
            records_deduped = 0
            new_count = 0
            new_qualified_count = 0
            duplicate_count = 0
            engagement_updated_count = 0
            missing_views_count = 0
            scanned_count = 0
            rejected_count = 0
            registry_items = []
            registry_sync_status = "skipped"
            registry_sync_error = None

            try:
                if not self.client.is_configured():
                    err = "Thiếu CLOUDFLARE_APP_TOKEN — chưa thể kết nối Cloudflare Worker."
                    self.store.set_state("last_sync_status", "unconfigured")
                    self.store.set_state("last_error", err)
                    self.store.finish_sync_run(
                        run_id,
                        status="failed",
                        error_message=err,
                    )
                    return {
                        "run_id": run_id,
                        "status": "failed",
                        "unconfigured": True,
                        "files_checked": 0,
                        "files_downloaded": 0,
                        "records_parsed": 0,
                        "records_inserted": 0,
                        "records_updated": 0,
                        "records_deduped": 0,
                        "error_message": err,
                        "finished_at": _utc_now_iso(),
                    }

                cursor = self.store.get_state("drive_cursor")
                min_threads_mtime = self.store.get_state("threads_min_keep_modified_time")
                all_files, pagination_error, active_file_ids = self._paginate_drive_listing(
                    self.client.list_market_files,
                    cursor,
                )

                files = sorted(
                    all_files,
                    key=lambda x: (
                        1 if "_corrected" in str(x.get("name") or "").lower() else 0,
                        str(x.get("modified_time") or x.get("modifiedTime") or ""),
                        str(x.get("file_id") or x.get("id") or ""),
                    ),
                )
                latest_mtime = cursor

                file_errors = []
                explicitly_archived_fids = []
                for fmeta in files:
                    fid = fmeta.get("file_id") or fmeta.get("id")
                    fname = fmeta.get("name") or f"{fid}.json"
                    mtime = fmeta.get("modified_time") or fmeta.get("modifiedTime")
                    md5 = fmeta.get("md5_checksum") or fmeta.get("md5Checksum")
                    folder_path = fmeta.get("folder_path")
                    platform_hint = fmeta.get("platform_hint")

                    if is_archive_path(folder_path) or is_archive_path(fname):
                        if fid:
                            explicitly_archived_fids.append(str(fid))
                        if mtime and (not latest_mtime or mtime > latest_mtime):
                            latest_mtime = mtime
                        continue

                    if min_threads_mtime and mtime and str(mtime) < str(min_threads_mtime):
                        is_threads_src = (
                            str(platform_hint or "").lower() == "threads"
                            or str(folder_path or "").strip("/").lower().startswith("threads")
                            or "threads" in str(fname or "").lower()
                        )
                        if is_threads_src:
                            if not latest_mtime or mtime > latest_mtime:
                                latest_mtime = mtime
                            continue

                    files_checked += 1
                    if not fid:
                        continue

                    if self.store.is_file_unchanged(fid, modified_time=mtime, md5_checksum=md5):
                        if mtime and (not latest_mtime or mtime > latest_mtime):
                            latest_mtime = mtime
                        continue

                    try:
                        raw_bytes, dl_meta = self.client.download_market_file(fid)
                        ingest_res = self.store.ingest_raw_file(
                            file_id=fid,
                            file_name=fname,
                            raw_bytes=raw_bytes,
                            modified_time=mtime or dl_meta.get("modified_time"),
                            md5_checksum=md5 or dl_meta.get("md5_checksum"),
                            folder_path=folder_path,
                            platform_hint=platform_hint,
                        )
                        files_downloaded += 1
                        records_parsed += ingest_res["parsed"]
                        records_inserted += ingest_res["inserted"]
                        records_updated += ingest_res["updated"]
                        records_deduped += ingest_res["deduped"]
                        new_count += int(ingest_res.get("new_count") if ingest_res.get("new_count") is not None else ingest_res["inserted"])
                        new_qualified_count += int(ingest_res.get("new_qualified_count") or 0)
                        duplicate_count += int(ingest_res.get("duplicate_count") if ingest_res.get("duplicate_count") is not None else ingest_res["deduped"])
                        engagement_updated_count += int(ingest_res.get("engagement_updated_count") or 0)
                        missing_views_count += int(ingest_res.get("missing_views_count") or 0)
                        scanned_count += int(ingest_res.get("scanned_count") or ingest_res["parsed"])
                        rejected_count += int(ingest_res.get("rejected_count") or 0)
                        if isinstance(ingest_res.get("registry_items"), list):
                            registry_items.extend(ingest_res["registry_items"])
                        if mtime and (not latest_mtime or mtime > latest_mtime):
                            latest_mtime = mtime
                    except Exception as file_exc:
                        file_errors.append(f"{fname}: {file_exc}")

                # Source 2: Creator_Crawler/Threads (separate cursor `reup_threads_drive_cursor`)
                reup_cursor = self.store.get_state("reup_threads_drive_cursor")
                reup_latest_mtime = reup_cursor
                reup_pagination_error: Optional[str] = None
                reup_file_errors: List[str] = []
                reup_active_file_ids: Optional[List[str]] = None
                has_reup_api = self._supports_reup_files()
                if has_reup_api:
                    try:
                        reup_files_raw, reup_pagination_error, reup_active_file_ids = self._paginate_drive_listing(
                            self.client.list_reup_files,
                            reup_cursor,
                        )
                    except Exception as reup_list_exc:
                        if "HTTP 404" in str(reup_list_exc):
                            reup_files_raw = []
                            reup_pagination_error = None
                            reup_active_file_ids = None
                        else:
                            reup_files_raw = []
                            reup_pagination_error = f"Creator_Crawler/Threads list failed: {reup_list_exc}"

                    reup_files_sorted = sorted(
                        reup_files_raw,
                        key=lambda x: (
                            1 if "_corrected" in str(x.get("name") or "").lower() else 0,
                            str(x.get("modified_time") or x.get("modifiedTime") or ""),
                            str(x.get("file_id") or x.get("id") or ""),
                        ),
                    )
                    for fmeta in reup_files_sorted:
                        fid = fmeta.get("file_id") or fmeta.get("id")
                        fname = fmeta.get("name") or f"{fid}.json"
                        mtime = fmeta.get("modified_time") or fmeta.get("modifiedTime")
                        md5 = fmeta.get("md5_checksum") or fmeta.get("md5Checksum")
                        folder_path = fmeta.get("folder_path")

                        if is_archive_path(folder_path) or is_archive_path(fname):
                            if fid:
                                explicitly_archived_fids.append(str(fid))
                            if mtime and (not reup_latest_mtime or mtime > reup_latest_mtime):
                                reup_latest_mtime = mtime
                            continue

                        # Route strictly: skip Douyin/Bilibili/audit BEFORE downloading
                        if not self._is_creator_crawler_threads_file(folder_path, fname):
                            if mtime and (not reup_latest_mtime or mtime > reup_latest_mtime):
                                reup_latest_mtime = mtime
                            continue

                        if min_threads_mtime and mtime and str(mtime) < str(min_threads_mtime):
                            if not reup_latest_mtime or mtime > reup_latest_mtime:
                                reup_latest_mtime = mtime
                            continue

                        files_checked += 1
                        if not fid:
                            continue
                        if self.store.is_file_unchanged(fid, modified_time=mtime, md5_checksum=md5):
                            if mtime and (not reup_latest_mtime or mtime > reup_latest_mtime):
                                reup_latest_mtime = mtime
                            continue

                        try:
                            raw_bytes, dl_meta = self.client.download_reup_file(fid)
                            ingest_res = self.store.ingest_raw_file(
                                file_id=fid,
                                file_name=fname,
                                raw_bytes=raw_bytes,
                                modified_time=mtime or dl_meta.get("modified_time"),
                                md5_checksum=md5 or dl_meta.get("md5_checksum"),
                                folder_path=folder_path,
                                platform_hint="threads",
                            )
                            files_downloaded += 1
                            records_parsed += ingest_res["parsed"]
                            records_inserted += ingest_res["inserted"]
                            records_updated += ingest_res["updated"]
                            records_deduped += ingest_res["deduped"]
                            new_count += int(ingest_res.get("new_count") if ingest_res.get("new_count") is not None else ingest_res["inserted"])
                            new_qualified_count += int(ingest_res.get("new_qualified_count") or 0)
                            duplicate_count += int(ingest_res.get("duplicate_count") if ingest_res.get("duplicate_count") is not None else ingest_res["deduped"])
                            engagement_updated_count += int(ingest_res.get("engagement_updated_count") or 0)
                            missing_views_count += int(ingest_res.get("missing_views_count") or 0)
                            scanned_count += int(ingest_res.get("scanned_count") or ingest_res["parsed"])
                            rejected_count += int(ingest_res.get("rejected_count") or 0)
                            if isinstance(ingest_res.get("registry_items"), list):
                                registry_items.extend(ingest_res["registry_items"])
                            if mtime and (not reup_latest_mtime or mtime > reup_latest_mtime):
                                reup_latest_mtime = mtime
                        except Exception as file_exc:
                            reup_file_errors.append(f"{fname}: {file_exc}")

                all_errors = list(file_errors) + list(reup_file_errors)
                if pagination_error:
                    all_errors.append(pagination_error)
                if reup_pagination_error:
                    all_errors.append(reup_pagination_error)
                all_ok = len(all_errors) == 0

                if explicitly_archived_fids:
                    self.store.mark_files_archived(explicitly_archived_fids)
                if not pagination_error and not file_errors and active_file_ids is not None:
                    combined_active_ids = list(active_file_ids)
                    if reup_active_file_ids is not None and not reup_pagination_error and not reup_file_errors:
                        combined_active_ids.extend(reup_active_file_ids)
                        self.store.reconcile_moved_archive_files(combined_active_ids)
                    elif not has_reup_api:
                        self.store.reconcile_moved_archive_files(combined_active_ids)

                # Commit each source's cursor independently when that source succeeded cleanly
                if not pagination_error and not file_errors and latest_mtime:
                    self.store.set_state("drive_cursor", latest_mtime)
                if not reup_pagination_error and not reup_file_errors and reup_latest_mtime:
                    self.store.set_state("reup_threads_drive_cursor", reup_latest_mtime)

                now_iso = _utc_now_iso()
                final_status = "completed" if all_ok else "partial_error"
                err_msg = "; ".join(all_errors) if all_errors else None

                self.store.set_state("last_sync_at", now_iso)
                self.store.set_state("last_sync_status", "ok" if all_ok else "partial_error")
                self.store.set_state("last_error", err_msg or "")

                if registry_items:
                    self.store.enqueue_registry_batch(registry_items, run_id=run_id, chunk_size=100)

                pending_batches = self.store.list_pending_registry_batches(limit=50)
                if pending_batches and hasattr(self.client, "record_cross_run_dedup"):
                    registry_sync_status = "ok"
                    for batch in pending_batches:
                        try:
                            self.client.record_cross_run_dedup(batch["items"], run_id=batch.get("run_id") or run_id, batch_size=100)
                            self.store.ack_registry_batch(batch["id"])
                        except Exception as reg_exc:
                            registry_sync_status = "error"
                            registry_sync_error = str(reg_exc)
                            self.store.mark_registry_batch_failed(batch["id"], registry_sync_error)
                            break

                self.store.finish_sync_run(
                    run_id,
                    status=final_status,
                    files_checked=files_checked,
                    files_downloaded=files_downloaded,
                    records_parsed=records_parsed,
                    records_inserted=records_inserted,
                    records_updated=records_updated,
                    records_deduped=records_deduped,
                    error_message=err_msg,
                    new_count=new_count,
                    duplicate_count=duplicate_count,
                    updated_count=engagement_updated_count,
                    missing_views_count=missing_views_count,
                    scanned_count=scanned_count,
                    rejected_count=rejected_count,
                )

                stats = self.store.get_stats()
                return {
                    "run_id": run_id,
                    "status": final_status,
                    "partial_error": not all_ok,
                    "pagination_error": pagination_error,
                    "cursor_committed": bool(all_ok and latest_mtime),
                    "files_checked": files_checked,
                    "files_downloaded": files_downloaded,
                    "records_parsed": records_parsed,
                    "records_inserted": records_inserted,
                    "records_updated": records_updated,
                    "records_deduped": records_deduped,
                    "new_count": new_count,
                    "new_qualified_count": new_qualified_count,
                    "duplicate_count": duplicate_count,
                    "engagement_updated_count": engagement_updated_count,
                    "missing_views_count": missing_views_count,
                    "scanned_count": scanned_count,
                    "rejected_count": rejected_count,
                    "registry_sync_status": registry_sync_status,
                    "registry_sync_error": registry_sync_error,
                    "total_items": stats["total_items"],
                    "by_platform": stats["by_platform"],
                    "error_message": err_msg,
                    "finished_at": now_iso,
                }
            except Exception as exc:
                err_msg = str(exc)
                now_iso = _utc_now_iso()
                self.store.set_state("last_sync_at", now_iso)
                self.store.set_state("last_sync_status", "error")
                self.store.set_state("last_error", err_msg)
                self.store.finish_sync_run(
                    run_id,
                    status="failed",
                    files_checked=files_checked,
                    files_downloaded=files_downloaded,
                    records_parsed=records_parsed,
                    records_inserted=records_inserted,
                    records_updated=records_updated,
                    records_deduped=records_deduped,
                    error_message=err_msg,
                )
                return {
                    "run_id": run_id,
                    "status": "failed",
                    "files_checked": files_checked,
                    "files_downloaded": files_downloaded,
                    "records_parsed": records_parsed,
                    "records_inserted": records_inserted,
                    "records_updated": records_updated,
                    "records_deduped": records_deduped,
                    "error_message": err_msg,
                    "finished_at": now_iso,
                }
            finally:
                with self._state_lock:
                    self._is_syncing = False

    def ingest_local_file(self, filepath: str, platform_hint: Optional[str] = None) -> Dict[str, int]:
        """Ingest a local JSON file through the identical raw+normalized+dedup pipeline."""
        abs_path = os.path.abspath(filepath)
        with open(abs_path, "rb") as f:
            raw_bytes = f.read()
        file_name = os.path.basename(abs_path)
        mtime = datetime.fromtimestamp(os.path.getmtime(abs_path), tz=timezone.utc).isoformat()
        file_id = f"local_{file_name}"
        return self.store.ingest_raw_file(
            file_id=file_id,
            file_name=file_name,
            raw_bytes=raw_bytes,
            modified_time=mtime,
            folder_path="local_import",
            platform_hint=platform_hint,
        )
