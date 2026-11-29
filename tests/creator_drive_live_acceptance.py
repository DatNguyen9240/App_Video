"""Opt-in private Drive smoke test with an already rendered, licensed sample."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from creator_reup import CreatorReupStore, GoogleDriveOutput, build_creator_crawl_prompt, parse_creator_crawl_payload
from creator_reup.drive_output import GoogleDriveOAuth
from creator_reup.models import verify_local_mp4_output
from creator_reup.production import CreatorProductionRunner


def main() -> int:
    parser = argparse.ArgumentParser(description="Private Creator Reup Drive upload acceptance")
    parser.add_argument("--creator-json", type=Path, required=True)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--mp4", type=Path, required=True)
    parser.add_argument("--cover", type=Path, required=True)
    parser.add_argument("--rights-evidence", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True, help="Isolated test registry directory")
    parser.add_argument("--execute", action="store_true", help="Upload three private artifacts to Drive")
    parser.add_argument("--rights-reviewed", action="store_true",
                        help="Confirm the separate rights evidence was manually reviewed")
    args = parser.parse_args()

    raw_bytes = args.creator_json.read_bytes()
    bundle = parse_creator_crawl_payload(raw_bytes)
    if bundle["schema_version"] != "1.2" or bundle["crawl_mode"] != "full" or bundle["scope_status"] != "complete":
        parser.error("Live sample requires a complete, production Schema v1.2 full crawl.")
    if str(bundle["request_id"]).startswith("manual_sample_"):
        parser.error("Acceptance sample JSON cannot be promoted to a production request.")
    matches = [item for item in bundle["items"] if item["source_video_id"] == args.video_id]
    if len(matches) != 1:
        parser.error("Selected video ID must occur exactly once in the JSON.")
    if not args.rights_evidence.is_file() or args.rights_evidence.stat().st_size == 0:
        parser.error("Supply a separate, nonempty rights evidence file.")
    valid, reason = verify_local_mp4_output(str(args.mp4))
    if not valid:
        parser.error(f"MP4 validation failed: {reason}")
    if not args.cover.is_file() or args.cover.stat().st_size <= 512 or args.cover.read_bytes()[:2] != b"\xff\xd8":
        parser.error("Cover must be a nonempty JPEG.")
    if args.execute and not args.rights_reviewed:
        parser.error("Live upload requires explicit --rights-reviewed after manual rights review.")

    evidence_hash = hashlib.sha256(args.rights_evidence.read_bytes()).hexdigest()
    print(json.dumps({
        "preflight": "passed", "platform": bundle["platform"], "video_id": args.video_id,
        "mp4_bytes": args.mp4.stat().st_size, "cover_bytes": args.cover.stat().st_size,
        "rights_evidence_sha256": evidence_hash, "upload": "requested" if args.execute else "not_requested",
    }))
    if not args.execute:
        return 0

    args.work_dir.mkdir(parents=True, exist_ok=True)
    store = CreatorReupStore(data_dir=str(args.work_dir))
    request = build_creator_crawl_prompt(
        profile_url=bundle["creators"][0]["profile_url"], mode="full_creator",
        request_id=bundle["request_id"], crawl_id=bundle["crawl_id"],
    )
    if not store.get_crawl_request(bundle["request_id"]):
        store.create_crawl_request(request)
    store.ingest_creator_json(raw_payload=raw_bytes, file_name=args.creator_json.name, source_kind="manual")
    key = f"{bundle['platform']}:{args.video_id}"
    video = store.get_video(key)
    if not video:
        parser.error("Selected video was not imported.")
    if video["filter_status"] != "passed":
        parser.error(f"Selected video does not pass the production filter: {video['filter_status']}")
    if video["rights_status"] == "pending_review":
        store.update_video_rights([key], rights_status="approved_for_reup",
                                  rights_note=f"Isolated live sample evidence SHA256 {evidence_hash}")
    elif video["rights_status"] != "approved_for_reup" or evidence_hash not in (video["rights_note"] or ""):
        parser.error("Existing sample rights state does not match the reviewed evidence.")

    oauth = GoogleDriveOAuth(store)
    status = oauth.status()
    if not status["configured"] or not status["connected"]:
        parser.error("Google OAuth Desktop output is not configured and connected.")
    drive = GoogleDriveOutput(store, oauth)
    job = next((candidate for candidate in store.list_reup_jobs(limit=200)
                if candidate["video_key"] == key and candidate["status"] == "completed"), None)
    if job is None:
        queue, blocked = store.create_production_queue([key])
        if blocked:
            parser.error(f"Could not create sample queue: {blocked[0]['reason']}")
        job = store.get_job(queue["items"][0]["job_id"])
        job = store.update_reup_job_status(
            job["job_id"], status="completed", output_path=str(args.mp4.resolve()),
            output_filename=args.mp4.name,
        )
    if not job or job["status"] != "completed":
        parser.error("Sample MP4 was not accepted as a completed render.")
    runner = CreatorProductionRunner(store, drive, pipeline_loader=lambda: None)
    metadata = runner._build_metadata(job, str(args.mp4))
    drive.upload_product(job, str(args.cover), metadata)
    product = store.get_video_product(key)
    print(json.dumps({
        "live_upload": product["status"], "job_id": job["job_id"],
        "final_file_id": product["final_file_id"], "cover_file_id": product["cover_file_id"],
        "metadata_file_id": product["metadata_file_id"],
        "render_stage": "pre-rendered licensed sample",
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
