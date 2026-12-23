-- Only the owner can mutate queue state. API inserts can only request a new run.
CREATE TABLE ps.runs (
    tenant_id text NOT NULL CHECK (tenant_id IN ('A', 'B')),
    run_id uuid NOT NULL,
    request_id uuid NOT NULL,
    idem_key text COLLATE "C" NOT NULL CHECK (idem_key ~ '^[!-~]{1,128}$'),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    command jsonb NOT NULL CHECK (jsonb_typeof(command) = 'object'),
    state text NOT NULL DEFAULT 'QUEUED'
        CHECK (state IN ('QUEUED','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED')),
    summary jsonb,
    failure_code text CHECK (failure_code IN
        ('SOURCE_CHANGED','INVALID_SOURCE','PROCESSING_ERROR','LEASE_EXPIRED')),
    PRIMARY KEY (tenant_id, run_id),
    UNIQUE (tenant_id, idem_key),
    CHECK ((state = 'SUCCEEDED') = (summary IS NOT NULL)),
    CHECK ((state = 'FAILED') = (failure_code IS NOT NULL))
);

-- available_at is the next pickup time, the current lease expiry, or NULL when closed.
CREATE TABLE ps.jobs (
    tenant_id text NOT NULL,
    run_id uuid NOT NULL,
    generation integer NOT NULL DEFAULT 0 CHECK (generation BETWEEN 0 AND 3),
    owner_id uuid,
    available_at timestamptz DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, run_id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES ps.runs,
    CHECK (owner_id IS NULL OR (generation > 0 AND available_at IS NOT NULL))
);
CREATE INDEX jobs_due ON ps.jobs (available_at, run_id) WHERE available_at IS NOT NULL;

CREATE TABLE ps.decisions (
    tenant_id text NOT NULL,
    run_id uuid NOT NULL,
    case_id text COLLATE "C" NOT NULL CHECK (case_id ~ '^[A-J]$'),
    body jsonb NOT NULL,
    PRIMARY KEY (tenant_id, run_id, case_id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES ps.runs,
    CHECK (body ?& ARRAY['case_id','state','reason','delta_hours','timeline']),
    CHECK (body->>'case_id' = case_id),
    CHECK (body->>'state' IN ('PASS','BLOCK','REVIEW','EXCLUDED')),
    CHECK (jsonb_array_length(body->'timeline') > 0)
);

CREATE TABLE ps.audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id text NOT NULL,
    run_id uuid NOT NULL,
    event text NOT NULL CHECK (event IN
        ('RUN_CREATED','JOB_CLAIMED','ATTEMPT_FAILED','RETRY_SCHEDULED',
         'LEASE_EXPIRED','RUN_SUCCEEDED','RUN_FAILED')),
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor text NOT NULL,
    request_id uuid NOT NULL,
    generation integer CHECK (generation BETWEEN 1 AND 3),
    code text,
    FOREIGN KEY (tenant_id, run_id) REFERENCES ps.runs,
    CHECK ((event = 'RUN_CREATED') = (generation IS NULL))
);
CREATE INDEX audit_order ON ps.audit (tenant_id, run_id, seq);
CREATE UNIQUE INDEX one_creation ON ps.audit (tenant_id, run_id) WHERE event = 'RUN_CREATED';
CREATE UNIQUE INDEX one_final ON ps.audit (tenant_id, run_id)
    WHERE event IN ('RUN_SUCCEEDED','RUN_FAILED');

-- FORCE also subjects the owner to policies. Only trusted owner routines span tenants.
ALTER TABLE ps.runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ps.runs FORCE ROW LEVEL SECURITY;
ALTER TABLE ps.jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE ps.audit FORCE ROW LEVEL SECURITY;
ALTER TABLE ps.decisions FORCE ROW LEVEL SECURITY;
CREATE POLICY maintenance ON ps.runs TO ps_migrate USING (true);
CREATE POLICY maintenance ON ps.jobs TO ps_migrate USING (true);
CREATE POLICY maintenance ON ps.audit TO ps_migrate USING (true);
CREATE POLICY maintenance ON ps.decisions TO ps_migrate USING (true);
CREATE POLICY tenant ON ps.runs TO ps_api
    USING (tenant_id = current_setting('ps.tenant', true))
    WITH CHECK (tenant_id = current_setting('ps.tenant', true));
CREATE POLICY tenant ON ps.audit FOR SELECT TO ps_api
    USING (tenant_id = current_setting('ps.tenant', true));
CREATE POLICY tenant ON ps.decisions FOR SELECT TO ps_api
    USING (tenant_id = current_setting('ps.tenant', true));

CREATE FUNCTION ps.enqueue() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ps, pg_temp AS $$
BEGIN
    INSERT INTO ps.jobs (tenant_id, run_id) VALUES (NEW.tenant_id, NEW.run_id);
    INSERT INTO ps.audit (tenant_id, run_id, event, actor, request_id)
    VALUES (NEW.tenant_id, NEW.run_id, 'RUN_CREATED', 'analyst:' || NEW.tenant_id, NEW.request_id);
    RETURN NEW;
END $$;
CREATE TRIGGER enqueue AFTER INSERT ON ps.runs FOR EACH ROW EXECUTE FUNCTION ps.enqueue();

GRANT USAGE ON SCHEMA ps TO ps_api, ps_worker;
GRANT SELECT ON ps.migrations, ps.runs, ps.decisions, ps.audit TO ps_api;
GRANT INSERT (tenant_id,run_id,request_id,idem_key,fingerprint,command) ON ps.runs TO ps_api;
