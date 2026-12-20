# Local identity and SSO

Support Desk uses OpenID Connect. The companion SLA Viewer is an independent
SAML 2.0 service provider with its own relying-party session and no ticket API
access. Both use the same Keycloak realm. The Node.js and TypeScript gateway
handles protocol flows and authorizes API requests before forwarding them to
Django. The original non-SSO Compose stack remains available for the baseline
ticket benchmark.

## Start

```sh
docker compose -p supportsso -f compose.yaml -f compose.sso.yml up -d --build
```

Open [Support Desk](http://localhost:18112/) and then [SLA Viewer](http://localhost:18113/).
Use the exact `localhost` origins. The imported development realm contains these
synthetic accounts:

| User | Fixture password | Support Desk permissions |
| --- | --- | --- |
| `agent` | `agent-local-only` | Read or create tickets |
| `supervisor` | `supervisor-local-only` | Read, create, assign or update tickets |

Only loopback ports are published. PostgreSQL persists the Keycloak realm and
identity sessions. Ticket data remains in MySQL. Django has no published port and
the SSO Caddy configuration exposes its API only through the gateway.
The SAML viewer can verify sign-in but cannot access the portal API.

## Protocol and session handling

- OIDC uses authorization code with PKCE, nonce and state. The gateway uses
  OpenID Client for discovery, token exchange and ID token verification.
  A realm-role mapper includes the two allowed roles in the ID token. The
  browser receives an HTTP-only application cookie.
- SAML requires signed responses and assertions, validates the audience and
  correlates the response with an unexpired request. The gateway uses Node-SAML
  and the signing certificates in the configured Keycloak realm's descriptor.
  Separate application cookies and session stores make an IdP session necessary
  to carry sign-in between the apps.
- The gateway checks roles on each API request. Writes and local sign-out require
  the exact Support Desk origin. Signing out clears the portal session. The
  Keycloak session and the separate viewer session can continue until they expire.
- This profile is for development. It uses HTTP and memory-backed gateway
  sessions on loopback. A gateway restart clears its local sessions. Users
  with a valid Keycloak session can acquire new application sessions. The
  benchmark deliberately restarts Keycloak with its PostgreSQL data intact.
  Fixture credentials and the development endpoints are intended for local use.

## Verification

Install Playwright and Chromium, then run from the repository root:

```sh
python -m pip install playwright==1.66.0
python -m playwright install chromium
python bench/sso.py --samples 30
docker compose -p supportsso -f compose.yaml -f compose.sso.yml down
```

The browser test verifies passwordless second-app sign-in in both directions,
separate application sessions, anonymous denial, agent read/create and denied
edits, supervisor edits, and write rejection when the browser origin is
missing. It force-stops Keycloak and restarts it without removing PostgreSQL.
The test discards both gateway cookies and verifies that each application
creates a new session from the recovered IdP session without re-entering
credentials.

The login p95 uses a fresh browser context for every observation. It measures
from submitting the Keycloak OIDC form through rendering the authenticated
Support Desk identity, including redirects and browser rendering. It is the
nearest-rank p95 of the collected observations. The recovery timer starts at
container restart invocation and ends after both apps finish fresh sign-ins.
Vitest covers the gateway's authorization rules and GitHub Actions repeats the
browser checks with fewer timing samples.
## Local results

| Scenario | Result |
| --- | --- |
| Browser OIDC login, 30 fresh contexts | **181.93 ms p95**, 138.34 ms median |
| Cross-app SSO | OIDC to SAML and SAML to OIDC succeeded without re-entering credentials |
| Permissions | Anonymous API requests returned 401; agent edits returned 403; supervisor edits saved; writes without the portal origin returned 403 |
| Session separation | The SAML app did not grant portal API access before the OIDC app acquired its own session |
| Keycloak restart | Both apps finished fresh sign-ins without another password in **8.774 s** |
| Gateway policy | Four Vitest tests passed |

Measured with Edge, Docker Desktop, Keycloak 26.6.4 and PostgreSQL-backed
Keycloak sessions. The login measurement is browser latency from form
submission to the rendered portal identity. It is separate from the earlier
k6 measurement of the ticket API. [Raw measurements](sso-results.json)
