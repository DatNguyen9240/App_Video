# Multi-device Cloudflare onboarding

App_Video keeps using the existing Bearer-authenticated Worker API. The
legacy `APP_VIDEO_API_TOKEN` remains accepted for existing installations and
administrator access. Member credentials use the same `Authorization: Bearer`
header, are checked against a D1 registry, and can be revoked individually.
The Worker stores only a SHA-256 hash of each high-entropy member token.

The local app keeps two credential roles separate:

- Market sync uses the per-device credential in Windows Credential Manager,
  then the legacy `CLOUDFLARE_APP_TOKEN` / `APP_VIDEO_API_TOKEN` configuration
  as a backward-compatible fallback.
- Listing, issuing, and revoking member credentials uses only the legacy
  administrator token saved separately in Windows Credential Manager, or the
  `APP_VIDEO_API_TOKEN` process variable / local `.env` as fallback. It never falls back to the device credential or
  `CLOUDFLARE_APP_TOKEN`, because those can be member-scoped.

## Before onboarding members

1. Review and deploy `cloudflare-worker/worker.v2.js` using the existing
   Worker release process.
2. Apply `cloudflare-worker/migrations/0006_app_member_credentials.sql` to
   the configured D1 database before issuing member credentials.
3. Keep the legacy `APP_VIDEO_API_TOKEN` restricted to administrators. It
   remains a backward-compatible administrator credential and can still
   access the existing API.

No Worker deployment or D1 migration is performed by this code change.

## Issue and configure a member credential

1. On the administrator's connected App_Video, open Market Intelligence and
   select **Credential thành viên**. Enter the legacy admin token in the
   password field and select **Kiểm tra rồi lưu / cập nhật**. App_Video checks
   administrator access with the existing Worker before saving it in a separate
   Windows Credential Manager entry. The UI only reads configuration status;
   it never returns a stored token. **Xóa token đã lưu** removes this local
   entry and leaves any existing `.env` configuration intact.
2. App_Video calls the existing Worker with `APP_VIDEO_API_TOKEN` as the
   administrator Bearer credential. Enter the member ID and optional label,
   select only the permissions the member needs, then create a credential.
   New credentials default to `market_read` only; grant `remote_control`,
   `market_write`, or Reup scopes separately when needed. The plaintext token
   is returned once and is not saved by the Worker.
3. Deliver it through the team's approved password manager or other secure
   credential channel. Do not put it in source code, GitHub, chat logs, or
   shared `.env` files.
4. On the member's Windows account, open **Thiết lập kết nối**, keep the
   default Worker URL unless the administrator supplied another URL, enter
   the individual credential, and select **Kiểm tra rồi lưu an toàn**.
5. App_Video checks the Worker before saving the credential in that Windows
   user's Credential Manager. It then starts the existing Market Intelligence
   sync; local SQLite history and the existing sync cursor are retained.

## Revoke a member credential

An administrator using the legacy root token opens **Credential thành viên**
and selects **Thu hồi** for the matching member. The Worker marks the D1
credential revoked; subsequent requests using that token are rejected. The
user can also remove the local copy from Windows Credential Manager, but that
local action alone does not revoke the Worker credential.

The legacy root token must not be distributed to members: it remains valid
for backward compatibility and has administrator access. Migrate existing
shared installations to unique member credentials before rotating or removing
the root secret from the Worker.
