-- Private helpers run under the caller's role. Only the four entry points below
-- have EXECUTE granted to the worker. All table references are schema-qualified.
CREATE FUNCTION ps.log_event(j ps.jobs, name text, reason text DEFAULT NULL)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO ps.audit (tenant_id, run_id, event, actor, request_id, generation, code)
    SELECT r.tenant_id, r.run_id, name, 'worker:' || j.owner_id, r.request_id, j.generation, reason
    FROM ps.runs r WHERE (r.tenant_id, r.run_id) = (j.tenant_id, j.run_id)
$$;

CREATE FUNCTION ps.close_failed(j ps.jobs, reason text)
RETURNS void LANGUAGE sql AS $$
    UPDATE ps.jobs SET available_at = NULL, owner_id = NULL
    WHERE (tenant_id, run_id) = (j.tenant_id, j.run_id);
    UPDATE ps.runs SET state = 'FAILED', failure_code = reason
    WHERE (tenant_id, run_id) = (j.tenant_id, j.run_id);
    SELECT ps.log_event(j, 'RUN_FAILED', reason)
$$;

-- Evaluate the database clock AFTER acquiring the row lock. In particular,
-- neither a long transaction nor waiting on another publisher freezes time.
CREATE FUNCTION ps.lock_current(company text, id uuid, worker uuid, attempt integer)
RETURNS ps.jobs LANGUAGE plpgsql AS $$
DECLARE
    j ps.jobs;
BEGIN
    SELECT * INTO j FROM ps.jobs WHERE (tenant_id, run_id) = (company, id) FOR UPDATE;
    IF j.owner_id = worker AND j.generation = attempt AND j.available_at > clock_timestamp() THEN
        RETURN j;
    END IF;
    RETURN NULL;
END $$;

-- A write can itself block, e.g. on an audit insert. Recheck the original
-- deadline before returning. The exception block rolls back the entire attempt.
CREATE FUNCTION ps.check_deadline(j ps.jobs)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF j.available_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'lease expired during write' USING ERRCODE = 'PZ001';
    END IF;
END $$;

-- Check the published totals against the rows in this transaction. Identical
-- duplicates have already been removed by the oracle, so only the worker knows
-- their count. No rule decisions or expected fixture totals are copied here.
CREATE FUNCTION ps.consistent(company text, id uuid, result jsonb)
RETURNS boolean LANGUAGE sql AS $$
    WITH totals AS (
        SELECT count(*) AS cases, sum(jsonb_array_length(body->'timeline')) AS events,
               count(*) FILTER (WHERE body->>'state'='PASS') AS passed,
               count(*) FILTER (WHERE body->>'state'='BLOCK') AS blocked,
               count(*) FILTER (WHERE body->>'state'='REVIEW') AS review,
               count(*) FILTER (WHERE body->>'state'='EXCLUDED') AS excluded
        FROM ps.decisions WHERE (tenant_id, run_id) = (company, id)
    )
    SELECT cases = passed + blocked + review + excluded
       AND jsonb_typeof(result->'duplicates') = 'number'
       AND result->>'duplicates' ~ '^(0|[1-9][0-9]*)$'
       AND result - 'duplicates' = jsonb_build_object(
            'events', events, 'cases', cases, 'decidable', passed + blocked,
            'blocked_fraction', blocked::double precision / nullif(passed + blocked, 0),
            'counts', jsonb_build_object('PASS', passed, 'BLOCK', blocked,
                                         'REVIEW', review, 'EXCLUDED', excluded))
    FROM totals
$$;

CREATE FUNCTION ps.claim(worker uuid, ttl double precision)
RETURNS TABLE(company text, id uuid, attempt integer, payload jsonb)
LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path = pg_catalog, ps, pg_temp AS $$
DECLARE
    j ps.jobs;
BEGIN
    IF NOT (ttl > 0 AND ttl <= 60) THEN RAISE EXCEPTION 'invalid lease'; END IF;
    SELECT * INTO j FROM ps.jobs
    WHERE available_at <= statement_timestamp()
    ORDER BY available_at, run_id FOR UPDATE SKIP LOCKED LIMIT 1;
    IF NOT FOUND THEN RETURN; END IF;
    IF j.owner_id IS NOT NULL THEN
        PERFORM ps.log_event(j, 'LEASE_EXPIRED', 'LEASE_EXPIRED');
        IF j.generation = 3 THEN
            PERFORM ps.close_failed(j, 'LEASE_EXPIRED');
            RETURN;
        END IF;
        PERFORM ps.log_event(j, 'RETRY_SCHEDULED', 'LEASE_EXPIRED');
    END IF;
    UPDATE ps.jobs SET owner_id = worker, generation = generation + 1,
        available_at = clock_timestamp() + make_interval(secs => ttl)
    WHERE (tenant_id, run_id) = (j.tenant_id, j.run_id) RETURNING * INTO j;
    UPDATE ps.runs SET state = 'RUNNING' WHERE (tenant_id, run_id) = (j.tenant_id, j.run_id)
    RETURNING command INTO payload;
    PERFORM ps.log_event(j, 'JOB_CLAIMED');
    RETURN QUERY SELECT j.tenant_id, j.run_id, j.generation, payload;
END $$;

CREATE FUNCTION ps.renew(company text, id uuid, worker uuid, attempt integer, ttl double precision)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path = pg_catalog, ps, pg_temp AS $$
DECLARE
    j ps.jobs;
BEGIN
    IF NOT (ttl > 0 AND ttl <= 60) THEN RAISE EXCEPTION 'invalid lease'; END IF;
    j := ps.lock_current(company, id, worker, attempt);
    IF j IS NULL THEN RETURN false; END IF;
    UPDATE ps.jobs SET available_at = clock_timestamp() + make_interval(secs => ttl)
    WHERE (tenant_id, run_id) = (company, id);
    PERFORM ps.check_deadline(j);
    RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ001' THEN RETURN false;
END $$;

CREATE FUNCTION ps.fail(company text, id uuid, worker uuid, attempt integer, reason text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path = pg_catalog, ps, pg_temp AS $$
DECLARE
    j ps.jobs;
BEGIN
    j := ps.lock_current(company, id, worker, attempt);
    IF j IS NULL THEN RETURN false; END IF;
    IF reason NOT IN ('INVALID_SOURCE','SOURCE_CHANGED','PROCESSING_ERROR') THEN
        RAISE EXCEPTION 'unknown failure';
    END IF;
    PERFORM ps.log_event(j, 'ATTEMPT_FAILED', reason);
    IF reason = 'PROCESSING_ERROR' AND j.generation < 3 THEN
        UPDATE ps.jobs SET owner_id = NULL, available_at = clock_timestamp() + interval '1 second'
        WHERE (tenant_id, run_id) = (company, id);
        UPDATE ps.runs SET state = 'RETRY_WAIT' WHERE (tenant_id, run_id) = (company, id);
        PERFORM ps.log_event(j, 'RETRY_SCHEDULED', reason);
    ELSE
        PERFORM ps.close_failed(j, reason);
    END IF;
    PERFORM ps.check_deadline(j);
    RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ001' THEN RETURN false;
END $$;

CREATE FUNCTION ps.publish(company text, id uuid, worker uuid, attempt integer,
                           result jsonb, decisions jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path = pg_catalog, ps, pg_temp AS $$
DECLARE
    j ps.jobs;
    selected text;
    total integer;
BEGIN
    j := ps.lock_current(company, id, worker, attempt);
    IF j IS NULL THEN RETURN false; END IF;
    SELECT command #>> '{filters,case_id}' INTO selected FROM ps.runs
    WHERE (tenant_id, run_id) = (company, id);
    INSERT INTO ps.decisions (tenant_id, run_id, case_id, body)
    SELECT company, id, item->>'case_id', item FROM jsonb_array_elements(decisions) AS item;
    GET DIAGNOSTICS total = ROW_COUNT;
    IF ps.consistent(company, id, result) IS NOT TRUE
       OR (selected IS NULL AND total <> 10)
       OR (selected IS NOT NULL AND (total <> 1 OR decisions->0->>'case_id' <> selected)) THEN
        RAISE EXCEPTION 'incomplete result';
    END IF;
    UPDATE ps.runs SET state = 'SUCCEEDED', summary = result
    WHERE (tenant_id, run_id) = (company, id);
    UPDATE ps.jobs SET owner_id = NULL, available_at = NULL
    WHERE (tenant_id, run_id) = (company, id);
    PERFORM ps.log_event(j, 'RUN_SUCCEEDED');
    PERFORM ps.check_deadline(j);
    RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ001' THEN RETURN false;
END $$;

GRANT EXECUTE ON FUNCTION ps.claim(uuid, double precision),
    ps.renew(text, uuid, uuid, integer, double precision),
    ps.fail(text, uuid, uuid, integer, text),
    ps.publish(text, uuid, uuid, integer, jsonb, jsonb) TO ps_worker;
