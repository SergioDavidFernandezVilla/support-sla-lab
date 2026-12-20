# Local IAM lab

This optional Support SLA component uses the existing Keycloak server with a
dedicated realm for machine identities. A Node.js/TypeScript API protects
synthetic SLA cases and stores tenant memberships and audit events in a
separate PostgreSQL database. The portal and SAML viewer keep their existing
realm and session behavior.

## Policy and audit

- Confidential test clients request OIDC access tokens with the client
  credentials grant. The API introspects each token and validates its
  issuer, audience and client identity. The database supplies the role and
  tenant for each known client.
- Readers can see their tenant's cases. Managers can also read the newest 100
  events in their own tenant and revoke or restore that tenant's readers.
  Unknown clients and cross-tenant operations are denied.
- Revocation disables the application membership for both previously issued
  and newly issued tokens. Restoration re-enables that membership. This
  does not invalidate the token in Keycloak or end a portal session.
- A locked transaction orders decisions and commits the membership change
  and its audit record together. Audit rows for enrolled clients contain
  time, tenant, actor, action, target and reason. They contain no token or
  secret. The API database role can append and read audit rows, and has no
  update, delete or truncate rights on them. An infrastructure failure
  rejects the request without granting access.

## Run and verify

Use a dedicated Compose project. The published ports bind to loopback. All
identities, passwords and cases are synthetic local fixtures.

```sh
docker compose -p supportiam -f compose.yaml -f compose.sso.yml -f compose.iam.yml up -d --build --wait iam
npm ci --prefix sso/gateway
IAM_TEST=1 npm --prefix sso/gateway run test -- src/iam.test.ts
docker compose -p supportiam -f compose.yaml -f compose.sso.yml -f compose.iam.yml down
```

In PowerShell, set `$env:IAM_TEST = '1'` before running the test command.
Vitest obtains real Keycloak tokens and sends HTTP requests to the API at
`http://127.0.0.1:18115`. The main routes are
`GET /iam/cases/:id`, `GET /iam/audit/:tenant`, and
`DELETE` or `PUT /iam/grants/:id` to revoke or restore a reader.

The [recorded local run](iam-results.json) tested tenant isolation and least
privilege, parallel revocation retries, restoration and audit scope. This
lab uses Docker locally and requires no cloud services.
