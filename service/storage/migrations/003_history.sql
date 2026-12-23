-- Read-only purchase history. One import is one transaction, so a dataset is either
-- absent or complete. There is no "loading" state for a reader to observe.
CREATE TABLE ps.history_datasets (
    tenant_id text NOT NULL CHECK (tenant_id IN ('A', 'B')),
    dataset_id text COLLATE "C" NOT NULL CHECK (dataset_id ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    version uuid NOT NULL UNIQUE,
    source_kind text NOT NULL CHECK (source_kind IN ('synthetic', 'public-log', 'custom')),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    rules_version text NOT NULL,
    events bigint NOT NULL CHECK (events >= 0),
    cases bigint NOT NULL CHECK (cases >= 0),
    counts jsonb NOT NULL,
    paid_first bigint NOT NULL CHECK (paid_first >= 0),
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, dataset_id)
);

-- case_no is the position of the item in the source log. Original order numbers,
-- vendors and user names never reach the database. paid_after_us is set
-- only when an early invoice was cleared before its goods receipt was recorded,
-- and counts from the invoice. Both are exact integers, because a rounded
-- number of hours would move cases across a threshold.
CREATE TABLE ps.history_cases (
    tenant_id text NOT NULL,
    dataset_id text COLLATE "C" NOT NULL,
    case_no integer NOT NULL CHECK (case_no > 0),
    state text NOT NULL CHECK (state IN ('PASS', 'BLOCK', 'REVIEW', 'EXCLUDED')),
    reason text NOT NULL,
    category text NOT NULL,
    gap_us bigint CHECK (gap_us > 0),
    paid_after_us bigint,
    timeline jsonb NOT NULL CHECK (jsonb_typeof(timeline) = 'array'),
    PRIMARY KEY (tenant_id, dataset_id, case_no),
    FOREIGN KEY (tenant_id, dataset_id) REFERENCES ps.history_datasets
        DEFERRABLE INITIALLY DEFERRED,
    CHECK ((state = 'BLOCK') = (gap_us IS NOT NULL)),
    CHECK (paid_after_us IS NULL OR (gap_us IS NOT NULL AND paid_after_us < gap_us))
);
CREATE INDEX history_gap ON ps.history_cases (tenant_id, dataset_id, gap_us DESC, case_no)
    WHERE gap_us IS NOT NULL;
CREATE INDEX history_paid_first ON ps.history_cases (tenant_id, dataset_id, gap_us DESC, case_no)
    WHERE paid_after_us IS NOT NULL;

ALTER TABLE ps.history_datasets ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.history_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.history_datasets FORCE ROW LEVEL SECURITY;
ALTER TABLE ps.history_cases FORCE ROW LEVEL SECURITY;
CREATE POLICY maintenance ON ps.history_datasets TO ps_migrate USING (true);
CREATE POLICY maintenance ON ps.history_cases TO ps_migrate USING (true);
CREATE POLICY tenant ON ps.history_datasets TO ps_api, ps_import
    USING (tenant_id = current_setting('ps.tenant', true))
    WITH CHECK (tenant_id = current_setting('ps.tenant', true));
CREATE POLICY tenant ON ps.history_cases TO ps_api, ps_import
    USING (tenant_id = current_setting('ps.tenant', true))
    WITH CHECK (tenant_id = current_setting('ps.tenant', true));

-- The importer can add history and nothing else. It cannot edit or delete a
-- published dataset and has no access to runs, decisions or the audit log.
GRANT USAGE ON SCHEMA ps TO ps_import;
GRANT SELECT, INSERT ON ps.history_datasets, ps.history_cases TO ps_import;
GRANT SELECT ON ps.history_datasets, ps.history_cases TO ps_api;
