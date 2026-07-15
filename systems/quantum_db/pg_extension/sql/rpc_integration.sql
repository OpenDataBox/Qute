\set ON_ERROR_STOP on

SELECT qdb_explain('/*+ QDB_CLASSICAL */ SELECT count(*) FROM qdb_test WHERE value = 10') AS explanation;

SELECT (qdb_submit('/*+ QDB_CLASSICAL */ SELECT count(*) FROM qdb_test WHERE value = 10',
                   '{"wait": true, "timeout_ms": 5000}'::jsonb)->>'job_id')::uuid AS job_id \gset

SELECT qdb_status(:'job_id') AS status;
SELECT qdb_result(:'job_id') AS result;
