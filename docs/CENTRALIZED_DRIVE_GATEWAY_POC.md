# Centralized Drive Gateway POC

**Status:** architecture review only. No Worker, D1, OAuth, Drive, or R2 changes were deployed or applied.

## Goal and boundary

Let approved App_Video members use one shared Creator input/output Drive through the existing Cloudflare Worker, without each member configuring Google OAuth. Keep the current `/api/app/market/*` behavior and its Market folder restriction unchanged. Put every new endpoint under `/api/reup/v1/*`, use `reup_*` D1 tables, and use separate Creator input and Reup output folder IDs.

```text
Muse JSON in private Creator input folder
             │ scoped read
             ▼
App_Video ── Bearer member credential ──► Worker /api/reup/v1
                                           ├── D1 reup_* registry and leases
                                           └── Google Drive API ── private output folder
```

Laptop processing remains local: source video download, edit, render, and cover creation stay on the laptop. Only Creator JSON and verified final products cross the Gateway. R2 is optional and should not be part of the first POC.

## Existing components to reuse

Audited on the Creator Reup branch after commit `f77454c`:

- `CloudflareBridgeClient` already sends the per-member Bearer token and a device ID.
- The Worker already hashes member tokens, checks revocation, and enforces scopes. Extend that contract with `reup_read` and `reup_write` only for `/api/reup/v1/*`.
- `CreatorDriveSyncService` owns the Creator-specific cursor and SQLite import flow. Its current `list_market_files` / `download_market_file` calls are intentionally blocked because those endpoints only allow `01_Market_Data`.
- The Creator store already records video identity, rights, production jobs, and output file IDs locally. Keep that local workflow; D1 becomes the shared claim and artifact registry.
- The Worker already creates a Google service-account access token. Its current helper defaults to `drive.readonly`, and Market routes use the Market folder resolver. Reup must have a separate Drive authorization/configuration path and folder validation.

There is no Creator-specific direct Google Drive OAuth connector in this branch. OAuth found under `server/src/social-account/` and the YouTube publishing adapter is for social publishing accounts, not Drive. Keep manual JSON import as the immediate fallback; do not describe it as Drive OAuth.

## Drive access feasibility — approval gate

The current Worker service-account credential is read-only. Upload requires a distinct write-capable authorization and folder-level permissions. Before coding the Gateway, verify what the team's “5 TB Drive” actually is:

1. **Google Workspace Shared Drive:** a dedicated service account can be granted access to only the approved shared drive/folders; confirm the account has a role that can create files and that the Drive API scope works for both existing Muse JSON and newly created artifacts.
2. **Personal My Drive / Google One:** Google service accounts have no Drive storage quota and cannot own files. A service-account upload to the personal 5 TB area is therefore not an accepted design. Options are a one-time OAuth grant from the Drive owner, with its refresh token held only as a Cloudflare Worker secret, or moving the shared store to a supported Shared Drive. This is a single central owner authorization, not per-member OAuth. See Google's [Shared Drive guidance](https://developers.google.com/workspace/drive/api/guides/about-shareddrives) and [file creation guidance](https://developers.google.com/workspace/drive/api/guides/create-file).

The repository does not identify the Drive account type or prove write access. This is the main live POC blocker. The service-account read-only path may continue for Market; do not broaden it or share its key with laptops.

## Separate API and data contract

All `/api/reup/v1/*` requests use HTTPS and the existing `Authorization: Bearer` member credential. Authenticate with the shared token verifier, but apply a separate Reup scope map. Unknown Reup routes fail closed. The existing Market route and `requiredAppScope` rules stay unchanged.

| Endpoint | Scope | Behavior |
| --- | --- | --- |
| `GET /api/reup/v1/creator-files?cursor=...` | `reup_read` | List JSON only under the configured Creator input folder; stable cursor is `(modifiedTime, fileId)` plus Drive page token. |
| `GET /api/reup/v1/creator-files/{fileId}` | `reup_read` | Verify folder ancestry and JSON type, then stream the private file. |
| `GET /api/reup/v1/videos/{sourcePlatform}/{sourceVideoId}` | `reup_read` | Return shared dedup, rights, and production state; never grant rights implicitly. |
| `POST /api/reup/v1/jobs/claim` | `reup_write` | Atomically claim an eligible job using a lease and idempotency key. |
| `POST /api/reup/v1/uploads` | `reup_write` | Create or return an upload session for one artifact (`final.mp4`, cover, or `metadata.json`). |
| `PUT /api/reup/v1/uploads/{uploadId}/chunks/{n}` | `reup_write` | Forward one bounded, checksummed chunk to the server-held Drive resumable session. |
| `GET /api/reup/v1/uploads/{uploadId}` | `reup_read` | Return received offset and retryable status; never return the Drive session URI. |
| `POST /api/reup/v1/uploads/{uploadId}/finalize` | `reup_write` | Verify Drive metadata/checksum and atomically record the artifact. |

Input and output folder IDs are Worker configuration, not client-controlled query parameters. The Worker verifies every input file's ancestry. Output files inherit the private destination folder's access; do not create public links or `anyone` permissions.

### D1 namespace proposal

- `reup_creator_files`: input Drive file ID, modified time, checksum, import status, crawl ID, and error/checkpoint details.
- `reup_creator_videos`: source platform, creator ID, source video ID/URL, metadata JSON, metrics provenance, rights status, and timestamps. Unique key: `(source_platform, source_video_id)`.
- `reup_production_jobs`: job ID, source identity, config fingerprint, state/checkpoint, attempts, lease owner/expiry, and error. Unique key prevents a second active/completed job for the same source and production configuration.
- `reup_upload_sessions`: idempotency key, artifact type, expected size/hash, **Worker-encrypted** Drive resumable session URI, acknowledged offset, and expiry. Use an AES-GCM key held only as a Worker Secret; never return the URI to a laptop or store it in plaintext in D1.
- `reup_products`: production job, artifact type, private Drive file ID, verified size/checksum, and state. Unique key: `(job_id, artifact_type)`.
- `reup_audit`: member/client ID, action, object ID, outcome, and timestamp; never store credentials or media bytes.

Keep raw video out of D1. Use conditional updates/unique constraints for atomic claims and finalization; a laptop must renew or lose an expired lease before continuing. Retry with the same idempotency key returns the existing upload/job state instead of creating duplicates. Only mark a product package `ready_for_publish` when all required artifacts verify.

## Upload and runtime limits

Use Drive's resumable upload API. Keep each chunk a multiple of 256 KiB (except the last), persist the session URI server-side, handle `308 Resume Incomplete`, and query Drive's acknowledged `Range` after a dropped response. Google says the session URI expires after one week; an expired session restarts the artifact upload without rerendering.

The Worker should stream request bodies instead of buffering the full MP4. Cloudflare documents 128 MB Worker memory; incoming body limits depend on the zone plan (100 MB on Free/Pro, 200 MB on Business, up to 5 GB on Enterprise). Use bounded chunks well below the observed zone limit. Free Workers allow 10 ms CPU per request and Paid Workers default to 5 minutes; hashing and D1 work must be measured on the actual plan. See [Worker limits](https://developers.cloudflare.com/workers/platform/limits/) and [Worker streaming guidance](https://developers.cloudflare.com/workers/best-practices/).

Drive returns `size`, `md5Checksum`, and (when available) `sha256Checksum` for binary files. Compare returned values against the local artifact before recording a product. For stronger per-chunk transport verification, include each chunk's SHA-256 and verify it before forwarding. Store only checksums and metadata in D1. See [Drive resumable uploads](https://developers.google.com/workspace/drive/api/guides/manage-uploads) and the [Drive file resource](https://developers.google.com/workspace/drive/api/reference/rest/v3/files).

D1 stores metadata only and is sufficient for a modest shared registry if writes are batched and indexed. Current published limits are 500 MB per database on Free and 10 GB on Paid, with a 2 MB row limit; the active account plan and remaining quota have not been checked. See [D1 limits](https://developers.cloudflare.com/d1/platform/limits/).

## Cost and fallback

- First POC uses the existing Worker and D1; no new server and no R2 by default.
- Avoid R2 until a real Drive resumable-session interruption shows that direct bounded forwarding is insufficient. If added, scope it to temporary artifacts, record an expiry, and verify deletion.
- Confirm Worker/D1 plan and usage before enabling the POC. No cost estimate is asserted because the account's plan and usage are unknown.
- Keep current manual Creator JSON import available. Direct Google OAuth on each laptop is not present in this module today. If a direct OAuth fallback is required, build and review that separately; do not silently add refresh tokens to `.env`, SQLite, logs, or Git.

## POC acceptance gates

1. Confirm whether the 5 TB destination is a Shared Drive or personal My Drive and prove the selected Worker identity can read the approved input folder and write the output folder.
2. Use a real Muse JSON when one is available; prove list pagination and resume do not miss equal-modified-time files. Keep current fixtures for deterministic tests.
3. Two laptop clients import the same `(source_platform, source_video_id)` and observe one shared record and one claim winner.
4. Upload an explicitly permitted sample MP4, cover, and metadata from one laptop; interrupt and resume a chunk; verify Drive file IDs, privacy, size, checksums, and D1 state from the second client.
5. Verify wrong-scope requests, out-of-folder file IDs, revoked credentials, duplicate idempotency keys, incomplete product packages, and expired upload sessions fail safely.
6. Confirm App_Video can read the private uploaded product after the laptop is offline, without making the file public.

No Worker/D1 migration, scope, OAuth secret, folder permission, or deployment is changed in this POC review branch.
