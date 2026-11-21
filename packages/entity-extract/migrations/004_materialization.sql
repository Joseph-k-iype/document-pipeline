-- Explicit PostgreSQL protected write plans, abandonment decisions and namespace reservations.
-- No database or graph is provisioned, and no source payload enters audit telemetry.
CREATE TABLE IF NOT EXISTS entity_extract_write_plans (
  tenant VARCHAR(256) NOT NULL,
  id VARCHAR(256) NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (tenant, id)
);
CREATE TABLE IF NOT EXISTS entity_extract_write_plan_abandonments (
  tenant VARCHAR(256) NOT NULL,
  plan_id VARCHAR(256) NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (tenant, plan_id)
);
CREATE TABLE IF NOT EXISTS entity_extract_write_namespaces (
  tenant VARCHAR(256) NOT NULL,
  namespace VARCHAR(1024) NOT NULL,
  plan_id VARCHAR(256) NOT NULL,
  PRIMARY KEY (tenant, namespace)
);
