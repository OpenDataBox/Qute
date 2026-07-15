from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "pg_extension"


class PGExtensionStaticTests(unittest.TestCase):
    def test_pgxs_regression_has_sql_and_expected_pair(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        regress = re.search(r"^REGRESS\s*=\s*(\w+)", makefile, re.MULTILINE)
        self.assertIsNotNone(regress)
        name = regress.group(1)
        self.assertTrue((ROOT / "sql" / f"{name}.sql").exists())
        self.assertTrue((ROOT / "expected" / f"{name}.out").exists())

    def test_extension_has_an_upgrade_path(self) -> None:
        control = (ROOT / "quantum_db.control").read_text(encoding="utf-8")
        self.assertIn("default_version = '0.1.1'", control)
        self.assertTrue((ROOT / "sql" / "quantum_db--0.1.1.sql").exists())
        upgrade = (ROOT / "sql" / "quantum_db--0.1.0--0.1.1.sql").read_text(encoding="utf-8")
        self.assertIn("ALTER TABLE qdb.datasets ADD COLUMN IF NOT EXISTS artifact_checksum", upgrade)
        self.assertIn("CREATE OR REPLACE FUNCTION qdb_submit", upgrade)

    def test_custom_scan_uses_table_access_method_and_postgres_recheck(self) -> None:
        source = (ROOT / "quantum_db.c").read_text(encoding="utf-8")
        self.assertIn("table_beginscan(node->ss.ss_currentRelation", source)
        self.assertIn("table_scan_getnextslot", source)
        self.assertIn("ExecScan(&node->ss, qdb_next, qdb_recheck)", source)
        self.assertIn("extract_actual_clauses(clauses, false)", source)
        self.assertIn('qdb_call_sidecar("candidates", params)', source)
        self.assertIn("Quantum DB candidate source", source)
        self.assertIn("PostgreSQL fallback", source)
        self.assertIn("candidate_contract,complete", source)
        self.assertIn("classical_snapshot_filter", source)
        self.assertIn("complete_superset", source)
        self.assertIn("pg_builtin_scalar_equality_v1", source)
        self.assertIn("INT8OID", source)
        self.assertIn("artifact_checksum", source)

    def test_rpc_has_timeout_and_size_limit(self) -> None:
        source = (ROOT / "quantum_db.c").read_text(encoding="utf-8")
        self.assertIn("SO_RCVTIMEO", source)
        self.assertIn("response.len > 1048576", source)
        self.assertIn("Quantum DB socket path is too long", source)

    def test_registration_functions_do_not_escalate_table_privileges(self) -> None:
        sql = (ROOT / "sql" / "quantum_db--0.1.0.sql").read_text(encoding="utf-8")
        register = sql[sql.index("CREATE FUNCTION qdb_register_dataset"):sql.index("CREATE FUNCTION qdb_unregister_dataset")]
        unregister = sql[sql.index("CREATE FUNCTION qdb_unregister_dataset"):sql.index("CREATE FUNCTION qdb_explain")]
        self.assertIn("SECURITY INVOKER", register)
        self.assertIn("SECURITY INVOKER", unregister)
        self.assertIn("REVOKE ALL ON FUNCTION qdb._rpc_text", sql)
        self.assertIn("response->'result'", sql)
        self.assertIn("Quantum DB sidecar error", sql)
        self.assertIn("qdb._sync_dataset", sql)
        self.assertIn("dataset.begin", sql)
        self.assertIn("dataset.append", sql)
        self.assertIn("dataset.commit", sql)
        self.assertIn("qdb._remove_sidecar_dataset", sql)
        self.assertIn("'quantum_index'", sql)
        self.assertIn("INSERT INTO qdb.jobs", sql)
        self.assertIn("UPDATE qdb.jobs SET status=response->>'status'", sql)

    def test_current_registration_streams_pages_without_full_jsonb_aggregation(self) -> None:
        sql = (ROOT / "sql" / "quantum_db--0.1.1.sql").read_text(encoding="utf-8")
        register = sql[sql.index("CREATE FUNCTION qdb_register_dataset"):sql.index("CREATE FUNCTION qdb_unregister_dataset")]
        self.assertIn("FOR row_payload IN EXECUTE", register)
        self.assertIn("qdb._begin_dataset_upload", register)
        self.assertIn("qdb._append_dataset_page", register)
        self.assertIn("qdb._commit_dataset_upload", register)
        self.assertNotIn("jsonb_agg(jsonb_build_object", register)
        self.assertIn("length(%I::text) >= 1024", register)
        self.assertIn("unsafe_key_count", register)


if __name__ == "__main__":
    unittest.main()
