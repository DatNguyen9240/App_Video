"""Read Creator_Crawler JSON from a private, explicitly configured Drive folder."""

import os
import re
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from .drive_output import (
    DriveOutputError, GoogleDriveOAuth, GoogleDriveOutput, WindowsCredentialStore,
)


CREATOR_DRIVE_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"


class GoogleDriveCreatorInput(GoogleDriveOutput):
    """Dedicated Creator input transport; never calls Market Worker endpoints."""

    def __init__(self, store, oauth: Optional[GoogleDriveOAuth] = None, *, folder_id: Optional[str] = None, opener=None):
        oauth = oauth or GoogleDriveOAuth(
            store, scope=CREATOR_DRIVE_READ_SCOPE,
            credential_store=WindowsCredentialStore("App_Video.CreatorCrawler.GoogleDriveReadOnly"),
        )
        super().__init__(store, oauth, **({"opener": opener} if opener else {}))
        self.folder_id = str(folder_id or store.get_state("creator_drive_folder_id") or os.environ.get("CREATOR_CRAWLER_DRIVE_FOLDER_ID") or "").strip()

    def set_folder_id(self, folder_id: str) -> None:
        folder_id = str(folder_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,}", folder_id):
            raise DriveOutputError("Creator_Crawler Drive folder ID không hợp lệ.")
        if folder_id != self.folder_id:
            self.store.set_state("creator_drive_page_token", None)
            self.store.set_state("creator_drive_cursor", None)
        self.folder_id = folder_id
        self.store.set_state("creator_drive_folder_id", folder_id)

    def reload_config(self) -> None:
        if not self.folder_id:
            self.folder_id = str(os.environ.get("CREATOR_CRAWLER_DRIVE_FOLDER_ID") or "").strip()

    def is_configured(self) -> bool:
        return bool(self.folder_id and self.oauth.status()["configured"] and self.oauth.status()["connected"])

    def status(self) -> Dict[str, Any]:
        return {**self.oauth.status(), "scope_folder_id": self.folder_id or None}

    def _verified_folder(self) -> str:
        if not self.folder_id or not re.fullmatch(r"[A-Za-z0-9_-]{10,}", self.folder_id):
            raise DriveOutputError("Thiếu hoặc sai CREATOR_CRAWLER_DRIVE_FOLDER_ID.")
        meta = self._api_json(
            "GET", f"/files/{urllib.parse.quote(self.folder_id, safe='')}",
            query={"fields": "id,name,mimeType,trashed"},
        )
        if not meta or meta.get("mimeType") != "application/vnd.google-apps.folder" or meta.get("trashed"):
            raise DriveOutputError("Creator_Crawler folder không tồn tại hoặc không có quyền đọc.")
        return self.folder_id

    def list_creator_files(self, *, cursor=None, limit=100, page_token=None) -> Dict[str, Any]:
        folder = self._verified_folder()
        q_folder = folder.replace("'", "\\'")
        if cursor and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z", str(cursor)):
            raise DriveOutputError("Creator Drive cursor không hợp lệ.")
        q_modified = f" and modifiedTime >= '{cursor}'" if cursor else ""
        query = {
                "q": f"'{q_folder}' in parents and trashed = false{q_modified}",
                "pageSize": min(max(1, int(limit)), 1000),
                "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,parents,modifiedTime,md5Checksum,size)",
                "orderBy": "modifiedTime asc",
        }
        if page_token:
            query["pageToken"] = page_token
        result = self._api_json("GET", "/files", query=query) or {}
        files = []
        for item in result.get("files") or []:
            name = str(item.get("name") or "")
            if not name.lower().startswith("creator_crawl_") or not name.lower().endswith(".json"):
                continue
            if folder not in (item.get("parents") or []):
                continue
            files.append({
                "file_id": item["id"], "name": name, "folder_id": folder,
                "modified_time": item.get("modifiedTime"), "md5_checksum": item.get("md5Checksum"),
                "folder_path": "Creator_Crawler",
            })
        return {
            "files": files, "scope_folder_id": folder,
            "has_more": bool(result.get("nextPageToken")),
            "next_page_token": result.get("nextPageToken"),
            "partial_error": "Drive incompleteSearch" if result.get("incompleteSearch") else None,
        }

    def download_creator_file(self, file_id: str) -> Tuple[bytes, Dict[str, Any]]:
        folder = self._verified_folder()
        quoted = urllib.parse.quote(str(file_id), safe="")
        meta = self._api_json("GET", f"/files/{quoted}", query={"fields": "id,name,mimeType,parents,modifiedTime,md5Checksum,size,trashed"})
        if not meta or folder not in (meta.get("parents") or []) or meta.get("trashed"):
            raise DriveOutputError("JSON không thuộc thư mục Creator_Crawler đã cấu hình.")
        if not str(meta.get("name") or "").lower().endswith(".json"):
            raise DriveOutputError("File Creator không phải JSON.")
        if int(meta.get("size") or 0) > 50_000_000:
            raise DriveOutputError("JSON Creator vượt giới hạn tải 50 MB.")
        response = self._request("GET", f"https://www.googleapis.com/drive/v3/files/{quoted}?alt=media")
        if response is None:
            raise DriveOutputError("Không tải được JSON Creator từ Drive.")
        with response:
            data = response.read()
        if len(data) > 50_000_000:
            raise DriveOutputError("JSON Creator vượt giới hạn tải 50 MB.")
        return data, {"modified_time": meta.get("modifiedTime"), "md5_checksum": meta.get("md5Checksum")}
