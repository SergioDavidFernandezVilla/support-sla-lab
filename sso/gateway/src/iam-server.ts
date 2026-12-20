import express, { type Request, type Response } from "express";
import pg, { type PoolClient } from "pg";

function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error("Missing configuration: " + name);
  return value;
}

const issuer = required("IAM_ISSUER");
const keycloak = required("IAM_KEYCLOAK");
const secret = required("IAM_INTROSPECTION_SECRET");
const pool = new pg.Pool({
  connectionString: required("IAM_DATABASE_URL"),
  connectionTimeoutMillis: 2500,
  statement_timeout: 4000,
});
pool.on("error", () => console.error("IAM database connection unavailable"));

interface Principal {
  client_id: string;
  tenant: string;
  role: "reader" | "manager";
  revoked: boolean;
}

interface Claims {
  active?: boolean;
  iss?: string;
  aud?: string | string[];
  azp?: string;
  client_id?: string;
  typ?: string;
}

async function authenticate(header: string | undefined): Promise<string | undefined> {
  const token = /^Bearer ([A-Za-z0-9._~-]{1,8192})$/i.exec(header ?? "")?.[1];
  if (!token) return;
  const response = await fetch(keycloak + "/protocol/openid-connect/token/introspect", {
    method: "POST",
    headers: { authorization: "Basic " + Buffer.from("iam-api:" + secret).toString("base64") },
    body: new URLSearchParams({ token, token_type_hint: "access_token" }),
    signal: AbortSignal.timeout(3000),
    redirect: "error",
  });
  if (!response.ok) throw new Error("Identity provider unavailable");
  const claims = await response.json() as Claims;
  const audience = typeof claims.aud === "string" ? [claims.aud] : claims.aud;
  if (claims.active !== true || claims.iss !== issuer || claims.typ !== "Bearer"
      || !Array.isArray(audience) || !audience.includes("iam-api")
      || typeof claims.client_id !== "string" || claims.azp !== claims.client_id) return;
  return claims.client_id;
}

interface Outcome {
  status: number;
  reason: string;
  body?: unknown;
}

type Operation = (db: PoolClient, actor: Principal, id: string, target: Principal | undefined) => Promise<Outcome>;
const deny = (reason: string): Outcome => ({ status: 403, reason });

function permission(action: string, key: string, perform: Operation, lockTarget = false) {
  return async (req: Request, res: Response) => {
    const id = req.params[key];
    if (typeof id !== "string" || !/^[a-z0-9-]{1,64}$/.test(id)) {
      res.status(400).json({ error: "invalid_resource" });
      return;
    }
    const subject = await authenticate(req.get("Authorization"));
    if (!subject) { res.set("WWW-Authenticate", "Bearer").sendStatus(401); return; }

    const db = await pool.connect();
    let result: Outcome;
    try {
      await db.query("BEGIN");
      // Lock both principals in a stable order so reads and revocations have a defined ordering.
      const principals = await db.query<Principal>(
        "SELECT client_id, tenant, role, revoked FROM iam_principals WHERE client_id = ANY($1) ORDER BY client_id FOR UPDATE",
        [lockTarget ? [subject, id] : [subject]],
      );
      const actor = principals.rows.find(row => row.client_id === subject);
      if (!actor) {
        result = deny("no_membership");
      } else {
        result = actor.revoked ? deny("membership_revoked")
          : await perform(db, actor, id, principals.rows.find(row => row.client_id === id));
        await db.query(
          "INSERT INTO iam_audit (tenant, actor, action, target, decision, reason) VALUES ($1,$2,$3,$4,$5,$6)",
          [actor.tenant, actor.client_id, action, id, result.status < 400 ? "allow" : "deny", result.reason],
        );
      }
      await db.query("COMMIT");
    } catch (error) {
      await db.query("ROLLBACK").catch(() => {});
      throw error;
    } finally {
      db.release();
    }

    if (result.status === 204) res.sendStatus(204);
    else res.status(result.status).json(result.body ?? { error: "forbidden" });
  };
}

const app = express();
app.disable("x-powered-by");
app.use((_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });
app.get("/health", async (_req, res) => {
  await pool.query("SELECT 1");
  const response = await fetch(keycloak + "/.well-known/openid-configuration", {
    signal: AbortSignal.timeout(2000), redirect: "error",
  });
  res.sendStatus(response.ok ? 200 : 503);
});
app.get("/iam/cases/:id", permission("read_case", "id", async (db, actor, id) => {
  const row = (await db.query("SELECT id, summary FROM iam_cases WHERE id=$1 AND tenant=$2", [id, actor.tenant])).rows[0];
  return row ? { status: 200, reason: "in_scope", body: row } : deny("case_out_of_scope");
}));
app.get("/iam/audit/:tenant", permission("read_audit", "tenant", async (db, actor, tenant) => {
  if (actor.role !== "manager" || actor.tenant !== tenant) return deny("audit_out_of_scope");
  const { rows } = await db.query(
    "SELECT id::text, occurred_at, actor, action, target, decision, reason FROM iam_audit WHERE tenant=$1 ORDER BY iam_audit.id DESC LIMIT 100",
    [tenant],
  );
  return { status: 200, reason: "in_scope", body: rows };
}));

function setRevoked(revoked: boolean): Operation {
  return async (db, actor, _id, target) => {
    if (actor.role !== "manager" || !target || target.role !== "reader" || target.tenant !== actor.tenant) {
      return deny("grant_out_of_scope");
    }
    if (target.revoked === revoked) return { status: 204, reason: "no_change" };
    await db.query("UPDATE iam_principals SET revoked=$1 WHERE client_id=$2", [revoked, target.client_id]);
    return { status: 204, reason: "changed" };
  };
}
app.delete("/iam/grants/:id", permission("revoke", "id", setRevoked(true), true));
app.put("/iam/grants/:id", permission("restore", "id", setRevoked(false), true));
app.use((error: unknown, _req: Request, res: Response, _next: express.NextFunction) => {
  console.error("IAM request failed", error instanceof Error ? error.name : "unknown");
  res.status(503).json({ error: "service_unavailable" });
});

app.listen(3100, () => console.log("Support SLA IAM lab listening on 3100"));
