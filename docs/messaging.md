# Private realtime ticket messages

The Node.js and TypeScript gateway serves a GraphQL history query and send
mutation over HTTP. It delivers messages through a GraphQL subscription over
WebSockets. Vue renders the thread inside the ticket detail. MySQL stores the
messages so reconnecting clients can request everything after their last
rendered message ID.

## Run locally

From the repository root, start the SSO configuration under a separate Compose
project. A fresh identity volume includes the owner, supervisor and observer
development accounts required by the integration test.

```sh
docker compose -p supportsrt -f compose.yaml -f compose.sso.yml up -d --build --wait --wait-timeout 120
npm ci --prefix web
python -m pip install playwright==1.66.0
python -m playwright install chromium
python bench/messaging.py --samples 40
docker compose -p supportsrt -f compose.yaml -f compose.sso.yml down
```

Open [Support Desk](http://localhost:18112/) using the SSO configuration.
Development credentials are documented in [the SSO guide](sso.md). The
synthetic `observer` uses the development password `observer-local-only`.
Runtime services bind to loopback or remain inside the Compose network.

## Delivery and permissions

A supervisor can access any thread. An agent can access a thread if their
Keycloak subject owns the ticket or their username is the current assignee.
An older ticket without an owner is still available to its assignee and
supervisors. A retry of a legacy ticket creation does not assign it an owner. The gateway uses the existing portal session, checks the origin
on both transports, and passes an identity to a Django route reachable only
inside the lab network. Django evaluates the ticket permissions on every read
and on each write. Removing an agent's assignment can revoke a live thread.

The message request UUID is unique per ticket and sender. Repeating a request
with the same body returns the same message. Reusing the UUID with different
content fails. MySQL serializes inserts within a thread so a committed older
message cannot appear after the cursor advances. The subscriber polls the
durable log in batches and the browser reconnects using its last rendered
cursor, then ignores replayed IDs. This polling design is intended for the
local lab.

## What the tests measure

- Browser delivery p95 from before the HTTP mutation to the receiving user's
  message becoming visible over WebSockets. Samples are sequential and
  include the local browser test driver.
- A forced WebSocket disconnect while five messages are committed. The
  recovery timer starts when the connection is allowed again and ends when
  the last pending message appears. The test verifies order and uniqueness.
- Twenty identical concurrent mutations, conflicting content under that same
  key, denied history/send/subscribe for an unrelated agent, and access grant
  and revocation via assignment.
- Keyboard-only navigation and sending, focus, live-log semantics, and
  automated axe checks for the message section against WCAG 2.0/2.1 A/AA
  rules. The result is scoped to the exercised thread state.
## Recorded local results

| Scenario | Result |
| --- | --- |
| End-to-end visible delivery in 40 sequential samples | **235.34 ms p95** and **124.34 ms median** |
| Reconnection after WebSocket cut | **5/5** pending messages displayed in **0.331 s** from allowing reconnection, in order and without duplicate rendering |
| Duplicate mutations | 20 simultaneous identical sends produced one stored message; reuse with different content was rejected |
| Authorization | Unrelated agent denied history, send and subscribe; assignment granted access; moving the assignment revoked the live thread |
| Accessibility | Keyboard composer, focus and live-log semantics passed; **zero automated axe violations** in the tested message section |

This run used Docker Desktop, Microsoft Edge, Keycloak and MySQL on the same
host. The timings include the Playwright driver. [Raw measurements](messaging-results.json)
