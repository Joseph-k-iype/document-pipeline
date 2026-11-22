-- Explicit host migration; source constructors never execute DDL.
CREATE TABLE IF NOT EXISTS ks_records (
    tenant_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    payload JSONB NOT NULL,
    PRIMARY KEY (tenant_id, source_id, kind, key)
);
