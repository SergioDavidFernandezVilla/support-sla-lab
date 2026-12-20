import { beforeAll, describe, expect, test } from "vitest";

const api = "http://127.0.0.1:18115";
const issuer = "http://localhost:18114/realms/support-iam";

async function token(client: string): Promise<string> {
  const response = await fetch(issuer + "/protocol/openid-connect/token", {
    method: "POST",
    body: new URLSearchParams({
      grant_type: "client_credentials",
      client_id: client,
      client_secret: client + "-local-only",
    }),
    signal: AbortSignal.timeout(6000),
  });
  expect(response.status).toBe(200);
  return (await response.json()).access_token;
}

function call(path: string, credential?: string, method = "GET") {
  return fetch(api + "/iam/" + path, {
    method, headers: credential ? { authorization: "Bearer " + credential } : {},
    signal: AbortSignal.timeout(8000),
  });
}

interface Audit {
  id: string;
  occurred_at: string;
  actor: string;
  action: string;
  target: string;
  decision: string;
  reason: string;
}

async function audit(tenant: string, credential: string): Promise<Audit[]> {
  const response = await call("audit/" + tenant, credential);
  expect(response.status).toBe(200);
  return response.json();
}

describe.skipIf(process.env.IAM_TEST !== "1")("Support SLA IAM on real Keycloak and PostgreSQL", () => {
  let reader: string, north: string, south: string;
  beforeAll(async () => {
    [reader, north, south] = await Promise.all(["north-reader", "north-manager", "south-manager"].map(token));
    expect((await call("grants/north-reader", north, "PUT")).status).toBe(204);
  }, 20_000);

  test("rejects missing, wrong-audience and unmapped credentials", async () => {
    const [wrongAudience, unmapped] = await Promise.all(["other-audience", "unlisted-service"].map(token));
    expect((await call("cases/north-1")).status).toBe(401);
    expect((await call("cases/north-1", wrongAudience)).status).toBe(401);
    expect((await call("cases/north-1", unmapped)).status).toBe(403);
  });

  test("enforces least privilege and tenant boundaries", async () => {
    const response = await call("cases/north-1", reader);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ id: "north-1", summary: "North synthetic SLA case" });
    expect((await call("cases/south-1", reader)).status).toBe(403);
    expect((await call("audit/north", reader)).status).toBe(403);
    expect((await call("grants/north-reader", reader, "DELETE")).status).toBe(403);
    expect((await call("grants/north-reader", south, "DELETE")).status).toBe(403);
    expect((await call("grants/north-manager", north, "DELETE")).status).toBe(403);
    expect((await call("audit/south", north)).status).toBe(403);
    expect((await call("cases/south-1", south)).status).toBe(200);
  });

  test("revokes immediately, serializes retries, and records tenant-scoped audit events", async () => {
    const before = (await audit("north", north))[0]?.id ?? "0";
    const changes = 12;
    try {
      const replies = await Promise.all(Array.from({ length: changes }, () => call("grants/north-reader", north, "DELETE")));
      expect(replies.map(r => r.status)).toEqual(Array(changes).fill(204));
      expect((await call("cases/north-1", reader)).status).toBe(403);
      expect((await call("cases/north-1", await token("north-reader"))).status).toBe(403);
      expect((await call("cases/south-1", south)).status).toBe(200);
    } finally {
      expect((await call("grants/north-reader", north, "PUT")).status).toBe(204);
    }
    expect((await call("cases/north-1", reader)).status).toBe(200);

    const events = (await audit("north", north)).filter(row => BigInt(row.id) > BigInt(before));
    const attempts = events.filter(row => row.action === "revoke" && row.target === "north-reader");
    expect(attempts).toHaveLength(changes);
    expect(attempts.filter(row => row.reason === "changed")).toHaveLength(1);
    expect(attempts.filter(row => row.reason === "no_change")).toHaveLength(changes - 1);
    expect(events.filter(row => row.reason === "membership_revoked" && row.decision === "deny")).toHaveLength(2);
    expect(events).toEqual(expect.arrayContaining([
      expect.objectContaining({ actor: "north-manager", action: "restore", reason: "changed" }),
      expect.objectContaining({ actor: "north-reader", action: "read_case", decision: "allow" }),
    ]));
    expect(events.every(row => Number.isFinite(Date.parse(row.occurred_at)))).toBe(true);
    expect((await audit("south", south)).some(row => row.actor.startsWith("north-"))).toBe(false);
    expect(JSON.stringify(events)).not.toContain(reader);
    expect(JSON.stringify(events)).not.toContain("local-only");
    console.log(JSON.stringify({
      integration_tests: 3,
      concurrent_revoke_requests: changes,
      state_changes: 1,
      idempotent_retries: changes - 1,
      denied_after_revocation: ["issued token", "new token"],
      same_token_allowed_after_restore: true,
      tenant_scoped_audit: true,
    }));
  }, 25_000);
});
