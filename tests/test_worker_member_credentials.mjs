import assert from "node:assert/strict";
import crypto from "node:crypto";

import worker from "../cloudflare-worker/worker.v2.js";

const memberToken = "avc_test-member-token";
const memberHash = crypto.createHash("sha256").update(memberToken).digest("hex");
const legacyAdminToken = "legacy-admin-token";

class CredentialD1 {
  constructor() {
    this.credentials = new Map([["credential-1", {
      id: "credential-1",
      member_id: "member-1",
      scopes_json: JSON.stringify(["reup_read"]),
      token_hash: memberHash,
      revoked_at: null,
    }]]);
    this.writeCalls = 0;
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
          return [...db.credentials.values()].find((row) => row.token_hash === this.args[0] && !row.revoked_at) || null;
        }
        return null;
      },
      async all() {
        if (sql.includes("FROM app_member_credentials")) return { results: [...db.credentials.values()] };
        return { results: [] };
      },
      async run() {
        db.writeCalls += 1;
        if (sql.includes("INSERT INTO app_member_credentials")) {
          const [id, member_id, label, scopes_json, token_hash, created_at, created_by] = this.args;
          db.credentials.set(id, { id, member_id, label, scopes_json, token_hash, created_at, created_by, revoked_at: null });
          return { meta: { changes: 1 } };
        }
        if (sql.includes("UPDATE app_member_credentials SET revoked_at")) {
          const [revoked_at, id] = this.args;
          const row = db.credentials.get(id);
          if (!row || row.revoked_at) return { meta: { changes: 0 } };
          row.revoked_at = revoked_at;
          return { meta: { changes: 1 } };
        }
        return { meta: { changes: 0 } };
      },
    };
  }
}

const env = { DB: new CredentialD1(), APP_VIDEO_API_TOKEN: legacyAdminToken };

async function call(path, token, method = "GET", body = undefined) {
  return worker.fetch(new Request(`https://example.workers.dev${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  }), env);
}

const invalidDrivePath = "/api/app/market/files/not%20a%20drive%20id";
const reupOnlyRead = await call(invalidDrivePath, memberToken);
assert.equal(reupOnlyRead.status, 403, "reup_read must not authorize Market Drive access");
assert.equal((await reupOnlyRead.json()).required_scope, "market_read");

env.DB.credentials.get("credential-1").scopes_json = JSON.stringify(["remote_control"]);
const remoteOnlyRead = await call(invalidDrivePath, memberToken);
assert.equal(remoteOnlyRead.status, 403, "remote_control must not authorize Market Drive access");
assert.equal((await remoteOnlyRead.json()).required_scope, "market_read");

env.DB.credentials.get("credential-1").scopes_json = JSON.stringify([]);
const noScopeRead = await call(invalidDrivePath, memberToken);
assert.equal(noScopeRead.status, 403, "a token without scopes must not authorize Market Drive access");
assert.equal((await noScopeRead.json()).required_scope, "market_read");

env.DB.credentials.get("credential-1").scopes_json = JSON.stringify(["market_read"]);
const marketRead = await call(invalidDrivePath, memberToken);
assert.equal(marketRead.status, 400, "market_read must pass Worker authorization and reach the Market read route");
assert.equal((await marketRead.json()).error, "Invalid Drive file ID");

const marketWriteDenied = await call("/api/app/market/dedup/record", memberToken, "POST", { items: [] });
assert.equal(marketWriteDenied.status, 403, "market_read must not authorize Market writes");
assert.equal((await marketWriteDenied.json()).required_scope, "market_write");

const remoteClaimDenied = await call("/api/app/commands/claim", memberToken, "POST", {});
assert.equal(remoteClaimDenied.status, 403, "market_read must not authorize command claims");
assert.equal((await remoteClaimDenied.json()).required_scope, "remote_control");

const memberAdminDenied = await call("/api/app/member-credentials", memberToken);
assert.equal(memberAdminDenied.status, 403, "member credentials cannot enumerate or administer other members");
assert.equal((await call("/api/app/member-credentials", memberToken, "POST", { member_id: "attacker" })).status, 403);
assert.equal((await call("/api/app/member-credentials/credential-1/revoke", memberToken, "POST", {})).status, 403);
env.DB.credentials.get("credential-1").scopes_json = JSON.stringify(["app_full"]);
assert.equal((await call("/api/app/member-credentials", memberToken, "POST", { member_id: "attacker" })).status, 403, "app_full members still cannot issue credentials");
assert.equal((await call("/api/app/member-credentials/credential-1/revoke", memberToken, "POST", {})).status, 403, "app_full members still cannot revoke credentials");
assert.equal(env.DB.writeCalls, 0, "denied member operations must not write D1");

const issue = await call("/api/app/member-credentials", legacyAdminToken, "POST", {
  member_id: "member-2",
  label: "Market sync",
});
assert.equal(issue.status, 201, "legacy admin can issue member credentials");
const issued = await issue.json();
assert.deepEqual(issued.credential.scopes, ["market_read"], "omitted scopes default to Market read only");
assert.equal(issued.token_shown_once, true);
const issuedRow = env.DB.credentials.get(issued.credential.id);
assert.ok(issuedRow, "issued credential is stored");
assert.equal(issuedRow.token_hash, crypto.createHash("sha256").update(issued.token).digest("hex"));
assert.notEqual(issuedRow.token_hash, issued.token, "plaintext token is not stored in D1");

const issuedRead = await call(invalidDrivePath, issued.token);
assert.equal(issuedRead.status, 400, "new market_read member token reaches the Market read route");
const legacyMarketRead = await call(invalidDrivePath, legacyAdminToken);
assert.equal(legacyMarketRead.status, 400, "legacy admin remains compatible with Market reads");
env.DB.credentials.get(issued.credential.id).scopes_json = JSON.stringify(["market_read", "remote_control"]);
const combinedMarketRead = await call(invalidDrivePath, issued.token);
assert.equal(combinedMarketRead.status, 400, "market_read plus remote_control retains Market read access");
const combinedHeartbeat = await call("/api/app/heartbeat", issued.token, "POST", { app_status: "online" });
assert.equal(combinedHeartbeat.status, 200, "market_read plus remote_control retains heartbeat access");
const listed = await call("/api/app/member-credentials", legacyAdminToken);
assert.equal(listed.status, 200, "legacy admin retains credential administration");
assert.equal((await listed.json()).credentials.some((row) => row.token === issued.token), false, "listing never returns plaintext tokens");

const revoke = await call(`/api/app/member-credentials/${issued.credential.id}/revoke`, legacyAdminToken, "POST", {});
assert.equal(revoke.status, 200, "legacy admin can revoke a member credential");
const revoked = await call(invalidDrivePath, issued.token);
assert.equal(revoked.status, 401, "revoked member credentials must stop authenticating");

console.log("Worker member read/write scopes, one-time issuance, hashing, revocation, and legacy-admin checks passed.");
