-- Explicit PostgreSQL accepted-window schema. No DDL occurs on client construction.
CREATE TABLE IF NOT EXISTS entity_extract_windows (
  tenant VARCHAR(256) NOT NULL,
  key VARCHAR(512) NOT NULL,
  fingerprint VARCHAR(64) NOT NULL,
  payload_sha256 VARCHAR(64) NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (tenant, key)
);
