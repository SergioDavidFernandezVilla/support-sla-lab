# Support SLA Lab

A local support portal for opening, assigning and resolving incidents. Django
REST Framework and MySQL store tickets and their versioned history. Vue 3 and
TypeScript power the queue and edit view. A separate Django worker records
missed resolution deadlines.

## Enterprise SSO lab

Enable the [Keycloak SSO profile](docs/sso.md) to sign in to Support Desk via
OpenID Connect and to the companion viewer via SAML 2.0, using a shared IdP
session. A Node.js and TypeScript gateway enforces support roles. Vitest covers
the permission rules, and a browser test checks sign-in, permissions and
recovery.

## Local IAM lab

Use the [IAM lab](docs/iam.md) to verify tenant-scoped service credentials,
permission revocation, and PostgreSQL audit events with Keycloak,
Node.js, TypeScript, and Vitest.

## Private ticket messaging

The SSO portal includes a private GraphQL and WebSocket thread on each ticket.
See the [messaging and verification guide](docs/messaging.md) for local
deployment, delivery metrics, reconnect behavior and accessibility checks.

## Run locally

```sh
docker compose -p supportsla up -d --build --wait --wait-timeout 120
```

Open [Support Desk](http://127.0.0.1:18112/). Caddy serves the Vue bundle and
proxies requests to Django. MySQL and the application listener are internal to
the Compose network. The portal is a trusted, single-workspace lab with no
authentication or per-user access controls. Its default credentials are
development fixtures. Keep the listener on loopback.

## Behavior

- `POST /api/tickets` requires a UUID in the `Idempotency-Key` header. The
  first request returns 201. Repeating the same title and SLA returns 200 with
  the existing ticket. Reusing the UUID for a different payload returns 409.
  Ticket creation and its first audit event share one MySQL transaction.
- `PATCH /api/tickets/{id}` requires the version last read by the editor.
  Updates lock the ticket row, reject stale edits with a 409 and return the
  current ticket so the operator can review before retrying. Resolved tickets
  cannot be reopened.
- The SLA starts at creation and applies to resolution. If the deadline passes
  while the ticket is unresolved, the worker persists the breach and a history
  event together. An edit can record an already-passed deadline in its history
  snapshot before the worker sees it. The worker scans persisted due timestamps
  in bounded batches, and restart recovery requires no separate queue.
- The queue filters by status and paginates by ID. The latest 50 edit and SLA
  events are visible on each ticket.

## Verify locally

Run from the repository root with Docker Compose and Python 3.11 or newer:

```sh
docker compose -p supportsla exec -T api python -m django makemigrations --check --dry-run
python bench/run.py --runs 3 --iterations 600 --vus 20
docker compose -p supportsla down
```

The test uses synthetic tickets and leaves MySQL's project volume intact.
It sends 100 repeated create requests and 16 competing edits, then force-stops
the SLA worker while 50 new tickets miss their deadlines. After restarting the
worker it verifies one breach event per ticket and that the prior edit
survived. The recovery clock starts immediately before the worker restart and
ends when HTTP reads confirm all 50 breaches.

The k6 scenario creates a ticket, reads its detail and reads the open queue in
every iteration. It reports HTTP p95 by endpoint and combined. The example uses
closed-loop virtual users, with no think time. Tests cover a local MySQL
instance reached through Caddy and two Gunicorn workers. Latency excludes
browser rendering. GitHub Actions runs the same correctness checks with a
smaller load.
## Local results

The final run started with a fresh MySQL volume. The three k6 runs used 20
virtual users and 600 iterations each (5,400 total HTTP requests, zero HTTP
errors). Values below are medians of the three per-run p95s.

| Request group | HTTP p95 |
| --- | --- |
| Combined | 128.338 ms |
| Create ticket | 139.502 ms |
| Read ticket | 125.142 ms |
| Read queue | 100.166 ms |

- 100 concurrent identical submissions produced one HTTP 201, 99 HTTP 200
  replays, one ticket and one creation event. A different payload using the
  same key returned 409.
- Of 16 concurrent edits based on the same version, one committed and the other
  15 returned HTTP 409. The winning assignee and version remained stored.
- Restarting the stopped worker recovered 50/50 overdue SLA jobs in 0.669 s
  from the restart invocation to HTTP verification. Each had one breach event.

[Raw benchmark output](docs/results.json)
