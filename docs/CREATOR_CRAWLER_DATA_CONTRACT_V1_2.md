# Creator Crawler Data Contract v1.2

This is the App_Video handoff contract for Muse. It supplements the Muse Schema
v1.2 and Skill v1.2 with the Architect decisions of 2026-11-29. The existing
v1.0 and v1.1 files retain their original meaning and are parsed separately.

## Producer and consumer

- Muse collects permitted metadata only. App_Video owns filters, dedup, rights
  approval, ranking and production. `items` contains videos only; image/text
  posts are counted in `stats.notes_count` and never inserted as videos.
- Full crawl uses `crawl_mode: "full"`; incremental uses `"incremental"` and a
  `previous_crawl_id` plus a Drive registry JSON of known video IDs. A pinned
  or previously seen video alone is not proof that the list is caught up.
- `safety_scan_cap` defaults to 10,000 across the crawl chain. Hitting it means
  `partial` and `scan_limit_reached`; it is not a target count.

## Reconciliation with the two Muse v1.2 documents

| Muse text | Accepted Phase 2A rule |
| --- | --- |
| Schema 7.4 and Skill sections 2–5 put `note` records in `items` | Architect decision: `items` holds videos only; `notes_count` records notes. |
| Schema 7.5 and Skill section 4 use minute-based file names | Use the full `crawl_id` in every name. |
| Separate enumeration/enrichment states are omitted in the JSON shape | Emit `crawl.enumeration_status` and `crawl.enrichment_status`; older v1.2 files may omit them and the parser derives them. |
| Skill says incremental can stop at a known ID and date threshold | The prompt requires a verified caught-up boundary; one old or pinned video alone is insufficient. |

The two real Douyin/Bilibili exports delivered on 2026-11-28 are v1.1
acceptance samples (10 and 5 videos). They remain importable for validation,
but do not close production requests or approve reuse rights. No real v1.2
Muse export has yet been delivered; v1.2 tests use contract-shaped fixtures.

## JSON shape

```json
{
  "schema_version": "1.2",
  "request_id": "creq_...",
  "crawl_id": "ccr_YYYYMMDD_HHmmss_douyin_creator_rand4",
  "crawl_mode": "full",
  "crawl_status": "complete",
  "platform": "douyin",
  "creator": {"creator_id": "...", "creator_name": "...", "profile_url": "https://www.douyin.com/user/..."},
  "crawl": {
    "crawled_at": "2026-11-29T12:00:00+08:00",
    "method": "douyin_web_ui",
    "session": "user_logged_in",
    "filters": null,
    "stop_reason": "profile_exhausted",
    "is_checkpoint": false,
    "checkpoint_seq": 0,
    "resume": null,
    "previous_crawl_id": null,
    "known_video_ids_count": null,
    "enumeration_status": "complete",
    "enrichment_status": "complete"
  },
  "stats": {
    "listed_count": 1,
    "video_count": 1,
    "notes_count": 0,
    "enriched_count": 1,
    "enrichment_failed_count": 0,
    "enrichment_failed_ids": [],
    "items_returned": 1,
    "stop_reason": "profile_exhausted"
  },
  "items": [{
    "video_id": "1234567890123456789", "creator_id": "...",
    "video_url": "https://www.douyin.com/video/1234567890123456789",
    "content_type": "video", "title": null, "thumbnail": null,
    "published_at": null, "duration_seconds": null,
    "views": null, "likes": null, "likes_display": "7.0K",
    "likes_approx": 7000, "comments": null, "shares": null,
    "favorites": null, "metrics_precision": "display_rounded",
    "metrics_source": "video_page", "enrichment_level": "detail",
    "crawled_at": "2026-11-29T12:00:00+08:00"
  }]
}
```

`topic` and note records are not video items. Null source metrics remain null;
display rounded values and approximations are separate from exact counts.
Accepted `metrics_source` values are `grid`, `video_page`, `api_list`, and
`api_detail`; additional collector methods require a contract revision.

## Completion and checkpoints

- `complete` iff stop reason is `profile_exhausted` for full or `caught_up` for
  incremental, there are no enrichment failures, and `is_checkpoint=false`.
- A checkpoint has `crawl_status=partial`, `is_checkpoint=true`, sequence > 0,
  and a nonempty `resume` object. It keeps the same crawl ID. A final JSON uses
  sequence 0. A late checkpoint cannot overwrite a final import.
- `crawl.enumeration_status` and `crawl.enrichment_status` are optional in the
  two delivered Muse v1.2 documents; App_Video derives them when absent and
  validates them when supplied. Muse should emit both in new exports.
- `stats.items_returned` equals `items.length`; `listed_count` covers video and
  notes; duplicate video IDs or invalid video identity reject the file. Failed
  enrichment IDs must refer to items; at most 100 IDs are listed and truncation
  must be explicit.
- File names include the **full** crawl ID to avoid collision:
  `creator_crawl_<platform>_<creator_id>_<crawl_id>.json`, and checkpoints add
  `_ckpt<seq>` before `.json`.

## Drive and security

Creator JSON sync uses a dedicated Google Drive read-only OAuth token stored in
the current Windows user's Credential Manager and an explicitly configured
Creator_Crawler folder ID. It never calls Market Worker endpoints. This token
has broad Drive read scope at Google consent level; application code limits
listing and downloads to the configured folder. Google recommends `drive.file`
with Picker for narrower per-file access, but the current unattended folder
sync cannot assume Muse-created files have been opened with the app.

For later laptop-independent publishing, a dedicated service account can be
granted access to the private Reup output folder. Its credential must be held
in Cloudflare Worker Secrets; do not copy a laptop refresh token or make files
public. This is a Phase 2 design decision, not Publisher implementation.

References: [Google Drive scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth),
[Google Drive folder listing](https://developers.google.com/workspace/drive/api/guides/search-files),
[service account folder access](https://developers.google.com/workspace/guides/create-credentials),
[Cloudflare Worker Secrets](https://developers.cloudflare.com/workers/configuration/secrets/).

## Round 3 clarification for Muse (same v1.2 contract)

- Complete requires normal enumeration end (profile_exhausted for full,
  caught_up for incremental), complete enrichment, and a final file.
- Enumeration may be complete while enrichment is partial. Emit partial crawl
  status and the actual stop reason: login_required, captcha_required,
  access_blocked, rate_limited, error, or enrichment_incomplete. A normal end
  reason with unfinished enrichment is invalid for a final file.
- enriched_count equals the number of detail-level items. Failed enrichment
  IDs identify list-level items. The failed count may exceed the listed IDs
  only when the explicit truncation flag is true.
- Checkpoint sequence strictly increases across sessions for one crawl ID.
  A late or out-of-order checkpoint is rejected. A final file uses sequence
  zero and cannot be overwritten by a different final result.
- Drive listing starts at the stored modifiedTime inclusively; files with an
  equal timestamp are reconsidered and deduplicated by file ID/checksum.
  Pagination resumes from the saved page token. A failed file keeps the
  timestamp cursor unchanged for retry.
