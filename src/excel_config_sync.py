"""Excel (.xlsx) Configuration Sync & Auto-Trigger Watcher for AutoPub Server.

Allows managing OAuth platform credentials (FACEBOOK, YOUTUBE, THREADS, TIKTOK)
and the target Google Drive folder ID/URL in a local `.xlsx` workbook, then
automatically pushes updates to the Railway NestJS backend whenever the user
saves the workbook in Excel (Ctrl+S).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import openpyxl
import requests

SUPPORTED_PLATFORMS = ("FACEBOOK", "YOUTUBE", "THREADS", "TIKTOK")
DEFAULT_EXCEL_REL_PATH = "config/autopub_config.xlsx"


def _to_bool(val: Any, default: bool = True) -> bool:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "y", "on", "active", "co", "có"):
        return True
    if s in ("false", "0", "no", "n", "off", "inactive", "khong", "không"):
        return False
    return default


def resolve_excel_path(base_dir: Path, raw_path: Optional[str]) -> Path:
    text = str(raw_path or "").strip() or DEFAULT_EXCEL_REL_PATH
    p = Path(text)
    if not p.is_absolute():
        p = base_dir / p
    return p.resolve()


def _prefs_file(base_dir: Path) -> Path:
    return base_dir / "output" / ".excel_sync_prefs.json"


def _state_file(base_dir: Path) -> Path:
    return base_dir / "output" / ".excel_sync_state.json"


def load_excel_prefs(base_dir: Path) -> Dict[str, Any]:
    path = _prefs_file(base_dir)
    defaults = {
        "excel_path": DEFAULT_EXCEL_REL_PATH,
        "watch_enabled": True,
    }
    if not path.is_file():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "excel_path": str(data.get("excel_path") or DEFAULT_EXCEL_REL_PATH).strip(),
                "watch_enabled": bool(data.get("watch_enabled", True)),
            }
    except Exception:
        pass
    return defaults


def save_excel_prefs(base_dir: Path, prefs: Dict[str, Any]) -> Dict[str, Any]:
    cur = load_excel_prefs(base_dir)
    merged = {
        "excel_path": str(prefs.get("excel_path", cur["excel_path"]) or DEFAULT_EXCEL_REL_PATH).strip(),
        "watch_enabled": bool(prefs.get("watch_enabled", cur["watch_enabled"])),
    }
    fp = _prefs_file(base_dir)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def load_excel_state(base_dir: Path) -> Dict[str, Any]:
    path = _state_file(base_dir)
    if not path.is_file():
        return {"last_hash": "", "last_sync": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"last_hash": "", "last_sync": None}


def save_excel_state(base_dir: Path, state: Dict[str, Any]) -> None:
    fp = _state_file(base_dir)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_excel_config(xlsx_path: Path) -> Dict[str, Any]:
    if not xlsx_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file Excel: {xlsx_path}")

    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    try:
        platforms: List[Dict[str, Any]] = []
        if "OAuth_Platforms" in wb.sheetnames:
            ws = wb["OAuth_Platforms"]
            rows = list(ws.iter_rows(values_only=True))
            if rows:
                headers = [str(c or "").strip().lower() for c in rows[0]]
                idx = {name: i for i, name in enumerate(headers) if name}
                for r in rows[1:]:
                    if not r:
                        continue
                    plat_idx = idx.get("platform", 0)
                    plat = str(r[plat_idx] if plat_idx < len(r) else "" or "").strip().upper()
                    if plat not in SUPPORTED_PLATFORMS:
                        continue

                    def _cell(col_name: str, fallback_idx: Optional[int] = None) -> str:
                        ci = idx.get(col_name, fallback_idx)
                        if ci is None or ci >= len(r):
                            return ""
                        v = r[ci]
                        return "" if v is None else str(v).strip()

                    app_id = _cell("app_id", 1)
                    if not app_id:
                        continue
                    app_secret = _cell("app_secret", 2)
                    redirect_uri = _cell("redirect_uri", 3)
                    is_active_raw = r[idx["is_active"]] if "is_active" in idx and idx["is_active"] < len(r) else True
                    platforms.append({
                        "platform": plat,
                        "appId": app_id,
                        "appSecret": app_secret,
                        "redirectUri": redirect_uri,
                        "isActive": _to_bool(is_active_raw, True),
                    })

        drive_folder = ""
        if "Google_Drive" in wb.sheetnames:
            ws_d = wb["Google_Drive"]
            for r in ws_d.iter_rows(values_only=True):
                if not r or len(r) < 2:
                    continue
                k = str(r[0] or "").strip().lower()
                if k in ("folder_id_or_url", "folder_id", "google_drive_folder_id"):
                    drive_folder = "" if r[1] is None else str(r[1]).strip()
                    break

        return {
            "platforms": platforms,
            "drive_folder_id": drive_folder,
        }
    finally:
        wb.close()


def export_excel_template(
    *,
    xlsx_path: Path,
    api_base: str,
    auth_headers: Dict[str, str],
) -> Dict[str, Any]:
    existing_by_plat: Dict[str, Dict[str, Any]] = {}
    drive_folder_val = ""
    fetched_from_server = False

    try:
        r_cfg = requests.get(f"{api_base}/settings/platform-configs", headers=auth_headers, timeout=8)
        if r_cfg.status_code == 200 and isinstance(r_cfg.json(), list):
            fetched_from_server = True
            for item in r_cfg.json():
                p = str(item.get("platform") or "").upper()
                if p:
                    existing_by_plat[p] = item
    except Exception:
        pass

    try:
        r_drv = requests.get(f"{api_base}/media/gdrive/status", headers=auth_headers, timeout=8)
        if r_drv.status_code == 200:
            drive_folder_val = str((r_drv.json() or {}).get("folderId") or "").strip()
    except Exception:
        pass

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "OAuth_Platforms"
    ws.append(["platform", "app_id", "app_secret", "redirect_uri", "is_active", "notes"])

    notes_map = {
        "FACEBOOK": "Meta App ID & Secret (để trống app_secret nếu giữ nguyên secret trên server)",
        "YOUTUBE": "Google Client ID & Secret (dùng chung cho YouTube & Google Drive)",
        "THREADS": "Threads App ID & Secret",
        "TIKTOK": "TikTok Client Key & Secret",
    }

    for plat in SUPPORTED_PLATFORMS:
        info = existing_by_plat.get(plat, {})
        ws.append([
            plat,
            info.get("appId") or "",
            "",  # Never write decrypted secrets back into Excel
            info.get("redirectUri") or "",
            bool(info.get("isActive", True)),
            notes_map.get(plat, ""),
        ])

    for col, width in (("A", 14), ("B", 38), ("C", 38), ("D", 58), ("E", 12), ("F", 56)):
        ws.column_dimensions[col].width = width

    ws_d = wb.create_sheet("Google_Drive")
    ws_d.append(["key", "value", "notes"])
    ws_d.append([
        "folder_id_or_url",
        drive_folder_val,
        "Dán Folder ID hoặc full link https://drive.google.com/drive/folders/... của thư mục chứa MP4",
    ])
    for col, width in (("A", 22), ("B", 64), ("C", 64)):
        ws_d.column_dimensions[col].width = width

    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(xlsx_path)

    return {
        "excel_path": str(xlsx_path),
        "fetched_from_server": fetched_from_server,
        "hash": file_sha256(xlsx_path),
    }


def sync_excel_to_server(
    *,
    base_dir: Path,
    xlsx_path: Path,
    api_base: str,
    auth_headers: Dict[str, str],
    trigger: str = "manual",
) -> Dict[str, Any]:
    parsed = parse_excel_config(xlsx_path)
    synced_platforms: List[str] = []
    errors: List[str] = []

    for row in parsed["platforms"]:
        plat = row["platform"]
        payload: Dict[str, Any] = {
            "appId": row["appId"],
            "isActive": row["isActive"],
        }
        if row.get("appSecret"):
            payload["appSecret"] = row["appSecret"]
        if row.get("redirectUri"):
            payload["redirectUri"] = row["redirectUri"]

        try:
            resp = requests.put(
                f"{api_base}/settings/platform-configs/{plat}",
                headers={**auth_headers, "Content-Type": "application/json"},
                json=payload,
                timeout=15,
            )
            if resp.status_code < 400:
                synced_platforms.append(plat)
            else:
                msg = ""
                try:
                    msg = resp.json().get("message") or resp.text[:200]
                except Exception:
                    msg = resp.text[:200]
                errors.append(f"{plat}: {msg} (HTTP {resp.status_code})")
        except requests.RequestException as exc:
            errors.append(f"{plat}: {exc}")

    synced_drive_folder: Optional[str] = None
    drive_folder = parsed.get("drive_folder_id") or ""
    if drive_folder:
        try:
            resp = requests.put(
                f"{api_base}/media/gdrive/config",
                headers={**auth_headers, "Content-Type": "application/json"},
                json={"folderId": drive_folder},
                timeout=15,
            )
            if resp.status_code < 400:
                synced_drive_folder = (resp.json() or {}).get("folderId") or drive_folder
            else:
                msg = ""
                try:
                    msg = resp.json().get("message") or resp.text[:200]
                except Exception:
                    msg = resp.text[:200]
                errors.append(f"Google_Drive: {msg} (HTTP {resp.status_code})")
        except requests.RequestException as exc:
            errors.append(f"Google_Drive: {exc}")

    current_hash = file_sha256(xlsx_path)
    summary = {
        "ok": len(errors) == 0,
        "trigger": trigger,
        "excel_path": str(xlsx_path),
        "synced_platforms": synced_platforms,
        "synced_drive_folder": synced_drive_folder,
        "errors": errors,
        "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hash": current_hash,
    }
    save_excel_state(base_dir, {"last_hash": current_hash if not errors else "", "last_sync": summary})
    return summary


class ExcelConfigWatcher:
    """Watches the configured .xlsx file for Ctrl+S saves and triggers server sync."""

    def __init__(
        self,
        *,
        base_dir: Path,
        api_base_fn: Callable[[], str],
        headers_fn: Callable[[], Dict[str, str]],
        poll_interval_sec: float = 2.0,
    ):
        self.base_dir = base_dir
        self.api_base_fn = api_base_fn
        self.headers_fn = headers_fn
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._last_sig: Optional[tuple] = None

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="excel-config-watcher", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop_event.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)

    def _loop(self):
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval_sec)

    def check_once(self) -> Optional[Dict[str, Any]]:
        prefs = load_excel_prefs(self.base_dir)
        if not prefs.get("watch_enabled"):
            return None
        xlsx_path = resolve_excel_path(self.base_dir, prefs.get("excel_path"))
        if xlsx_path.name.startswith("~$") or not xlsx_path.is_file():
            self._last_sig = None
            return None

        try:
            st = xlsx_path.stat()
        except OSError:
            return None

        sig = (st.st_mtime_ns, st.st_size)
        if self._last_sig is None:
            # Prime initial signature; sync only if file hash changed since last saved sync
            self._last_sig = sig
            prev_hash = load_excel_state(self.base_dir).get("last_hash") or ""
            try:
                cur_hash = file_sha256(xlsx_path)
            except OSError:
                return None
            if not prev_hash or cur_hash == prev_hash:
                return None
        elif sig == self._last_sig:
            return None
        else:
            # Debounce slightly so Excel finishes its atomic save/rename
            time.sleep(0.6)
            try:
                st2 = xlsx_path.stat()
                self._last_sig = (st2.st_mtime_ns, st2.st_size)
            except OSError:
                return None

        headers = self.headers_fn()
        if not headers.get("Authorization"):
            # Wait until user logs into AutoPub Workspace in production
            return None

        cur_hash = file_sha256(xlsx_path)
        prev_hash = load_excel_state(self.base_dir).get("last_hash") or ""
        if cur_hash == prev_hash:
            return None

        return sync_excel_to_server(
            base_dir=self.base_dir,
            xlsx_path=xlsx_path,
            api_base=self.api_base_fn(),
            auth_headers=headers,
            trigger="auto_save",
        )
