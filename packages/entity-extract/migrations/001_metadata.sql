-- Explicit PostgreSQL schema version 1. Run in an existing, authorized database/schema.
-- Equivalent to PostgresMetadataStore.initialize(); no database is provisioned by the SDK.
CREATE TABLE IF NOT EXISTS entity_extract_metadata (
  tenant VARCHAR(256) NOT NULL, id VARCHAR(512) NOT NULL,
  logical_id VARCHAR(512) NOT NULL, revision INTEGER NOT NULL,
  record_type VARCHAR(64) NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY (tenant, id), UNIQUE (tenant, logical_id, revision)
);
CREATE TABLE IF NOT EXISTS entity_extract_metadata_heads (
  tenant VARCHAR(256) NOT NULL, logical_id VARCHAR(512) NOT NULL,
  revision INTEGER NOT NULL, PRIMARY KEY (tenant, logical_id)
);
