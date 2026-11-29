# Creator Reup private Drive acceptance

This procedure uses the existing Creator Reup Drive connector. It does not
publish a social post or change Market Intelligence.

## One-time setup

1. In Google Drive, create a private Creator_Crawler folder for Muse JSON.
   Configure its folder ID in the Reup tab. The input connector reads only
   this folder in application code.
2. Use one Google OAuth Desktop client with Drive API enabled. Set
   GOOGLE_DRIVE_OAUTH_CLIENT_ID and GOOGLE_DRIVE_OAUTH_CLIENT_SECRET in the
   local environment. Reuse this client for Creator input and Reup output;
   the application requests distinct read-only and drive.file grants and
   stores each refresh token in Windows Credential Manager.
3. Connect both Drive grants in the Reup tab. The output connector creates
   the private App_Video_Reup folder on first upload. Record its folder ID
   from the Reup Drive status.
4. For future laptop-independent publishing, grant only that output folder
   read access to the dedicated Cloudflare service account. Keep its
   credential in Worker Secrets when Phase 2B is approved. Do not make files
   public or copy a laptop refresh token to Cloudflare.

The 2026-11-29 configuration audit found no Creator Drive OAuth client values
in the installed or feature checkout environment, no stored input/output
Drive grants, and no configured input folder environment value. Live Drive
acceptance is pending these settings and a licensed sample.

## Live upload smoke test

Use a real complete Schema v1.2 JSON from Muse, a matching already rendered
MP4, a JPEG cover, and a separate rights evidence file. The script keeps its
registry under an isolated work directory. A dry run only validates inputs.
The execute flag uploads private final.mp4, cover.jpg, and metadata.json,
verifies Drive metadata and checksums, and records their Drive file IDs.

    python tests/creator_drive_live_acceptance.py \
      --creator-json path/to/creator_crawl_full.json \
      --video-id SOURCE_VIDEO_ID \
      --mp4 path/to/licensed_final.mp4 \
      --cover path/to/cover.jpg \
      --rights-evidence path/to/permission.txt \
      --work-dir path/to/isolated_acceptance

After a person reviews the separate rights evidence, rerun with
--rights-reviewed --execute. The script marks rights approved only inside
that isolated test registry. It reuses a completed test job on upload retry.
Do not use the test registry for production publishing.

This smoke test starts with a pre-rendered MP4; it does not prove the
download, Gemini, OmniVoice, FFmpeg render, or automated cover stages.
The existing mocked production tests cover queue and upload behavior.
A full live JSON-to-render acceptance still needs a permitted source video,
working local pipeline dependencies, and configured Drive access.
