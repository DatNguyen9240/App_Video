# Creator Reup Phase 2A

## Scope

Phase 2A extends the existing Reup tab and `src/creator_reup/` package. It supports Muse full-creator imports, a persistent local creator library, sequential production queues, and private Google Drive output. It does not add profile scraping, Muse polling, Cloudflare Publisher, or real-platform posting.

## Creator JSON

- The current qualified-target contract remains Schema 1.1. Schema 1.0 remains accepted for backward compatibility.
- Full creator requests use Schema 1.2 root `crawl_mode=full|incremental` and `crawl_status=complete|partial`. See [the authoritative data contract](CREATOR_CRAWLER_DATA_CONTRACT_V1_2.md) for checkpoints, counters and Muse handoff.
- Full creator imports retain every valid video identity, even when the local quality filters fail or metadata is missing. Unavailable values remain null. Filter results can be recalculated later.
- A complete profile crawl closes the request. A partial crawl remains awaiting continuation. Imports never grant reuse rights; every video starts with `pending_review`.
- Reimport updates creator/video metadata and metrics while retaining rights decisions, production jobs, and dedup state. New IDs are added incrementally.

## Production and recovery

The Reup tab creates one durable, sequential queue using the selected sort strategy: oldest, newest, highest views, highest likes, or views tier then oldest. The runner uses the existing `run_reup_pipeline` for each eligible video, then validates the final MP4, extracts a JPEG cover, and uploads `final.mp4`, `cover.jpg`, and `metadata.json`.

Raw downloads and render scratch files stay on the device. A product becomes `ready_for_publish` only after Drive reports all three files under the app-managed folder and their name, MIME type, parent, size, and MD5 match the expected artifact. Drive file IDs and checksums are kept in the Creator Reup SQLite registry. Files are private by default; the app does not create sharing permissions.

The queue records stage and job status in SQLite. On restart, a valid completed render resumes at Drive upload; an interrupted or missing render resumes at the render stage. A failed upload retries against the same Drive file IDs and resumable session. Scratch folders are removed only after the product is verified, including cleanup of folders left by a crash after verification. Per-video errors do not stop the rest of the queue.

## API additions

- `POST /api/creator_reup/requests` accepts `mode=qualified_target|full_creator`; full creator also accepts `crawl_mode`, `previous_crawl_id` for incremental, and `safety_scan_cap`. Incremental exports known IDs to a private Drive registry JSON before generating the prompt.
- `GET /api/creator_reup/videos` supports `limit`, `offset`, filter state, rights state, and production sort order.
- `POST /api/creator_reup/run_selected` creates and starts a rights-checked production queue.
- `GET|POST /api/creator_reup/production_queues`, `GET /api/creator_reup/production_queues/<queue_id>`, and `POST /api/creator_reup/production_queues/<queue_id>/action` expose queue status and start/pause/resume/cancel/retry controls.
- `GET /api/creator_reup/drive`, `POST /api/creator_reup/drive/connect`, and `POST|DELETE /api/creator_reup/drive/disconnect` manage this device's Drive connection.
- `GET /api/creator_reup/drive/input` and `POST /api/creator_reup/drive/input/connect` manage separate read-only OAuth for Creator_Crawler JSON. The Creator request's folder ID sets its sync scope; Market endpoints are not used.

SQLite initializes the additive queue/product tables and columns automatically. There is no separate migration command.

## Drive setup and credentials

Set `GOOGLE_DRIVE_OAUTH_CLIENT_ID` and `GOOGLE_DRIVE_OAUTH_CLIENT_SECRET` for a Google OAuth Desktop client with the Drive API enabled. These settings are separate from the existing YouTube OAuth client. The app requests the narrow `drive.file` scope, creates a private `App_Video_Reup` folder, and stores the refresh token in the current Windows user's Credential Manager. OAuth values and manual download cookies are not written to SQLite. Browser profile selection may be restored from its non-secret reference. If restart interrupts a queue that still needs manually pasted cookies, the queue pauses and asks for the cookies again before resuming; a completed render can continue straight to Drive upload.

## Verification

Run the Creator Reup checks with a workspace-local pytest temp directory:

```powershell
python -m pytest -q --basetemp=.tmp_creator_reup_tests tests/test_18_creator_reup_phase1.py tests/test_19_creator_reup_phase2a.py
```

The Phase 2A tests cover 100-video full imports, duplicate and incremental imports, metadata refresh without state loss, partial-crawl handling, missing metadata, rights gating, sorting, duplicate queue prevention, restart recovery, upload-only retry, terminal queue actions, and safe scratch cleanup. Drive and pipeline interactions use mocks; no live OAuth or upload is performed.

## Known limits

- The registry and atomic production claims are local SQLite. Two different laptops do not yet share Creator Reup claims or library state. The state endpoint reports `dedup_scope=local_sqlite_only`; Cloudflare D1 coordination remains a separate follow-up.
- Google OAuth and actual Drive resumable uploads require a configured Desktop OAuth client and were not exercised against a live account in this implementation.
- If a download depends on manually pasted cookies, the user must provide those cookies again after restarting the app. Raw cookies are deliberately not persisted.
- Publisher automation and Cloudflare Worker changes are out of scope. `ready_for_publish` is a product inventory state only; it does not schedule or publish a post.
