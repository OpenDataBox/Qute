CREATE SCHEMA IF NOT EXISTS qdb;

CREATE TABLE qdb.datasets (
    dataset_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    relation_oid oid NOT NULL UNIQUE,
    relation_name regclass NOT NULL UNIQUE,
    key_column name NOT NULL,
    indexed_columns name[] NOT NULL,
    options jsonb NOT NULL DEFAULT '{}'::jsonb,
    snapshot_version text NOT NULL,
    artifact_status text NOT NULL DEFAULT 'pending' CHECK (artifact_status IN ('pending','building','ready','failed')),
    artifact_checksum text NOT NULL DEFAULT '' CHECK (artifact_checksum = '' OR artifact_checksum ~ '^[0-9a-f]{32}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE qdb.artifacts (
    artifact_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id uuid NOT NULL REFERENCES qdb.datasets(dataset_id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('tn_page','quantum_index','circuit','bit_order')),
    version text NOT NULL,
    uri text NOT NULL,
    checksum text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(dataset_id, kind, version)
);

CREATE TABLE qdb.jobs (
    job_id uuid PRIMARY KEY,
    status text NOT NULL CHECK (status IN ('queued','running','succeeded','failed','cancelled','timed_out')),
    backend text,
    trace_id uuid,
    request jsonb NOT NULL,
    result jsonb,
    error_code text,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON qdb.datasets, qdb.artifacts, qdb.jobs FROM PUBLIC;

CREATE FUNCTION qdb._rpc_text(method text, params text) RETURNS text
AS 'MODULE_PATHNAME', 'qdb_rpc' LANGUAGE C STRICT;

CREATE FUNCTION qdb._rpc(method text, params jsonb) RETURNS jsonb LANGUAGE sql AS $$
    SELECT qdb._rpc_text(method, params::text)::jsonb
$$;

CREATE FUNCTION qdb._rpc_result(method text, params jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE response jsonb;
BEGIN
    response := qdb._rpc(method, params);
    IF response ? 'error' THEN
        RAISE EXCEPTION 'Quantum DB sidecar error [%]: %',
            response #>> '{error,code}', response #>> '{error,message}'
            USING ERRCODE = '58000', DETAIL = (response->'error')::text;
    END IF;
    IF NOT response ? 'result' THEN
        RAISE EXCEPTION 'Quantum DB sidecar returned an invalid response'
            USING ERRCODE = '58000';
    END IF;
    RETURN response->'result';
END $$;

REVOKE ALL ON FUNCTION qdb._rpc_text(text, text), qdb._rpc(text, jsonb), qdb._rpc_result(text, jsonb) FROM PUBLIC;

CREATE FUNCTION qdb._begin_dataset_upload(relation text, snapshot_version text, key_column name, artifact_checksum text, expected_rows integer)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
    SELECT qdb._rpc_result('dataset.begin', jsonb_build_object(
        'relation', relation, 'snapshot_version', snapshot_version, 'key_column', key_column,
        'artifact_checksum', artifact_checksum, 'expected_rows', expected_rows))
$$;

CREATE FUNCTION qdb._append_dataset_page(upload_id text, page integer, rows jsonb)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
    SELECT qdb._rpc_result('dataset.append', jsonb_build_object('upload_id', upload_id, 'page', page, 'rows', rows))
$$;

CREATE FUNCTION qdb._commit_dataset_upload(upload_id text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
    SELECT qdb._rpc_result('dataset.commit', jsonb_build_object('upload_id', upload_id))
$$;

CREATE FUNCTION qdb._sync_dataset(relation text, snapshot_version text, key_column name, artifact_checksum text, rows jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE upload jsonb; upload_id text; page_rows jsonb; page_no integer := 0;
BEGIN
    upload := qdb._begin_dataset_upload(relation, snapshot_version, key_column, artifact_checksum, jsonb_array_length(rows));
    upload_id := upload->>'upload_id';
    FOR page_rows IN
        SELECT jsonb_agg(item ORDER BY ordinal)
        FROM jsonb_array_elements(rows) WITH ORDINALITY AS page_items(item, ordinal)
        GROUP BY ((ordinal - 1) / 256) ORDER BY ((ordinal - 1) / 256)
    LOOP
        PERFORM qdb._append_dataset_page(upload_id, page_no, page_rows);
        page_no := page_no + 1;
    END LOOP;
    RETURN qdb._commit_dataset_upload(upload_id);
END $$;

CREATE FUNCTION qdb._remove_sidecar_dataset(relation text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
    SELECT qdb._rpc_result('dataset.unregister', jsonb_build_object('relation', relation))
$$;

REVOKE ALL ON FUNCTION qdb._begin_dataset_upload(text, text, name, text, integer),
    qdb._append_dataset_page(text, integer, jsonb), qdb._commit_dataset_upload(text),
    qdb._sync_dataset(text, text, name, text, jsonb), qdb._remove_sidecar_dataset(text) FROM PUBLIC;

CREATE FUNCTION qdb._reject_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Quantum DB dataset % is read-only', TG_TABLE_NAME USING ERRCODE = '25006';
END $$;

CREATE FUNCTION qdb_register_dataset(table_name regclass, key_column name, indexed_columns name[], options jsonb DEFAULT '{}'::jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, qdb AS $$
DECLARE id uuid; column_name name; trigger_base text; snapshot text; values_expression text;
    relation_text text; snapshot_checksum text; row_payload jsonb; upload jsonb; upload_id text;
    page_rows jsonb := '[]'::jsonb; row_count integer := 0; page_count integer := 0; page_no integer := 0;
    unsafe_key_count bigint;
BEGIN
    IF array_length(indexed_columns, 1) IS NULL THEN RAISE EXCEPTION 'indexed_columns must not be empty'; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=table_name AND attname=key_column AND attnum>0 AND NOT attisdropped) THEN
        RAISE EXCEPTION 'key column % does not exist on %', key_column, table_name;
    END IF;
    FOREACH column_name IN ARRAY indexed_columns LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=table_name AND attname=column_name AND attnum>0 AND NOT attisdropped) THEN
            RAISE EXCEPTION 'indexed column % does not exist on %', column_name, table_name;
        END IF;
    END LOOP;
    EXECUTE format('LOCK TABLE %s IN ACCESS EXCLUSIVE MODE', table_name);
    -- The Custom Scan hash uses textual key output with a fixed 1024-byte entry.
    -- Reject values it cannot represent; otherwise a sidecar candidate could omit
    -- a real tuple before PostgreSQL has a chance to recheck it.
    EXECUTE format('SELECT count(*) FROM %s WHERE %I IS NULL OR length(%I::text) >= 1024',
                   table_name, key_column, key_column) INTO unsafe_key_count;
    IF unsafe_key_count > 0 THEN
        RAISE EXCEPTION 'key column % contains % NULL or oversized values unsupported by Quantum DB candidate scan',
            key_column, unsafe_key_count USING ERRCODE = '22023';
    END IF;
    snapshot := txid_current()::text;
    SELECT string_agg(quote_literal(indexed_column::text) || ', to_jsonb(' || quote_ident(indexed_column::text) || ')', ', ')
    INTO values_expression FROM unnest(indexed_columns) AS u(indexed_column);
    relation_text := table_name::text;
    snapshot_checksum := md5('');
    FOR row_payload IN EXECUTE format(
        'SELECT jsonb_build_object(''key'', to_jsonb(%1$I), ''values'', jsonb_build_object(%2$s)) FROM %3$s ORDER BY %1$I',
        key_column, values_expression, relation_text)
    LOOP
        snapshot_checksum := md5(snapshot_checksum || row_payload::text);
        row_count := row_count + 1;
    END LOOP;
    INSERT INTO qdb.datasets(relation_oid,relation_name,key_column,indexed_columns,options,snapshot_version,artifact_checksum)
    VALUES(table_name::oid,table_name,key_column,indexed_columns,options,snapshot,snapshot_checksum) RETURNING dataset_id INTO id;
    trigger_base := 'qdb_readonly_' || table_name::oid::text;
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT OR UPDATE OR DELETE ON %s FOR EACH ROW EXECUTE FUNCTION qdb._reject_write()', trigger_base || '_row', table_name);
    EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %s FOR EACH STATEMENT EXECUTE FUNCTION qdb._reject_write()', trigger_base || '_truncate', table_name);
    BEGIN
        upload := qdb._begin_dataset_upload(relation_text, snapshot, key_column, snapshot_checksum, row_count);
        upload_id := upload->>'upload_id';
        FOR row_payload IN EXECUTE format(
            'SELECT jsonb_build_object(''key'', to_jsonb(%1$I), ''values'', jsonb_build_object(%2$s)) FROM %3$s ORDER BY %1$I',
            key_column, values_expression, relation_text)
        LOOP
            page_rows := page_rows || jsonb_build_array(row_payload);
            page_count := page_count + 1;
            IF page_count = 256 THEN
                PERFORM qdb._append_dataset_page(upload_id, page_no, page_rows);
                page_rows := '[]'::jsonb; page_count := 0; page_no := page_no + 1;
            END IF;
        END LOOP;
        IF page_count > 0 THEN PERFORM qdb._append_dataset_page(upload_id, page_no, page_rows); END IF;
        PERFORM qdb._commit_dataset_upload(upload_id);
        INSERT INTO qdb.artifacts(dataset_id, kind, version, uri, checksum, metadata)
        VALUES (id, 'quantum_index', snapshot, 'qdb://sidecar/' || id::text,
                snapshot_checksum, jsonb_build_object('row_count', row_count, 'key_column', key_column, 'transfer', 'streamed_pages_v1'))
        ON CONFLICT (dataset_id, kind, version) DO UPDATE
        SET uri=EXCLUDED.uri, checksum=EXCLUDED.checksum, metadata=EXCLUDED.metadata;
        UPDATE qdb.datasets SET artifact_status='ready' WHERE dataset_id=id;
    EXCEPTION WHEN SQLSTATE '08006' OR SQLSTATE '58000' THEN
        UPDATE qdb.datasets SET artifact_status='pending' WHERE dataset_id=id;
    END;
    RETURN id;
END $$;

CREATE FUNCTION qdb_unregister_dataset(table_name regclass) RETURNS boolean
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, qdb AS $$
DECLARE trigger_base text; affected integer; relation_text text;
BEGIN
    EXECUTE format('LOCK TABLE %s IN ACCESS EXCLUSIVE MODE', table_name);
    trigger_base := 'qdb_readonly_' || table_name::oid::text;
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', trigger_base || '_row', table_name);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', trigger_base || '_truncate', table_name);
    DELETE FROM qdb.datasets WHERE relation_oid=table_name::oid;
    GET DIAGNOSTICS affected = ROW_COUNT;
    relation_text := table_name::text;
    BEGIN
        PERFORM qdb._remove_sidecar_dataset(relation_text);
    EXCEPTION WHEN SQLSTATE '08006' OR SQLSTATE '58000' THEN
        NULL;
    END;
    RETURN affected > 0;
END $$;

CREATE FUNCTION qdb_explain(sql text) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
    SELECT qdb._rpc_result('explain', jsonb_build_object('sql', sql))
$$;

CREATE FUNCTION qdb_submit(sql text, options jsonb DEFAULT '{}'::jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE response jsonb; submitted_job_id uuid; submitted_trace_id uuid;
BEGIN
    response := qdb._rpc_result('submit', jsonb_build_object('sql', sql) || options);
    submitted_job_id := (response->>'job_id')::uuid;
    submitted_trace_id := NULLIF(response->>'trace_id', '')::uuid;
    INSERT INTO qdb.jobs(job_id, status, backend, trace_id, request)
    VALUES (submitted_job_id, COALESCE(response->>'status', 'queued'), NULL, submitted_trace_id,
            jsonb_build_object('sql', sql) || options)
    ON CONFLICT (job_id) DO UPDATE SET status=EXCLUDED.status, trace_id=EXCLUDED.trace_id,
        request=EXCLUDED.request, updated_at=clock_timestamp();
    RETURN response;
END $$;

CREATE FUNCTION qdb_status(job_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE response jsonb;
BEGIN
    response := qdb._rpc_result('status', jsonb_build_object('job_id', job_id));
    UPDATE qdb.jobs SET status=response->>'status', backend=COALESCE(response->>'backend', backend),
        trace_id=COALESCE(NULLIF(response->>'trace_id', '')::uuid, trace_id),
        error_code=NULLIF(response->>'error_code', ''), error_message=NULLIF(response->>'error_message', ''),
        updated_at=clock_timestamp()
    WHERE qdb.jobs.job_id=qdb_status.job_id;
    RETURN response;
END $$;

CREATE FUNCTION qdb_result(job_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE response jsonb;
BEGIN
    response := qdb._rpc_result('result', jsonb_build_object('job_id', job_id));
    UPDATE qdb.jobs SET status='succeeded', result=response->'result', updated_at=clock_timestamp()
    WHERE qdb.jobs.job_id=qdb_result.job_id;
    RETURN response;
END $$;

CREATE FUNCTION qdb_cancel(job_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, qdb AS $$
DECLARE response jsonb;
BEGIN
    response := qdb._rpc_result('cancel', jsonb_build_object('job_id', job_id));
    IF COALESCE((response->>'cancelled')::boolean, false) THEN
        UPDATE qdb.jobs SET status='cancelled', updated_at=clock_timestamp()
        WHERE qdb.jobs.job_id=qdb_cancel.job_id;
    END IF;
    RETURN response;
END $$;
