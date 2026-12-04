"""Flask Blueprint proxying AutoPub NestJS API, uploads, studio outputs, and OAuth callbacks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict

import requests
from flask import Blueprint, Response, current_app, jsonify, redirect, request, send_from_directory

autopub_bp = Blueprint("autopub_proxy", __name__)

DEFAULT_USER_ID = "demo-user-id-00000000-0000-0000"
_BASE_DIR = Path(__file__).resolve().parents[1]


def _read_env_var(env_path: Path, key: str) -> str:
    if not env_path.exists():
        return ""
    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def autopub_api_base() -> str:
    val = os.environ.get("AUTOPUB_API_URL", "").strip()
    if not val:
        val = _read_env_var(_BASE_DIR / ".env", "AUTOPUB_API_URL")
    return (val or "http://127.0.0.1:3000/api").rstrip("/")


def autopub_origin() -> str:
    base = autopub_api_base()
    if base.endswith("/api"):
        return base[:-4]
    return base


def _forward_headers(include_content_type: bool = False) -> Dict[str, str]:
    headers: Dict[str, str] = {
        "x-user-id": (request.headers.get("x-user-id") or DEFAULT_USER_ID).strip(),
    }
    auth = request.headers.get("Authorization")
    if auth:
        headers["Authorization"] = auth
    if include_content_type and request.content_type:
        headers["Content-Type"] = request.content_type
    return headers


@autopub_bp.route("/api/autopub/health", methods=["GET"])
def api_autopub_health():
    api_url = autopub_api_base()
    try:
        r = requests.get(f"{api_url}/health", timeout=3.0)
        if r.status_code == 200:
            payload = r.json() if r.headers.get("Content-Type", "").startswith("application/json") else {}
            return jsonify({
                "success": True,
                "online": True,
                "db_ready": bool(payload.get("db_ready", True)),
                "api_url": api_url,
                **({"error": payload["db_error"]} if payload.get("db_error") else {}),
            })
        if r.status_code != 404:
            return jsonify({
                "success": True,
                "online": True,
                "db_ready": False,
                "api_url": api_url,
                "status_code": r.status_code,
                "error": r.text[:240],
            })

        # Fallback for older AutoPub server builds without /api/health
        r = requests.get(
            f"{api_url}/dashboard/overview",
            headers=_forward_headers(),
            timeout=2.5,
        )
        if r.status_code < 400:
            return jsonify({"success": True, "online": True, "db_ready": True, "api_url": api_url})
        err_msg = ""
        try:
            err_msg = r.json().get("message", "")
        except Exception:
            err_msg = r.text[:240]
        return jsonify({
            "success": True,
            "online": True,
            "db_ready": False,
            "api_url": api_url,
            "status_code": r.status_code,
            "error": err_msg,
        })
    except Exception as exc:
        return jsonify({
            "success": True,
            "online": False,
            "db_ready": False,
            "api_url": api_url,
            "error": str(exc),
        })


@autopub_bp.route("/api/autopub/proxy/<path:subpath>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def api_autopub_proxy(subpath: str):
    api_url = autopub_api_base()
    target_url = f"{api_url}/{subpath.lstrip('/')}"
    qs = request.query_string.decode("utf-8", errors="ignore")
    if qs:
        target_url = f"{target_url}?{qs}"

    try:
        if request.mimetype == "multipart/form-data":
            files = []
            for key, file_storage in request.files.items(multi=True):
                files.append((
                    key,
                    (file_storage.filename, file_storage.stream, file_storage.mimetype or "application/octet-stream"),
                ))
            form_data = request.form.to_dict(flat=False)
            resp = requests.request(
                method=request.method,
                url=target_url,
                headers=_forward_headers(include_content_type=False),
                data=form_data,
                files=files,
                timeout=120.0,
            )
        else:
            raw_body = request.get_data()
            headers = _forward_headers(include_content_type=bool(raw_body))
            if raw_body and "Content-Type" not in headers:
                headers["Content-Type"] = "application/json"
            resp = requests.request(
                method=request.method,
                url=target_url,
                headers=headers,
                data=raw_body if raw_body else None,
                timeout=30.0,
            )

        ct = resp.headers.get("Content-Type", "application/json; charset=utf-8")
        return Response(resp.content, status=resp.status_code, content_type=ct)
    except requests.exceptions.RequestException as exc:
        return jsonify({
            "statusCode": 503,
            "message": f"AutoPub Server (cổng 3000) chưa phản hồi: {exc}",
        }), 503


@autopub_bp.route("/api/autopub/local-studio-videos", methods=["GET"])
def api_autopub_local_studio_videos():
    from gdrive_uploader import load_published_registry

    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    registry_path = final_dir.parent / "published_registry.json"
    local_registry = load_published_registry(registry_path)

    if not final_dir.exists():
        return jsonify([])

    discovered = []
    for entry in final_dir.iterdir():
        if entry.is_file() and entry.name.lower().endswith(".mp4") and not entry.name.startswith("_"):
            base = entry.name[:-4]
            discovered.append({
                "fileName": entry.name,
                "fullPath": entry,
                "captionFile": final_dir / f"{base}_caption.txt",
                "thumbFile": final_dir / f"{base}_thumbnail.jpg",
                "relThumb": f"{base}_thumbnail.jpg",
            })
        elif entry.is_dir():
            sub_vid = entry / "video.mp4"
            if sub_vid.is_file():
                discovered.append({
                    "fileName": f"{entry.name}/video.mp4",
                    "fullPath": sub_vid,
                    "captionFile": entry / "caption.txt",
                    "thumbFile": entry / "thumbnail.jpg",
                    "relThumb": f"{entry.name}/thumbnail.jpg",
                })

    # Optional cross-reference with Railway media library
    remote_by_name: Dict[str, dict] = {}
    try:
        r = requests.get(
            f"{autopub_api_base()}/media?limit=100",
            headers=_forward_headers(),
            timeout=3.0,
        )
        if r.status_code == 200:
            items = (r.json() or {}).get("data") or []
            for m in items:
                oname = m.get("originalName")
                if oname and oname not in remote_by_name:
                    remote_by_name[oname] = m
    except Exception:
        pass

    result = []
    for item in discovered:
        fname = item["fileName"]
        stat = item["fullPath"].stat()
        caption = ""
        if item["captionFile"].is_file():
            try:
                caption = item["captionFile"].read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                pass
        reg = local_registry.get(fname) if isinstance(local_registry.get(fname), dict) else {}
        remote_m = remote_by_name.get(fname) or {}
        gdrive_file_id = reg.get("gdriveFileId") or (
            remote_m.get("storageKey", "").split(":")[-1]
            if str(remote_m.get("storageKey", "")).startswith("gdrive:")
            else None
        )
        result.append({
            "fileName": fname,
            "fileSize": stat.st_size,
            "createdAt": stat.st_mtime,
            "videoUrl": f"/output-final/{fname}",
            "thumbnailUrl": f"/output-final/{item['relThumb']}" if item["thumbFile"].is_file() else None,
            "caption": caption,
            "isPublished": bool(reg.get("isPublished")),
            "isScheduled": False,
            "publishedAt": reg.get("publishedAt"),
            "publishedPlatforms": reg.get("platforms") or [],
            "publishedAccounts": [],
            "postUrls": [],
            "gdriveFileId": gdrive_file_id,
            "driveUploaded": bool(gdrive_file_id),
            "mediaId": reg.get("mediaId") or remote_m.get("id"),
        })

    result.sort(key=lambda x: x["createdAt"], reverse=True)
    return jsonify(result)


@autopub_bp.route("/api/autopub/studio-videos/upload-drive", methods=["POST"])
def api_autopub_upload_studio_video_drive():
    from gdrive_uploader import upload_studio_video_to_drive

    body = request.get_json(silent=True) or {}
    file_name = body.get("fileName") or ""
    delete_local = bool(body.get("deleteLocal", False))
    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    registry_path = final_dir.parent / "published_registry.json"

    try:
        res = upload_studio_video_to_drive(
            file_name=file_name,
            final_dir=final_dir,
            registry_path=registry_path,
            api_base=autopub_api_base(),
            auth_headers=_forward_headers(),
            delete_local=delete_local,
        )
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400
    except FileNotFoundError as exc:
        return jsonify({"message": str(exc)}), 404
    except Exception as exc:
        return jsonify({"message": str(exc)}), 502


@autopub_bp.route("/api/autopub/studio-videos/upload-direct", methods=["POST"])
def api_autopub_upload_studio_video_direct():
    from gdrive_uploader import resolve_safe_studio_mp4

    body = request.get_json(silent=True) or {}
    file_name = body.get("fileName") or ""
    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    try:
        safe_name, file_path = resolve_safe_studio_mp4(final_dir, file_name)
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400
    except FileNotFoundError as exc:
        return jsonify({"message": str(exc)}), 404

    try:
        with file_path.open("rb") as f:
            resp = requests.post(
                f"{autopub_api_base()}/media/upload",
                headers=_forward_headers(include_content_type=False),
                files={"file": (safe_name.replace("/", "_"), f, "video/mp4")},
                timeout=180.0,
            )
        ct = resp.headers.get("Content-Type", "application/json; charset=utf-8")
        return Response(resp.content, status=resp.status_code, content_type=ct)
    except requests.RequestException as exc:
        return jsonify({"message": f"Không upload được lên AutoPub server: {exc}"}), 502


@autopub_bp.route("/api/autopub/studio-videos/toggle-published", methods=["POST"])
def api_autopub_toggle_studio_published():
    from gdrive_uploader import load_published_registry, resolve_safe_studio_mp4, save_published_registry

    body = request.get_json(silent=True) or {}
    file_name = body.get("fileName") or ""
    is_published = bool(body.get("isPublished"))
    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    registry_path = final_dir.parent / "published_registry.json"
    try:
        safe_name, _ = resolve_safe_studio_mp4(final_dir, file_name)
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400
    except FileNotFoundError as exc:
        return jsonify({"message": str(exc)}), 404

    reg = load_published_registry(registry_path)
    prev = reg.get(safe_name) if isinstance(reg.get(safe_name), dict) else {}
    reg[safe_name] = {
        **prev,
        "isPublished": is_published,
        "publishedAt": prev.get("publishedAt") if is_published else None,
    }
    save_published_registry(registry_path, reg)
    return jsonify({"success": True, "fileName": safe_name, "isPublished": is_published})


@autopub_bp.route("/api/autopub/local-drive-prefs", methods=["GET", "POST"])
def api_autopub_local_drive_prefs():
    from gdrive_uploader import load_drive_prefs, save_drive_prefs

    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    if request.method == "GET":
        p = load_drive_prefs(final_dir)
        return jsonify({
            "auto_upload": p["auto_upload"],
            "delete_local": p["delete_local"],
            "has_token": bool(p["token"]),
        })
    body = request.get_json(silent=True) or {}
    saved = save_drive_prefs(final_dir, body)
    return jsonify({"success": True, **saved})


_EXCEL_WATCHER = None


def _excel_watcher_headers() -> Dict[str, str]:
    from gdrive_uploader import load_drive_prefs

    final_dir = _BASE_DIR / "output" / "final"
    prefs = load_drive_prefs(final_dir)
    headers: Dict[str, str] = {"x-user-id": DEFAULT_USER_ID}
    if prefs.get("token"):
        headers["Authorization"] = f"Bearer {prefs['token']}"
    return headers


def get_excel_watcher():
    global _EXCEL_WATCHER
    if _EXCEL_WATCHER is None:
        from excel_config_sync import ExcelConfigWatcher

        _EXCEL_WATCHER = ExcelConfigWatcher(
            base_dir=_BASE_DIR,
            api_base_fn=autopub_api_base,
            headers_fn=_excel_watcher_headers,
        )
    return _EXCEL_WATCHER


@autopub_bp.route("/api/autopub/excel-config/status", methods=["GET"])
def api_autopub_excel_status():
    from excel_config_sync import load_excel_prefs, load_excel_state, resolve_excel_path
    from gdrive_uploader import load_drive_prefs

    final_dir = Path(current_app.config.get("FINAL_DIR") or (_BASE_DIR / "output" / "final"))
    prefs = load_excel_prefs(_BASE_DIR)
    xlsx_path = resolve_excel_path(_BASE_DIR, prefs.get("excel_path"))
    state = load_excel_state(_BASE_DIR)
    drive_prefs = load_drive_prefs(final_dir)
    return jsonify({
        "excel_path": prefs["excel_path"],
        "resolved_path": str(xlsx_path),
        "excel_exists": xlsx_path.is_file(),
        "watch_enabled": bool(prefs["watch_enabled"]),
        "has_token": bool(drive_prefs.get("token") or request.headers.get("Authorization")),
        "last_sync": state.get("last_sync"),
    })


@autopub_bp.route("/api/autopub/excel-config/prefs", methods=["POST"])
def api_autopub_excel_prefs():
    from excel_config_sync import load_excel_state, resolve_excel_path, save_excel_prefs

    body = request.get_json(silent=True) or {}
    saved = save_excel_prefs(_BASE_DIR, body)
    xlsx_path = resolve_excel_path(_BASE_DIR, saved["excel_path"])
    state = load_excel_state(_BASE_DIR)
    return jsonify({
        "success": True,
        **saved,
        "resolved_path": str(xlsx_path),
        "excel_exists": xlsx_path.is_file(),
        "last_sync": state.get("last_sync"),
    })


@autopub_bp.route("/api/autopub/excel-config/export", methods=["POST"])
def api_autopub_excel_export():
    from excel_config_sync import (
        export_excel_template,
        load_excel_prefs,
        load_excel_state,
        resolve_excel_path,
        save_excel_state,
    )

    body = request.get_json(silent=True) or {}
    prefs = load_excel_prefs(_BASE_DIR)
    xlsx_path = resolve_excel_path(_BASE_DIR, body.get("excel_path") or prefs.get("excel_path"))
    res = export_excel_template(
        xlsx_path=xlsx_path,
        api_base=autopub_api_base(),
        auth_headers=_forward_headers(),
    )
    prev_state = load_excel_state(_BASE_DIR)
    save_excel_state(_BASE_DIR, {"last_hash": res["hash"], "last_sync": prev_state.get("last_sync")})
    return jsonify({"success": True, **res})


@autopub_bp.route("/api/autopub/excel-config/sync", methods=["POST"])
def api_autopub_excel_sync():
    from excel_config_sync import load_excel_prefs, resolve_excel_path, sync_excel_to_server

    body = request.get_json(silent=True) or {}
    prefs = load_excel_prefs(_BASE_DIR)
    xlsx_path = resolve_excel_path(_BASE_DIR, body.get("excel_path") or prefs.get("excel_path"))
    try:
        summary = sync_excel_to_server(
            base_dir=_BASE_DIR,
            xlsx_path=xlsx_path,
            api_base=autopub_api_base(),
            auth_headers=_forward_headers(),
            trigger="manual",
        )
        return jsonify(summary), (200 if summary.get("ok") else 400)
    except FileNotFoundError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 404
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@autopub_bp.route("/api/autopub/excel-config/open-folder", methods=["POST"])
def api_autopub_excel_open_folder():
    import subprocess
    from excel_config_sync import load_excel_prefs, resolve_excel_path

    prefs = load_excel_prefs(_BASE_DIR)
    xlsx_path = resolve_excel_path(_BASE_DIR, prefs.get("excel_path"))
    target_dir = xlsx_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        if xlsx_path.is_file():
            subprocess.Popen(["explorer", "/select,", str(xlsx_path)])
        else:
            subprocess.Popen(["explorer", str(target_dir)])
    return jsonify({"success": True, "path": str(xlsx_path)})


@autopub_bp.route("/uploads/<path:subpath>", methods=["GET"])
def proxy_autopub_uploads(subpath: str):
    origin = autopub_origin()
    target_url = f"{origin}/uploads/{subpath.lstrip('/')}"
    fwd_headers: Dict[str, str] = {}
    if request.headers.get("Range"):
        fwd_headers["Range"] = request.headers["Range"]
    try:
        upstream = requests.get(target_url, headers=fwd_headers, stream=True, timeout=30.0)
        resp_headers = {}
        for h in ("Content-Length", "Content-Range", "Accept-Ranges", "Cache-Control"):
            if h in upstream.headers:
                resp_headers[h] = upstream.headers[h]
        return Response(
            upstream.iter_content(chunk_size=65536),
            status=upstream.status_code,
            content_type=upstream.headers.get("Content-Type", "application/octet-stream"),
            headers=resp_headers,
        )
    except requests.exceptions.RequestException as exc:
        return jsonify({"error": f"Không tải được media từ AutoPub: {exc}"}), 502


@autopub_bp.route("/output-final/<path:subpath>", methods=["GET"])
def serve_output_final(subpath: str):
    final_dir = current_app.config.get("FINAL_DIR") or str(_BASE_DIR / "output" / "final")
    return send_from_directory(final_dir, subpath, conditional=True)


@autopub_bp.route("/accounts", methods=["GET"])
def autopub_oauth_callback_landing():
    qs = request.query_string.decode("utf-8", errors="ignore")
    dest = "/?tab=autopub&subtab=accounts"
    if qs:
        dest = f"{dest}&{qs}"
    return redirect(dest, code=302)
