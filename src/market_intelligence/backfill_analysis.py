"""Backfill Threads display fields from each archived raw file without re-ingesting metrics."""

import json
import os
import sqlite3
from typing import Any, Dict

from .normalizer import normalize_payload


_ANALYSIS_KEYS = ("topic", "analysis", "traffic_analysis", "commercial_assessment")


def backfill_threads_analysis(db_path: str, *, apply: bool = False) -> Dict[str, int]:
    """Repair item and point-in-time snapshot display data; dry-run by default.

    Every snapshot is repaired from its own ``raw_file_id``. No item, snapshot,
    metric, quality flag, source association or history row is created/deleted.
    """
    counts = {"files": 0, "missing_files": 0, "items": 0, "snapshots": 0}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        raw_files = conn.execute(
            "SELECT file_id, file_name, folder_path, raw_path FROM raw_drive_files WHERE status = 'synced'"
        ).fetchall()
        for raw_file in raw_files:
            raw_path = raw_file["raw_path"]
            if not raw_path or not os.path.isfile(raw_path):
                counts["missing_files"] += 1
                continue
            with open(raw_path, "r", encoding="utf-8-sig") as stream:
                payload = json.load(stream)
            normalized = normalize_payload(
                payload, file_name=raw_file["file_name"], folder_path=raw_file["folder_path"]
            )
            threads = [item for item in normalized["items"] if item.get("platform") == "threads"]
            if not threads:
                continue
            counts["files"] += 1
            for item in threads:
                meta = item.get("extra_meta") or {}
                source_meta = {key: meta[key] for key in _ANALYSIS_KEYS if key in meta}
                content = item.get("text_content")
                if not source_meta and not content:
                    continue
                key = item["dedup_key"]
                for row in conn.execute(
                    "SELECT id, text_content, summary_vi, extra_meta_json FROM market_items "
                    "WHERE raw_file_id = ? AND dedup_key = ?", (raw_file["file_id"], key)
                ):
                    merged = {**source_meta, **json.loads(row["extra_meta_json"] or "{}")}
                    next_text = row["text_content"] or content
                    next_summary = row["summary_vi"] or content
                    next_meta = json.dumps(merged, ensure_ascii=False)
                    if (next_text, next_summary, next_meta) != (
                        row["text_content"], row["summary_vi"], row["extra_meta_json"]
                    ):
                        counts["items"] += 1
                        if apply:
                            conn.execute(
                                "UPDATE market_items SET text_content=?, summary_vi=?, extra_meta_json=? WHERE id=?",
                                (next_text, next_summary, next_meta, row["id"]),
                            )
                for row in conn.execute(
                    "SELECT id, summary_vi, extra_meta_json FROM market_item_snapshots "
                    "WHERE raw_file_id = ? AND dedup_key = ?", (raw_file["file_id"], key)
                ):
                    merged = {**source_meta, **json.loads(row["extra_meta_json"] or "{}")}
                    next_summary = row["summary_vi"] or content
                    next_meta = json.dumps(merged, ensure_ascii=False)
                    if (next_summary, next_meta) != (row["summary_vi"], row["extra_meta_json"]):
                        counts["snapshots"] += 1
                        if apply:
                            conn.execute(
                                "UPDATE market_item_snapshots SET summary_vi=?, extra_meta_json=? WHERE id=?",
                                (next_summary, next_meta, row["id"]),
                            )
        if apply:
            conn.commit()
        else:
            conn.rollback()
        return counts
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Repair Threads analysis display fields from archived raw JSON")
    parser.add_argument("db_path", help="Path to market_intel.db")
    parser.add_argument("--apply", action="store_true", help="Commit repairs; default is dry-run")
    args = parser.parse_args()
    print(json.dumps(backfill_threads_analysis(args.db_path, apply=args.apply), ensure_ascii=False))
