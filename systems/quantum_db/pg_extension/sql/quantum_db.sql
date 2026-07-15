CREATE EXTENSION quantum_db;
CREATE TABLE qdb_test(id bigint PRIMARY KEY, value integer, category text);
INSERT INTO qdb_test VALUES (1, 10, 'a'), (2, 20, 'b');
SELECT qdb_register_dataset('qdb_test', 'id', ARRAY['value','category']) IS NOT NULL AS registered;
SELECT count(*) FROM qdb_test WHERE value = 10;
SELECT qdb_unregister_dataset('qdb_test');
DROP TABLE qdb_test;
DROP EXTENSION quantum_db CASCADE;
