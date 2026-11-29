import assert from "node:assert/strict";
import crypto from "node:crypto";

import worker from "../cloudflare-worker/worker.v2.js";

const memberToken = "avc_test-member-token";
const memberHash = crypto.createHash("sha256").update(memberToken).digest("hex");

class CredentialD1 {
  constructor() {
    this.credential = {
      id: "credential-1",
      member_id: "member-1",
      scopes_json: JSON.stringify(["reup_read"]),
      token_hash: memberHash,
      revoked_at: null,
    };
  }

  prepare(sql) {
    const db = this;
    return {
      args: [],
      bind(...args) {
        this.args = args;
        return this;
      },
      async first() {
        if (sql.includes("FROM app_member_credentials")) {
          return db.credential?.token_hash === this.args[0] && !db.credential.revoked_at
            ? db.credential
            : null;
        }
        return null;
      },
      async all() {
        return { results: [] };
      },
    };
  }
}

const env = { DB: new CredentialD1(), APP_VIDEO_API_TOKEN: "legacy-admin-token" };

async function call(path, token) {
  return worker.fetch(new Request(`https://example.workers.dev${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  }), env);
}

const marketDenied = await call("/api/app/market/files", memberToken);
assert.equal(marketDenied.status, 403, "reup_read must not authorize Market Drive access");
assert.equal((await marketDenied.json()).required_scope, "market_read");

const memberAdminDenied = await call("/api/app/member-credentials", memberToken);
assert.equal(memberAdminDenied.status, 403, "member credentials cannot enumerate or administer other members");

env.DB.credential.revoked_at = "2026-11-30T00:00:00.000Z";
const revoked = await call("/api/app/market/files", memberToken);
assert.equal(revoked.status, 401, "revoked member credentials must stop authenticating");

const legacyAdmin = await call("/api/app/member-credentials", env.APP_VIDEO_API_TOKEN);
assert.equal(legacyAdmin.status, 200, "legacy administrator authentication remains compatible");
assert.deepEqual((await legacyAdmin.json()).credentials, []);

console.log("Worker member credential scope, revocation, and legacy-admin checks passed.");
