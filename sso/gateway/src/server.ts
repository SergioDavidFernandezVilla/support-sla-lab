import { createServer } from "node:http";
import { mountMessaging, type Principal } from "./messaging.js";
import { randomBytes } from "node:crypto";
import express, { type Request, type Response } from "express";
import session, { type Session } from "express-session";
import * as oidc from "openid-client";
import { SAML, ValidateInResponseTo } from "@node-saml/node-saml";
import { DOMParser } from "@xmldom/xmldom";
import { allowed, roles } from "./policy.js";

const portal = process.env.PORTAL_ORIGIN ?? "http://localhost:18112";
const viewer = process.env.VIEWER_ORIGIN ?? "http://localhost:18113";
const issuer = new URL(process.env.ISSUER ?? "http://localhost:18114/realms/support-sla");
const identity = new URL(process.env.KEYCLOAK_INTERNAL ?? "http://keycloak:8080");
const api = new URL(process.env.API_ORIGIN ?? "http://api:8000");
const acs = viewer + "/saml/acs";
const entity = viewer + "/saml/metadata";
const ttl = 30 * 60 * 1000;

declare module "express-session" {
  interface SessionData {
    oidcRequest?: { state: string; nonce: string; verifier: string; created: number };
    samlRequest?: { relay: string; created: number };
    principal?: Principal;
  }
}

function sessions(name: string, path: string) {
  return session({
    name, secret: randomBytes(32).toString("hex"), resave: false, saveUninitialized: false,
    cookie: { path, httpOnly: true, sameSite: "lax", maxAge: ttl },
  });
}
const portalSession = sessions("support_oidc", "/");
const viewerSession = sessions("support_saml", "/saml");
const fresh = (created: number) => Date.now() - created < 5 * 60_000;

function persist(current: Session) {
  return new Promise<void>((resolve, reject) => current.save(error => error ? reject(error) : resolve()));
}
function rotate(req: Request) {
  return new Promise<void>((resolve, reject) => req.session.regenerate(error => error ? reject(error) : resolve()));
}

let config: Promise<oidc.Configuration> | undefined;
const configuredFetch: typeof fetch = (resource, init) => {
  const url = new URL(resource instanceof globalThis.Request ? resource.url : resource.toString());
  if (url.origin !== issuer.origin) throw new Error("Unexpected identity endpoint");
  return fetch(new URL(url.pathname + url.search, identity), { ...init, redirect: "error" });
};
function oidcConfig() {
  config ??= oidc.discovery(issuer, "support-portal", undefined, oidc.None(), {
    execute: [oidc.allowInsecureRequests, oidc.enableNonRepudiationChecks], [oidc.customFetch]: configuredFetch,
  }).catch((error: unknown) => {
    config = undefined;
    throw error;
  });
  return config;
}

let samlClient: Promise<SAML> | undefined;
async function discoverSaml() {
  const response = await configuredFetch(new URL(issuer.href + "/protocol/saml/descriptor"), {
    signal: AbortSignal.timeout(5000),
  });
  if (!response.ok) throw new Error("SAML descriptor could not be loaded");
  const metadata = new DOMParser().parseFromString(await response.text(), "application/xml");
  const root = metadata.documentElement;
  if (root?.localName !== "EntityDescriptor" || root.getAttribute("entityID") !== issuer.href) {
    throw new Error("Unexpected SAML identity provider");
  }
  const descriptors = root.getElementsByTagNameNS("urn:oasis:names:tc:SAML:2.0:metadata", "KeyDescriptor");
  const certificates: string[] = [];
  for (let index = 0; index < descriptors.length; index++) {
    const descriptor = descriptors.item(index);
    if (!descriptor || (descriptor.getAttribute("use") && descriptor.getAttribute("use") !== "signing")) continue;
    const certificate = descriptor.getElementsByTagNameNS("http://www.w3.org/2000/09/xmldsig#", "X509Certificate")
      .item(0)?.textContent?.replace(/\s/g, "");
    if (certificate) certificates.push(certificate);
  }
  if (!certificates.length) throw new Error("No signing certificate in Keycloak metadata");
  return new SAML({
    callbackUrl: acs, issuer: entity, audience: entity, idpIssuer: issuer.href,
    entryPoint: issuer.href + "/protocol/saml", idpCert: certificates,
    wantAssertionsSigned: true, wantAuthnResponseSigned: true,
    validateInResponseTo: ValidateInResponseTo.always,
    requestIdExpirationPeriodMs: 5 * 60_000, maxAssertionAgeMs: 5 * 60_000,
  });
}
function saml() {
  samlClient ??= discoverSaml().catch((error: unknown) => {
    samlClient = undefined;
    throw error;
  });
  return samlClient;
}

const app = express();
app.disable("x-powered-by");
function escapeHtml(text: string) {
  return text.replace(/[&<>"']/g, value => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[value]!);
}
function page(res: Response, title: string, body: string) {
  res.type("html").send('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>'
    + title + '</title><main><h1>' + title + '</h1>' + body + '</main></html>');
}

app.use("/auth", portalSession, (_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });
app.get("/auth/check", (req, res) => {
  if (req.session.principal) res.sendStatus(204);
  else res.redirect("/auth/login");
});
app.get("/auth/login", async (req, res) => {
  const client = await oidcConfig();
  const verifier = oidc.randomPKCECodeVerifier();
  const state = oidc.randomState();
  const nonce = oidc.randomNonce();
  const challenge = await oidc.calculatePKCECodeChallenge(verifier);
  req.session.oidcRequest = { state, nonce, verifier, created: Date.now() };
  await persist(req.session);
  res.redirect(oidc.buildAuthorizationUrl(client, {
    redirect_uri: portal + "/auth/callback", scope: "openid profile",
    code_challenge: challenge, code_challenge_method: "S256", state, nonce,
  }).href);
});
app.get("/auth/callback", async (req, res) => {
  const pending = req.session.oidcRequest;
  if (!pending || !fresh(pending.created)) { res.status(400).send("Login session expired."); return; }
  delete req.session.oidcRequest;
  await persist(req.session);
  const callback = new URL(portal + req.originalUrl);
  try {
    const tokens = await oidc.authorizationCodeGrant(await oidcConfig(), callback, {
      pkceCodeVerifier: pending.verifier, expectedState: pending.state, expectedNonce: pending.nonce,
    });
    const claims = tokens.claims();
    const membership = roles(claims?.roles);
    if (!claims || !membership.length) { res.status(403).send("A support role is required."); return; }
    await rotate(req);
    req.session.principal = { subject: claims.sub, name: String(claims.preferred_username ?? claims.sub), roles: membership };
    await persist(req.session);
    res.redirect("/");
  } catch (error) {
    console.warn("OIDC callback failed", error instanceof Error ? error.name : "unknown");
    res.status(400).send("OIDC login could not be verified.");
  }
});
app.get("/auth/session", (req, res) => {
  if (req.session.principal) res.json({ name: req.session.principal.name, roles: req.session.principal.roles });
  else res.sendStatus(401);
});
app.post("/auth/logout", (req, res) => {
  if (req.get("Origin") !== portal) { res.sendStatus(403); return; }
  req.session.destroy(error => {
    if (error) { res.sendStatus(503); return; }
    res.clearCookie("support_oidc", { path: "/" }).sendStatus(204);
  });
});
app.get("/auth/signed-out", (_req, res) => {
  page(res, "Signed out of Support Desk", '<p><a href="/auth/login">Sign in</a></p>');
});

app.use("/saml", viewerSession, (_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });
app.get("/saml/", (req, res) => {
  if (!req.session.principal) { res.redirect("/saml/login"); return; }
  page(res, "SLA Viewer", "<p>Signed in as " + escapeHtml(req.session.principal.name) + " via SAML.</p>");
});
app.get("/saml/metadata", async (_req, res) => {
  res.type("application/xml").send((await saml()).generateServiceProviderMetadata(null));
});
app.get("/saml/login", async (req, res) => {
  const relay = randomBytes(24).toString("hex");
  req.session.samlRequest = { relay, created: Date.now() };
  await persist(req.session);
  res.redirect(await (await saml()).getAuthorizeUrlAsync(relay, undefined, {}));
});
app.post("/saml/acs", express.urlencoded({ extended: false, limit: "48kb" }), async (req, res) => {
  const pending = req.session.samlRequest;
  const { RelayState, SAMLResponse } = req.body as { RelayState?: unknown; SAMLResponse?: unknown };
  if (!pending || !fresh(pending.created) || RelayState !== pending.relay || typeof SAMLResponse !== "string") {
    res.status(400).send("SAML login state was invalid."); return;
  }
  delete req.session.samlRequest;
  await persist(req.session);
  try {
    const result = await (await saml()).validatePostResponseAsync({ SAMLResponse });
    if (result.loggedOut || !result.profile?.nameID) { res.status(400).send("SAML sign-in was not accepted."); return; }
    await rotate(req);
    req.session.principal = { subject: result.profile.nameID, name: result.profile.nameID, roles: [] };
    await persist(req.session);
    res.redirect("/saml/");
  } catch (error) {
    console.warn("SAML callback failed", error instanceof Error ? error.message : "unknown");
    res.status(400).send("SAML login could not be verified.");
  }
});

app.use("/api", portalSession, express.json({ limit: "16kb" }), async (req, res) => {
  res.set("Cache-Control", "no-store");
  const principal = req.session.principal;
  if (!principal) { res.sendStatus(401); return; }
  if (!allowed(req.method, req.path, principal.roles)) { res.sendStatus(403); return; }
  if (req.method !== "GET" && req.get("Origin") !== portal) { res.sendStatus(403); return; }
  const headers: Record<string, string> = { Accept: "application/json" };
  const idempotency = req.get("Idempotency-Key");
  if (idempotency) headers["Idempotency-Key"] = idempotency;
  if (req.method === "POST") headers["X-Portal-Subject"] = principal.subject;
  if (req.method !== "GET") headers["Content-Type"] = "application/json";
  const response = await fetch(new URL(req.originalUrl, api), {
    method: req.method, headers, body: req.method === "GET" ? undefined : JSON.stringify(req.body ?? {}),
    redirect: "error", signal: AbortSignal.timeout(8000),
  });
  res.status(response.status).type(response.headers.get("Content-Type") ?? "application/json").send(await response.text());
});

const server = createServer(app);
mountMessaging(app, server, { portal, api, session: portalSession });

app.use((error: unknown, _req: Request, res: Response, _next: express.NextFunction) => {
  console.error("Gateway operation failed", error instanceof Error ? error.name : "unknown");
  res.status(503).json({ error: "The local identity service or support API is unavailable." });
});
server.listen(3000, "0.0.0.0");