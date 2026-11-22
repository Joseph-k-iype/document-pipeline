-- Apply in the host-selected schema/search_path. Contains bounded metadata and
-- artifact references only; artifact payloads belong in the artifact store.
CREATE TABLE IF NOT EXISTS ko_runs (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    state JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, run_id)
);

CREATE INDEX IF NOT EXISTS ko_runs_tenant_updated_idx
    ON ko_runs (tenant_id, updated_at);
