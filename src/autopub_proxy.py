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
