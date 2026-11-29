"""Private Google Drive output for completed Creator Reup products."""

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_API = "https://www.googleapis.com/drive/v3"
GOOGLE_DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"


class DriveOutputError(RuntimeError):
    """Raised when a private Drive product cannot be safely uploaded or verified."""


class WindowsCredentialStore:
    """Keep a single Drive refresh token in the current Windows user's Credential Manager."""

    def __init__(self, target: str = "App_Video.CreatorReup.GoogleDrive"):
        self.target = target

    def _api(self):
        if os.name != "nt":
            raise DriveOutputError("Google Drive OAuth cần Windows Credential Manager trên Windows.")
        import ctypes
        from ctypes import wintypes

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        advapi.CredReadW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
        advapi.CredReadW.restype = wintypes.BOOL
        advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        advapi.CredWriteW.restype = wintypes.BOOL
        advapi.CredDeleteW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        advapi.CredDeleteW.restype = wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        advapi.CredFree.restype = None
        return ctypes, wintypes, CREDENTIALW, advapi

    def read(self) -> Optional[str]:
        ctypes, _, credential_type, advapi = self._api()
        pointer = ctypes.POINTER(credential_type)()
        if not advapi.CredReadW(self.target, 1, 0, ctypes.byref(pointer)):
            error = ctypes.get_last_error()
            if error == 1168:
                return None
            raise DriveOutputError(f"Windows Credential Manager read failed ({error}).")
        try:
            credential = pointer.contents
            raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            return raw.decode("utf-8")
        finally:
            advapi.CredFree(pointer)

    def write(self, token: str) -> None:
        ctypes, _, credential_type, advapi = self._api()
        encoded = token.encode("utf-8")
        blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
        credential = credential_type(
            Flags=0,
            Type=1,
            TargetName=self.target,
            Comment="Creator Reup Google Drive refresh token",
            CredentialBlobSize=len(encoded),
            CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)),
            Persist=2,
            AttributeCount=0,
            Attributes=None,
            TargetAlias=None,
            UserName="App_Video Creator Reup",
        )
        if not advapi.CredWriteW(ctypes.byref(credential), 0):
            raise DriveOutputError(f"Windows Credential Manager write failed ({ctypes.get_last_error()}).")

    def delete(self) -> None:
        ctypes, _, _, advapi = self._api()
        if not advapi.CredDeleteW(self.target, 1, 0):
            error = ctypes.get_last_error()
            if error != 1168:
                raise DriveOutputError(f"Windows Credential Manager delete failed ({error}).")


class GoogleDriveOAuth:
    def __init__(self, store, *, opener=urllib.request.urlopen, credential_store=None, client_id=None, client_secret=None, scope=GOOGLE_DRIVE_SCOPE):
        self.store = store
        self.opener = opener
        self.credential_store = credential_store or WindowsCredentialStore()
        self.client_id = str(client_id or os.environ.get("GOOGLE_DRIVE_OAUTH_CLIENT_ID") or "").strip()
        self.client_secret = str(client_secret or os.environ.get("GOOGLE_DRIVE_OAUTH_CLIENT_SECRET") or "").strip()
        self.scope = scope
        self._lock = threading.Lock()
        self._access_token = None
        self._access_expiry = 0.0
        self._auth_state = None

    def status(self) -> Dict[str, Any]:
        configured = bool(self.client_id)
        try:
            connected = bool(self.client_id and self.credential_store.read())
        except DriveOutputError:
            connected = False
        return {"configured": configured, "connected": connected, "scope": self.scope}

    def _form_post(self, url: str, fields: Dict[str, str]) -> Dict[str, Any]:
        body = urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(url, body, {"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
        try:
            with self.opener(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise DriveOutputError(f"Google OAuth request failed: {type(exc).__name__}.") from exc
        if not isinstance(result, dict) or result.get("error"):
            raise DriveOutputError(f"Google OAuth request failed: {result.get('error_description') or result.get('error') or 'invalid response'}.")
        return result

    def start_authorization(self) -> Dict[str, str]:
        if not self.client_id:
            raise DriveOutputError("Thiếu GOOGLE_DRIVE_OAUTH_CLIENT_ID cho OAuth Desktop.")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        manager = self

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    if params.get("state", [None])[0] != state:
                        raise DriveOutputError("OAuth state không hợp lệ.")
                    if params.get("error"):
                        raise DriveOutputError("Google từ chối quyền truy cập Drive.")
                    result = manager._form_post(GOOGLE_TOKEN_URL, {
                        "client_id": manager.client_id,
                        "client_secret": manager.client_secret,
                        "code": params.get("code", [""])[0],
                        "code_verifier": verifier,
                        "redirect_uri": redirect_uri,
                        "grant_type": "authorization_code",
                    })
                    if not result.get("refresh_token"):
                        raise DriveOutputError("Google không trả refresh token. Ngắt kết nối, sau đó cấp quyền lại.")
                    manager.credential_store.write(result["refresh_token"])
                    manager._access_token = result.get("access_token")
                    manager._access_expiry = __import__("time").time() + int(result.get("expires_in") or 3600) - 30
                    body = b"Google Drive da ket noi. Ban co the dong trang nay va quay lai App_Video."
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as exc:
                    message = str(exc).replace("\n", " ")[:180]
                    body = f"Khong the ket noi Google Drive: {message}".encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                finally:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()

            def log_message(self, *_args):
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
        redirect_uri = f"http://127.0.0.1:{server.server_port}/oauth2callback"
        query = urllib.parse.urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self.scope,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        url = f"{GOOGLE_AUTH_URL}?{query}"
        self._auth_state = state
        threading.Thread(target=server.serve_forever, name="CreatorDriveOAuthCallback", daemon=True).start()
        webbrowser.open_new_tab(url)
        return {"started": True, "message": "Hoàn tất cấp quyền Google trong cửa sổ trình duyệt vừa mở."}

    def disconnect(self) -> None:
        self.credential_store.delete()
        self._access_token = None
        self._access_expiry = 0.0

    def access_token(self) -> str:
        with self._lock:
            now = __import__("time").time()
            if self._access_token and now < self._access_expiry:
                return self._access_token
            refresh_token = self.credential_store.read()
            if not refresh_token:
                raise DriveOutputError("Chưa kết nối tài khoản Google Drive.")
            result = self._form_post(GOOGLE_TOKEN_URL, {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            })
            self._access_token = str(result.get("access_token") or "")
            self._access_expiry = now + int(result.get("expires_in") or 3600) - 30
            if not self._access_token:
                raise DriveOutputError("Google không trả access token hợp lệ.")
            return self._access_token


class GoogleDriveOutput:
    def __init__(self, store, oauth: GoogleDriveOAuth, *, opener=urllib.request.urlopen, chunk_size: int = 8 * 1024 * 1024):
        self.store = store
        self.oauth = oauth
        self.opener = opener
        self.chunk_size = max(256 * 1024, (int(chunk_size) // (256 * 1024)) * (256 * 1024))
        self._lock = threading.RLock()

    def _request(self, method: str, url: str, *, body: Optional[bytes] = None, headers=None, timeout: int = 60):
        request_headers = {"Authorization": f"Bearer {self.oauth.access_token()}"}
        request_headers.update(headers or {})
        req = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            return self.opener(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 308:
                return exc
            if exc.code == 404:
                return None
            payload = exc.read(800).decode("utf-8", errors="replace")
            raise DriveOutputError(f"Google Drive HTTP {exc.code}: {payload[:300]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise DriveOutputError(f"Google Drive network error: {type(exc).__name__}.") from exc

    def _api_json(self, method: str, path: str, *, payload=None, query=None) -> Optional[Dict[str, Any]]:
        suffix = f"?{urllib.parse.urlencode(query or {})}" if query else ""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if body is not None else {}
        response = self._request(method, f"{GOOGLE_DRIVE_API}{path}{suffix}", body=body, headers=headers)
        if response is None:
            return None
        with response:
            parsed = json.loads(response.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise DriveOutputError("Google Drive returned an invalid resource.")
        return parsed

    def status(self) -> Dict[str, Any]:
        result = self.oauth.status()
        result["folder_name"] = "App_Video_Reup"
        result["scope_folder_id"] = self.store.get_state("drive_reup_root_folder_id")
        return result

    def _generate_file_id(self) -> str:
        result = self._api_json("GET", "/files/generateIds", query={"count": 1, "space": "drive", "type": "files"})
        ids = (result or {}).get("ids") or []
        if not ids:
            raise DriveOutputError("Google Drive không tạo được ID file an toàn để retry.")
        return str(ids[0])

    def _create_metadata_file(self, name: str, mime_type: str, parents, file_id: str) -> Dict[str, Any]:
        result = self._api_json(
            "POST", "/files", payload={"id": file_id, "name": name, "mimeType": mime_type, "parents": list(parents)},
            query={"fields": "id,name,mimeType,parents,size,md5Checksum,webViewLink"},
        )
        if not result or not result.get("id"):
            raise DriveOutputError("Google Drive không xác nhận file vừa tạo.")
        return result

    def _root_folder(self) -> str:
        folder_id = self.store.get_state("drive_reup_root_folder_id")
        if folder_id:
            existing = self._api_json("GET", f"/files/{urllib.parse.quote(folder_id, safe='')}", query={"fields": "id,name,mimeType,parents"})
            if existing and existing.get("name") == "App_Video_Reup" and existing.get("mimeType") == "application/vnd.google-apps.folder":
                return folder_id
            if existing:
                raise DriveOutputError("Drive output folder ID không còn trỏ tới thư mục Reup do ứng dụng quản lý.")
        folder_id = self._generate_file_id()
        self.store.set_state("drive_reup_root_folder_id", folder_id)
        created = self._create_metadata_file("App_Video_Reup", "application/vnd.google-apps.folder", [], folder_id)
        return created["id"]

    def _job_folder(self, job: Dict[str, Any]) -> str:
        state_key = f"drive_reup_job_folder:{job['job_id']}"
        folder_id = self.store.get_state(state_key)
        root_id = self._root_folder()
        if folder_id:
            existing = self._api_json("GET", f"/files/{urllib.parse.quote(folder_id, safe='')}", query={"fields": "id,name,mimeType,parents"})
            if existing and existing.get("parents") and root_id in existing["parents"] and existing.get("mimeType") == "application/vnd.google-apps.folder":
                return folder_id
            if existing:
                raise DriveOutputError("Drive job folder nằm ngoài thư mục Reup đã cấu hình.")
        folder_id = self._generate_file_id()
        self.store.set_state(state_key, folder_id)
        name = f"{job['source_platform']}_{job['source_video_id']}_{job['job_id']}"
        return self._create_metadata_file(name, "application/vnd.google-apps.folder", [root_id], folder_id)["id"]

    def _hash_file(self, path: str):
        sha = hashlib.sha256()
        md5 = hashlib.md5()
        size = 0
        with open(path, "rb") as stream:
            while True:
                block = stream.read(1024 * 1024)
                if not block:
                    break
                sha.update(block)
                md5.update(block)
                size += len(block)
        return size, sha.hexdigest(), md5.hexdigest()

    def _existing_verified_file(self, artifact: Dict[str, Any], parent_id: str) -> bool:
        metadata = self._api_json(
            "GET", f"/files/{urllib.parse.quote(artifact['file_id'], safe='')}",
            query={"fields": "id,name,mimeType,parents,size,md5Checksum"},
        )
        if not metadata:
            return False
        if (
            metadata.get("name") != artifact["file_name"]
            or metadata.get("mimeType") != artifact["mime_type"]
            or parent_id not in (metadata.get("parents") or [])
            or int(metadata.get("size") or -1) != int(artifact["size_bytes"])
            or str(metadata.get("md5Checksum") or "").lower() != str(artifact.get("md5_checksum") or "").lower()
        ):
            raise DriveOutputError("Drive file ID đã tồn tại nhưng không khớp thư mục, kích thước hoặc checksum mong đợi.")
        return True

    def _upload_file(self, artifact: Dict[str, Any], parent_id: str) -> None:
        if self._existing_verified_file(artifact, parent_id):
            self.store.set_job_artifact_upload_session(artifact["job_id"], artifact["artifact_type"], None)
            return
        session_url = artifact.get("upload_session_url")
        if session_url and not str(session_url).startswith("https://www.googleapis.com/upload/drive/v3/"):
            raise DriveOutputError("Drive upload session URL không hợp lệ trong registry.")
        start = 0
        if session_url:
            probe = self._request(
                "PUT", session_url, body=b"",
                headers={"Content-Length": "0", "Content-Range": f"bytes */{artifact['size_bytes']}"},
            )
            if probe is None:
                self.store.set_job_artifact_upload_session(artifact["job_id"], artifact["artifact_type"], None)
                session_url = None
            else:
                status_code = getattr(probe, "status", 200)
                range_header = probe.headers.get("Range", "")
                with probe:
                    probe.read()
                if status_code in (200, 201):
                    if not self._existing_verified_file(artifact, parent_id):
                        raise DriveOutputError("Google Drive kết thúc phiên upload nhưng file chưa thể xác minh.")
                    self.store.set_job_artifact_upload_session(artifact["job_id"], artifact["artifact_type"], None)
                    return
                if status_code != 308:
                    raise DriveOutputError(f"Google Drive resumable status probe trả HTTP {status_code}.")
                if range_header:
                    try:
                        start = int(range_header.rsplit("-", 1)[1]) + 1
                    except (IndexError, ValueError) as exc:
                        raise DriveOutputError("Drive resumable upload trả Range không hợp lệ.") from exc

        if not session_url:
            url = f"{GOOGLE_DRIVE_UPLOAD}/files?uploadType=resumable&fields=id,name,mimeType,parents,size,md5Checksum"
            payload = {
                "id": artifact["file_id"], "name": artifact["file_name"],
                "mimeType": artifact["mime_type"], "parents": [parent_id],
            }
            try:
                response = self._request(
                    "POST", url, body=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "X-Upload-Content-Type": artifact["mime_type"],
                        "X-Upload-Content-Length": str(artifact["size_bytes"]),
                    },
                )
            except DriveOutputError:
                if self._existing_verified_file(artifact, parent_id):
                    return
                raise
            if response is None:
                raise DriveOutputError("Google Drive không tạo phiên upload resumable.")
            with response:
                session_url = response.headers.get("Location")
            if not session_url or not session_url.startswith("https://www.googleapis.com/upload/drive/v3/"):
                raise DriveOutputError("Google Drive trả phiên upload không hợp lệ.")
            self.store.set_job_artifact_upload_session(artifact["job_id"], artifact["artifact_type"], session_url)

        size = int(artifact["size_bytes"])
        with open(artifact["local_path"], "rb") as stream:
            start = min(start, size)
            stream.seek(start)
            while start < size:
                chunk = stream.read(self.chunk_size)
                if not chunk:
                    raise DriveOutputError("File local kết thúc sớm khi upload Drive.")
                end = start + len(chunk) - 1
                response = self._request(
                    "PUT", session_url, body=chunk,
                    headers={
                        "Content-Type": artifact["mime_type"],
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                )
                if response is None:
                    raise DriveOutputError("Google Drive không xác nhận một đoạn resumable upload.")
                status_code = getattr(response, "status", 200)
                if status_code == 308:
                    range_header = response.headers.get("Range", "")
                    with response:
                        response.read()
                    try:
                        confirmed_end = int(range_header.rsplit("-", 1)[1]) if range_header else -1
                    except (IndexError, ValueError) as exc:
                        raise DriveOutputError("Drive resumable upload trả Range không hợp lệ.") from exc
                    start = confirmed_end + 1
                    stream.seek(start)
                    continue
                with response:
                    response.read()
                start = end + 1
        if not self._existing_verified_file(artifact, parent_id):
            raise DriveOutputError("File upload chưa được Drive xác nhận khi đọc lại metadata.")
        self.store.set_job_artifact_upload_session(artifact["job_id"], artifact["artifact_type"], None)

    def upload_artifact(self, job: Dict[str, Any], artifact_type: str, path: str, *, file_name: str, mime_type: str) -> Dict[str, Any]:
        size, sha256, md5 = self._hash_file(path)
        existing = {artifact["artifact_type"]: artifact for artifact in self.store.get_job_artifacts(job["job_id"])}.get(artifact_type)
        if existing and existing["sha256_checksum"] != sha256:
            raise DriveOutputError(f"Artifact {artifact_type} đổi checksum sau khi đã cấp Drive file ID.")
        artifact = existing or {
            "job_id": job["job_id"], "artifact_type": artifact_type, "file_id": self._generate_file_id(),
            "file_name": file_name, "mime_type": mime_type, "local_path": os.path.abspath(path),
            "size_bytes": size, "sha256_checksum": sha256, "md5_checksum": md5, "status": "pending",
        }
        artifact.update({
            "file_name": file_name, "mime_type": mime_type, "local_path": os.path.abspath(path),
            "size_bytes": size, "sha256_checksum": sha256, "md5_checksum": md5,
        })
        self.store.save_job_artifact(artifact)
        parent_id = self._job_folder(job)
        self._upload_file(artifact, parent_id)
        self.store.set_job_artifact_status(job["job_id"], artifact_type, "verified")
        return {**artifact, "status": "verified"}

    def upload_product(self, job: Dict[str, Any], cover_path: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self.upload_artifact(job, "final_mp4", job["output_path"], file_name="final.mp4", mime_type="video/mp4")
            self.upload_artifact(job, "cover", cover_path, file_name="cover.jpg", mime_type="image/jpeg")
            metadata_path = Path(self.store.data_dir) / "work" / job["job_id"] / "metadata.json"
            metadata_path.parent.mkdir(parents=True, exist_ok=True)
            existing_metadata = next((item for item in self.store.get_job_artifacts(job["job_id"]) if item["artifact_type"] == "metadata"), None)
            if not existing_metadata or not Path(existing_metadata["local_path"]).is_file():
                metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                metadata_path = Path(existing_metadata["local_path"])
            self.upload_artifact(job, "metadata", str(metadata_path), file_name="metadata.json", mime_type="application/json")
            self.store.mark_video_product_ready(job["job_id"], metadata)
            return self.status()

    def upload_known_video_registry(self, platform: str, creator_id: str, request_id: str, video_ids) -> str:
        """Upload one immutable JSON snapshot for an incremental Muse request."""
        with self._lock:
            parent = self._root_folder()
            payload = {
                "schema_version": "1.0", "kind": "creator_known_video_ids",
                "platform": platform, "creator_id": creator_id, "request_id": request_id,
                "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                "known_video_ids": sorted(set(str(value) for value in video_ids)),
            }
            body_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            name = f"known_video_ids_{platform}_{creator_id}_{request_id}.json"
            boundary = secrets.token_hex(16)
            metadata = {"name": name, "mimeType": "application/json", "parents": [parent]}
            body = (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
                + json.dumps(metadata).encode() + b"\r\n"
                + f"--{boundary}\r\nContent-Type: application/json\r\n\r\n".encode()
                + body_json + b"\r\n"
                + f"--{boundary}--\r\n".encode()
            )
            url = f"{GOOGLE_DRIVE_UPLOAD}/files?uploadType=multipart&fields=id,name,mimeType,parents,size,md5Checksum"
            response = self._request("POST", url, body=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
            if response is None:
                raise DriveOutputError("Drive không xác nhận registry JSON.")
            with response:
                result = json.loads(response.read().decode("utf-8"))
            file_id = str(result.get("id") or "")
            if not file_id:
                raise DriveOutputError("Drive không trả registry file ID.")
            verified = self._api_json("GET", f"/files/{urllib.parse.quote(file_id, safe='')}", query={"fields": "id,name,mimeType,parents,size,md5Checksum"})
            if not verified or verified.get("name") != name or parent not in (verified.get("parents") or []) or str(verified.get("md5Checksum") or "").lower() != hashlib.md5(body_json).hexdigest():
                raise DriveOutputError("Registry JSON chưa xác minh được checksum và thư mục.")
            return file_id
