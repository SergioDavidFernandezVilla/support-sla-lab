CREATE ROLE iam_runtime LOGIN PASSWORD 'iam-runtime-local';
CREATE TABLE iam_principals (
  client_id text PRIMARY KEY,
  tenant text NOT NULL,
  role text NOT NULL CHECK (role IN ('reader', 'manager')),
  revoked boolean NOT NULL DEFAULT false
);
INSERT INTO iam_principals (client_id, tenant, role) VALUES
  ('north-reader', 'north', 'reader'),
  ('north-manager', 'north', 'manager'),
  ('south-manager', 'south', 'manager');
CREATE TABLE iam_cases (
  id text PRIMARY KEY,
  tenant text NOT NULL,
  summary text NOT NULL
);
INSERT INTO iam_cases VALUES
  ('north-1', 'north', 'North synthetic SLA case'),
  ('south-1', 'south', 'South synthetic SLA case');
CREATE TABLE iam_audit (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  tenant text NOT NULL,
  actor text NOT NULL,
  action text NOT NULL,
  target text NOT NULL,
  decision text NOT NULL CHECK (decision IN ('allow', 'deny')),
  reason text NOT NULL
);
CREATE INDEX iam_audit_tenant_id ON iam_audit (tenant, id DESC);
GRANT SELECT ON iam_principals, iam_cases, iam_audit TO iam_runtime;
GRANT UPDATE (revoked) ON iam_principals TO iam_runtime;
GRANT INSERT (tenant, actor, action, target, decision, reason) ON iam_audit TO iam_runtime;
