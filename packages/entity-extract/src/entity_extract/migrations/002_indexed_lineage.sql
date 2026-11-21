-- Explicit PostgreSQL metadata schema version 2. Apply after 001_metadata.sql.
-- Then run PostgresMetadataStore.initialize() to backfill field references from
-- existing immutable snapshots. Replay old bundles for previously unretained edges.
CREATE TABLE IF NOT EXISTS entity_extract_metadata_links (
  tenant VARCHAR(256) NOT NULL,
  parent VARCHAR(512) NOT NULL,
  child VARCHAR(512) NOT NULL,
  PRIMARY KEY (tenant, parent, child)
);
CREATE INDEX IF NOT EXISTS ix_entity_extract_metadata_links_child
  ON entity_extract_metadata_links (tenant, child);
CREATE INDEX IF NOT EXISTS ix_entity_extract_metadata_type_id
  ON entity_extract_metadata (tenant, record_type, id);
