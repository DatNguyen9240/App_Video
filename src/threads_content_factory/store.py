from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = ROOT_DIR / "data" / "threads_content_factory.db"

VALID_DRAFT_STATUSES = ("draft", "approved", "rejected", "publishing", "scheduled", "published", "failed")
VALID_FORMATS = ("confession", "hot_take", "tip_list", "story", "question", "observation")

DEFAULT_PERSONAS: List[Dict[str, Any]] = [
    {
        "id": "genz_relatable",
        "name": "Gen Z Đời Thường / Tâm Sự",
        "niche": "đời sống, công sở, deadline, tài chính cá nhân",
        "tone_desc": "Tự nhiên như nhắn tin cho bạn thân, có chút tự trào nhẹ, không lên lớp đạo lý.",
        "style_rules": (
            "Dùng ngôi 'tôi' hoặc 'mình' hoặc bỏ chủ ngữ; câu ngắn-dài đan xen; "
            "mở đầu bằng một tình huống thật hoặc suy nghĩ lửng; kết mở cho người đọc dễ cmt."
        ),
        "default_format": "confession",
        "target_audience": "Gen Z & Millennials đi học, đi làm văn phòng, freelancer Việt Nam",
    },
    {
        "id": "genz_tech_ai",
        "name": "Tech / AI Thực Chiến",
        "niche": "AI, công nghệ, năng suất, automation, app hay",
        "tone_desc": "Thực tế, chia sẻ trải nghiệm dùng thật, không nổ, không dùng buzzword sáo rỗng.",
        "style_rules": (
            "Đi thẳng vào vấn đề đang tốn thời gian rồi kể cách xử lý gọn; "
            "chỉ giữ 1-2 ý đắt giá nhất thay vì liệt kê dài dòng."
        ),
        "default_format": "tip_list",
        "target_audience": "Người làm content, dev, MMO, dân văn phòng thích tối ưu công việc",
    },
    {
        "id": "genz_review_unbox",
        "name": "Review Thật / Mẹo Đời Sống",
        "niche": "mua sắm thông minh, góc làm việc, thói quen, đồ đáng tiền",
        "tone_desc": "Thật thà kiểu 'ai hỏi thì mới kể', có khen có chê rõ ràng, không sặc mùi seeding.",
        "style_rules": (
            "Kể trải nghiệm dùng sau vài tuần/vài ngày hoặc 1 lỗi nhỏ khiến mình bất ngờ; "
            "tránh CTA bán hàng thô hay hashtag dày đặc."
        ),
        "default_format": "observation",
        "target_audience": "Người hay lướt Threads tìm review thật trước khi mua hoặc đổi thói quen",
    },
    {
        "id": "genz_hot_take",
        "name": "Góc Nhìn / Bàn Luận Nhẹ",
        "niche": "xu hướng mạng xã hội, văn hóa làm việc, quan điểm sống",
        "tone_desc": "Sắc bén vừa đủ, hơi ngược số đông một chút để kích thích comment tranh luận văn minh.",
        "style_rules": (
            "Mở đầu bằng nhận định gọn 1-2 dòng, giải thích nhanh 1 góc nhìn ít người để ý, "
            "kết bằng câu hỏi ngắn tự nhiên."
        ),
        "default_format": "hot_take",
        "target_audience": "Cộng đồng Threads thích bàn luận góc nhìn mới, tâm lý xã hội",
    },
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:12]
    return f"{prefix}_{token}" if prefix else token


class ThreadsContentStore:
    """SQLite persistence for crawled Threads trend analyses, generated drafts, and approved style examples."""

    def __init__(self, db_path: Optional[str | Path] = None):
        resolved = db_path or os.environ.get("THREADS_CONTENT_DB_PATH") or DEFAULT_DB_PATH
        self.db_path = Path(resolved)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._init_schema()
            self._seed_default_personas()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS threads_personas (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                niche TEXT NOT NULL DEFAULT '',
                tone_desc TEXT NOT NULL DEFAULT '',
                style_rules TEXT NOT NULL DEFAULT '',
                default_format TEXT NOT NULL DEFAULT 'confession',
                target_audience TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trend_analyses (
                id TEXT PRIMARY KEY,
                source_item_ids_json TEXT NOT NULL DEFAULT '[]',
                source_snapshot_json TEXT NOT NULL DEFAULT '[]',
                topic TEXT NOT NULL DEFAULT '',
                hot_signal TEXT NOT NULL DEFAULT '',
                why_viral TEXT NOT NULL DEFAULT '',
                content_angle TEXT NOT NULL DEFAULT '',
                suggested_formats_json TEXT NOT NULL DEFAULT '[]',
                audience_hook TEXT NOT NULL DEFAULT '',
                keywords_json TEXT NOT NULL DEFAULT '[]',
                niche TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_trend_analyses_created
                ON trend_analyses(created_at DESC);

            CREATE TABLE IF NOT EXISTS threads_drafts (
                id TEXT PRIMARY KEY,
                trend_id TEXT,
                source_item_ids_json TEXT NOT NULL DEFAULT '[]',
                persona_id TEXT NOT NULL DEFAULT 'genz_relatable',
                content_format TEXT NOT NULL DEFAULT 'confession',
                topic TEXT NOT NULL DEFAULT '',
                angle TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                hashtags_json TEXT NOT NULL DEFAULT '[]',
                media_url TEXT NOT NULL DEFAULT '',
                media_local_path TEXT NOT NULL DEFAULT '',
                char_count INTEGER NOT NULL DEFAULT 0,
                uniqueness_score REAL NOT NULL DEFAULT 0.0,
                ai_notes TEXT NOT NULL DEFAULT '',
                ai_cliche_flags_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'draft',
                use_as_style_example INTEGER NOT NULL DEFAULT 0,
                human_feedback TEXT NOT NULL DEFAULT '',
                target_account_ids_json TEXT NOT NULL DEFAULT '[]',
                scheduled_at TEXT NOT NULL DEFAULT '',
                publish_mode TEXT NOT NULL DEFAULT 'now',
                autopub_content_id TEXT NOT NULL DEFAULT '',
                published_url TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_threads_drafts_status_updated
                ON threads_drafts(status, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_threads_drafts_style
                ON threads_drafts(use_as_style_example, updated_at DESC);
            """
        )
        self._conn.commit()

    def _seed_default_personas(self) -> None:
        now = _utc_now_iso()
        cur = self._conn.execute("SELECT COUNT(*) FROM threads_personas")
        count = int(cur.fetchone()[0] or 0)
        if count > 0:
            return
        for p in DEFAULT_PERSONAS:
            self._conn.execute(
                """
                INSERT INTO threads_personas (
                    id, name, niche, tone_desc, style_rules,
                    default_format, target_audience, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    p["id"],
                    p["name"],
                    p["niche"],
                    p["tone_desc"],
                    p["style_rules"],
                    p["default_format"],
                    p["target_audience"],
                    now,
                    now,
                ),
            )
        self._conn.commit()

    def _row_to_persona(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["is_active"] = bool(d.get("is_active", 1))
        return d

    def _row_to_trend(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["source_item_ids"] = _safe_json_loads(d.pop("source_item_ids_json", "[]"), [])
        d["source_snapshot"] = _safe_json_loads(d.pop("source_snapshot_json", "[]"), [])
        d["suggested_formats"] = _safe_json_loads(d.pop("suggested_formats_json", "[]"), [])
        d["keywords"] = _safe_json_loads(d.pop("keywords_json", "[]"), [])
        return d

    def _row_to_draft(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["source_item_ids"] = _safe_json_loads(d.pop("source_item_ids_json", "[]"), [])
        d["hashtags"] = _safe_json_loads(d.pop("hashtags_json", "[]"), [])
        d["ai_cliche_flags"] = _safe_json_loads(d.pop("ai_cliche_flags_json", "[]"), [])
        d["target_account_ids"] = _safe_json_loads(d.pop("target_account_ids_json", "[]"), [])
        d["use_as_style_example"] = bool(d.get("use_as_style_example", 0))
        return d

    def list_personas(self, active_only: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM threads_personas"
            if active_only:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY created_at ASC, id ASC"
            rows = self._conn.execute(sql).fetchall()
            return [self._row_to_persona(r) for r in rows]

    def get_persona(self, persona_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM threads_personas WHERE id = ?",
                (str(persona_id or "").strip(),),
            ).fetchone()
            return self._row_to_persona(row) if row else None

    def upsert_persona(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        pid = str(payload.get("id") or "").strip() or _new_id("persona")
        now = _utc_now_iso()
        with self._lock:
            existing = self.get_persona(pid)
            name = str(payload.get("name") or (existing or {}).get("name") or pid).strip()
            niche = str(payload.get("niche") if "niche" in payload else (existing or {}).get("niche", "")).strip()
            tone_desc = str(
                payload.get("tone_desc") if "tone_desc" in payload else (existing or {}).get("tone_desc", "")
            ).strip()
            style_rules = str(
                payload.get("style_rules") if "style_rules" in payload else (existing or {}).get("style_rules", "")
            ).strip()
            default_format = str(
                payload.get("default_format")
                if "default_format" in payload
                else (existing or {}).get("default_format", "confession")
            ).strip() or "confession"
            target_audience = str(
                payload.get("target_audience")
                if "target_audience" in payload
                else (existing or {}).get("target_audience", "")
            ).strip()
            is_active = 1 if payload.get("is_active", True) else 0
            if existing:
                self._conn.execute(
                    """
                    UPDATE threads_personas
                    SET name = ?, niche = ?, tone_desc = ?, style_rules = ?,
                        default_format = ?, target_audience = ?, is_active = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (name, niche, tone_desc, style_rules, default_format, target_audience, is_active, now, pid),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO threads_personas (
                        id, name, niche, tone_desc, style_rules,
                        default_format, target_audience, is_active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, name, niche, tone_desc, style_rules, default_format, target_audience, is_active, now, now),
                )
            self._conn.commit()
            return self.get_persona(pid)  # type: ignore[return-value]

    def save_trend_analyses(self, analyses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        now = _utc_now_iso()
        saved: List[Dict[str, Any]] = []
        with self._lock:
            for item in analyses:
                tid = str(item.get("id") or "").strip() or _new_id("trend")
                source_ids = [str(x) for x in (item.get("source_item_ids") or []) if str(x).strip()]
                source_snap = item.get("source_snapshot") or []
                suggested_formats = [str(x) for x in (item.get("suggested_formats") or []) if str(x).strip()]
                keywords = [str(x) for x in (item.get("keywords") or []) if str(x).strip()]
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO trend_analyses (
                        id, source_item_ids_json, source_snapshot_json, topic,
                        hot_signal, why_viral, content_angle, suggested_formats_json,
                        audience_hook, keywords_json, niche, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        json.dumps(source_ids, ensure_ascii=False),
                        json.dumps(source_snap, ensure_ascii=False),
                        str(item.get("topic") or "").strip(),
                        str(item.get("hot_signal") or "").strip(),
                        str(item.get("why_viral") or "").strip(),
                        str(item.get("content_angle") or "").strip(),
                        json.dumps(suggested_formats, ensure_ascii=False),
                        str(item.get("audience_hook") or "").strip(),
                        json.dumps(keywords, ensure_ascii=False),
                        str(item.get("niche") or "").strip(),
                        str(item.get("status") or "active").strip(),
                        str(item.get("created_at") or now),
                    ),
                )
                row = self._conn.execute("SELECT * FROM trend_analyses WHERE id = ?", (tid,)).fetchone()
                if row:
                    saved.append(self._row_to_trend(row))
            self._conn.commit()
        return saved

    def get_trend_analysis(self, trend_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trend_analyses WHERE id = ?",
                (str(trend_id or "").strip(),),
            ).fetchone()
            return self._row_to_trend(row) if row else None

    def list_trend_analyses(self, limit: int = 40, niche: Optional[str] = None) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 40), 200))
        with self._lock:
            if niche and str(niche).strip():
                rows = self._conn.execute(
                    "SELECT * FROM trend_analyses WHERE status = 'active' AND LOWER(niche) LIKE ? ORDER BY created_at DESC LIMIT ?",
                    (f"%{str(niche).strip().lower()}%", lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trend_analyses WHERE status = 'active' ORDER BY created_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [self._row_to_trend(r) for r in rows]

    def create_draft(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        did = str(payload.get("id") or "").strip() or _new_id("draft")
        now = _utc_now_iso()
        content = str(payload.get("content") or "").strip()
        char_count = int(payload.get("char_count") if payload.get("char_count") is not None else len(content))
        status = str(payload.get("status") or "draft").strip().lower()
        if status not in VALID_DRAFT_STATUSES:
            status = "draft"
        use_style = payload.get("use_as_style_example")
        if use_style is None:
            use_style_int = 1 if status == "approved" else 0
        else:
            use_style_int = 1 if use_style else 0

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO threads_drafts (
                    id, trend_id, source_item_ids_json, persona_id, content_format,
                    topic, angle, content, hashtags_json, media_url, media_local_path,
                    char_count, uniqueness_score, ai_notes, ai_cliche_flags_json,
                    status, use_as_style_example, human_feedback, target_account_ids_json,
                    scheduled_at, publish_mode, autopub_content_id, published_url,
                    published_at, error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    payload.get("trend_id") or None,
                    json.dumps([str(x) for x in (payload.get("source_item_ids") or []) if str(x).strip()], ensure_ascii=False),
                    str(payload.get("persona_id") or "genz_relatable").strip(),
                    str(payload.get("content_format") or "confession").strip(),
                    str(payload.get("topic") or "").strip(),
                    str(payload.get("angle") or "").strip(),
                    content,
                    json.dumps([str(x) for x in (payload.get("hashtags") or []) if str(x).strip()], ensure_ascii=False),
                    str(payload.get("media_url") or "").strip(),
                    str(payload.get("media_local_path") or "").strip(),
                    char_count,
                    float(payload.get("uniqueness_score") or 0.0),
                    str(payload.get("ai_notes") or "").strip(),
                    json.dumps([str(x) for x in (payload.get("ai_cliche_flags") or [])], ensure_ascii=False),
                    status,
                    use_style_int,
                    str(payload.get("human_feedback") or "").strip(),
                    json.dumps([str(x) for x in (payload.get("target_account_ids") or []) if str(x).strip()], ensure_ascii=False),
                    str(payload.get("scheduled_at") or "").strip(),
                    str(payload.get("publish_mode") or "now").strip(),
                    str(payload.get("autopub_content_id") or "").strip(),
                    str(payload.get("published_url") or "").strip(),
                    str(payload.get("published_at") or "").strip(),
                    str(payload.get("error_message") or "").strip(),
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return self.get_draft(did)  # type: ignore[return-value]

    def get_draft(self, draft_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM threads_drafts WHERE id = ?",
                (str(draft_id or "").strip(),),
            ).fetchone()
            return self._row_to_draft(row) if row else None

    def list_drafts(
        self,
        status: Optional[str] = None,
        persona_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        lim = max(1, min(int(limit or 100), 500))
        off = max(0, int(offset or 0))
        clauses: List[str] = []
        params: List[Any] = []
        if status and str(status).strip().lower() not in ("", "all"):
            clauses.append("status = ?")
            params.append(str(status).strip().lower())
        if persona_id and str(persona_id).strip().lower() not in ("", "all"):
            clauses.append("persona_id = ?")
            params.append(str(persona_id).strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) FROM threads_drafts {where_sql}", params).fetchone()[0] or 0
            )
            rows = self._conn.execute(
                f"SELECT * FROM threads_drafts {where_sql} ORDER BY updated_at DESC, created_at DESC LIMIT ? OFFSET ?",
                [*params, lim, off],
            ).fetchall()
            return {
                "total": total,
                "limit": lim,
                "offset": off,
                "items": [self._row_to_draft(r) for r in rows],
            }

    def update_draft(self, draft_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        existing = self.get_draft(draft_id)
        if not existing:
            return None

        now = _utc_now_iso()
        updates: Dict[str, Any] = {"updated_at": now}

        simple_str_fields = (
            "trend_id",
            "persona_id",
            "content_format",
            "topic",
            "angle",
            "media_url",
            "media_local_path",
            "ai_notes",
            "human_feedback",
            "scheduled_at",
            "publish_mode",
            "autopub_content_id",
            "published_url",
            "published_at",
            "error_message",
        )
        for key in simple_str_fields:
            if key in fields:
                val = fields[key]
                updates[key] = None if (key == "trend_id" and not val) else str(val or "").strip()

        if "content" in fields:
            txt = str(fields["content"] or "").strip()
            updates["content"] = txt
            updates["char_count"] = len(txt)

        if "uniqueness_score" in fields and fields["uniqueness_score"] is not None:
            updates["uniqueness_score"] = float(fields["uniqueness_score"])

        json_list_map = {
            "source_item_ids": "source_item_ids_json",
            "hashtags": "hashtags_json",
            "ai_cliche_flags": "ai_cliche_flags_json",
            "target_account_ids": "target_account_ids_json",
        }
        for key, col in json_list_map.items():
            if key in fields:
                updates[col] = json.dumps([str(x) for x in (fields[key] or [])], ensure_ascii=False)

        if "status" in fields and fields["status"]:
            st = str(fields["status"]).strip().lower()
            if st in VALID_DRAFT_STATUSES:
                updates["status"] = st
                if st == "approved" and "use_as_style_example" not in fields:
                    updates["use_as_style_example"] = 1
                elif st == "rejected" and "use_as_style_example" not in fields:
                    updates["use_as_style_example"] = 0

        if "use_as_style_example" in fields and fields["use_as_style_example"] is not None:
            updates["use_as_style_example"] = 1 if fields["use_as_style_example"] else 0

        set_clause = ", ".join(f"{col} = ?" for col in updates.keys())
        params = list(updates.values()) + [str(draft_id).strip()]
        with self._lock:
            self._conn.execute(f"UPDATE threads_drafts SET {set_clause} WHERE id = ?", params)
            self._conn.commit()
            return self.get_draft(draft_id)

    def set_draft_status(
        self,
        draft_id: str,
        status: str,
        human_feedback: Optional[str] = None,
        use_as_style_example: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        payload: Dict[str, Any] = {"status": status}
        if human_feedback is not None:
            payload["human_feedback"] = human_feedback
        if use_as_style_example is not None:
            payload["use_as_style_example"] = use_as_style_example
        return self.update_draft(draft_id, **payload)

    def delete_draft(self, draft_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM threads_drafts WHERE id = ?", (str(draft_id or "").strip(),))
            self._conn.commit()
            return cur.rowcount > 0

    def get_approved_style_examples(
        self,
        persona_id: Optional[str] = None,
        limit: int = 8,
    ) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 8), 30))
        with self._lock:
            if persona_id and str(persona_id).strip():
                rows = self._conn.execute(
                    """
                    SELECT * FROM threads_drafts
                    WHERE use_as_style_example = 1
                      AND status IN ('approved', 'publishing', 'scheduled', 'published')
                      AND persona_id = ?
                      AND LENGTH(TRIM(content)) > 0
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (str(persona_id).strip(), lim),
                ).fetchall()
                if len(rows) < lim:
                    existing_ids = {r["id"] for r in rows}
                    extra = self._conn.execute(
                        """
                        SELECT * FROM threads_drafts
                        WHERE use_as_style_example = 1
                          AND status IN ('approved', 'publishing', 'scheduled', 'published')
                          AND LENGTH(TRIM(content)) > 0
                        ORDER BY updated_at DESC
                        LIMIT ?
                        """,
                        (lim,),
                    ).fetchall()
                    rows = list(rows) + [r for r in extra if r["id"] not in existing_ids]
                    rows = rows[:lim]
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM threads_drafts
                    WHERE use_as_style_example = 1
                      AND status IN ('approved', 'publishing', 'scheduled', 'published')
                      AND LENGTH(TRIM(content)) > 0
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            return [self._row_to_draft(r) for r in rows]

    def list_used_market_item_ids(self) -> Set[str]:
        used: Set[str] = set()
        with self._lock:
            for row in self._conn.execute("SELECT source_item_ids_json FROM trend_analyses").fetchall():
                for sid in _safe_json_loads(row["source_item_ids_json"], []):
                    if sid:
                        used.add(str(sid))
            for row in self._conn.execute("SELECT source_item_ids_json FROM threads_drafts").fetchall():
                for sid in _safe_json_loads(row["source_item_ids_json"], []):
                    if sid:
                        used.add(str(sid))
        return used

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            counts: Dict[str, int] = {st: 0 for st in VALID_DRAFT_STATUSES}
            for row in self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM threads_drafts GROUP BY status"
            ).fetchall():
                st = str(row["status"] or "")
                counts[st] = int(row["cnt"] or 0)
            style_examples = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM threads_drafts WHERE use_as_style_example = 1 AND status IN ('approved', 'publishing', 'scheduled', 'published')"
                ).fetchone()[0]
                or 0
            )
            trends_count = int(
                self._conn.execute("SELECT COUNT(*) FROM trend_analyses WHERE status = 'active'").fetchone()[0]
                or 0
            )
            return {
                "drafts_by_status": counts,
                "total_drafts": sum(counts.values()),
                "style_examples_count": style_examples,
                "trend_analyses_count": trends_count,
                "used_market_items_count": len(self.list_used_market_item_ids()),
            }


_DEFAULT_STORE_LOCK = threading.Lock()
_DEFAULT_STORE: Optional[ThreadsContentStore] = None


def get_default_store(db_path: Optional[str | Path] = None) -> ThreadsContentStore:
    global _DEFAULT_STORE
    if db_path is not None:
        return ThreadsContentStore(db_path=db_path)
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = ThreadsContentStore()
        return _DEFAULT_STORE


def reset_default_store_for_tests() -> None:
    global _DEFAULT_STORE
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is not None:
            _DEFAULT_STORE.close()
            _DEFAULT_STORE = None
