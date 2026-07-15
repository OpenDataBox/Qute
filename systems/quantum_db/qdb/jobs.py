from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .protocol import JobStatus, QDBError, TERMINAL_STATUSES


class JobStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        os.chmod(self.path, 0o600)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY, status TEXT NOT NULL, request_json TEXT NOT NULL,
                result_json TEXT, error_code TEXT, error_message TEXT, backend TEXT,
                trace_id TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS datasets (
                relation TEXT PRIMARY KEY, snapshot_version TEXT NOT NULL,
                key_column TEXT NOT NULL, artifact_checksum TEXT NOT NULL DEFAULT '', rows_json TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            # Row payloads live separately from metadata.  The legacy rows_json column
            # remains readable so an in-place upgrade never invalidates a registered
            # immutable snapshot.
            conn.execute("""CREATE TABLE IF NOT EXISTS dataset_rows (
                relation TEXT NOT NULL, ordinal INTEGER NOT NULL, key_json TEXT NOT NULL,
                values_json TEXT NOT NULL, PRIMARY KEY(relation, ordinal),
                FOREIGN KEY(relation) REFERENCES datasets(relation) ON DELETE CASCADE)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS dataset_uploads (
                upload_id TEXT PRIMARY KEY, relation TEXT NOT NULL, snapshot_version TEXT NOT NULL,
                key_column TEXT NOT NULL, artifact_checksum TEXT NOT NULL, expected_rows INTEGER NOT NULL,
                next_page INTEGER NOT NULL DEFAULT 0, received_rows INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS dataset_upload_rows (
                upload_id TEXT NOT NULL, ordinal INTEGER NOT NULL, key_json TEXT NOT NULL,
                values_json TEXT NOT NULL, PRIMARY KEY(upload_id, ordinal),
                FOREIGN KEY(upload_id) REFERENCES dataset_uploads(upload_id) ON DELETE CASCADE)""")
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(datasets)")}
            if "artifact_checksum" not in columns:
                conn.execute("ALTER TABLE datasets ADD COLUMN artifact_checksum TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE jobs SET status=?, error_code=?, error_message=?, updated_at=? WHERE status=?",
                         (JobStatus.FAILED, "SIDECAR_RESTARTED", "sidecar restarted while job was running", time.time(), JobStatus.RUNNING))

    def create(self, request: dict[str, Any], *, backend: str, trace_id: str) -> str:
        job_id, now = str(uuid.uuid4()), time.time()
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO jobs(job_id,status,request_json,backend,trace_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                         (job_id, JobStatus.QUEUED, json.dumps(request), backend, trace_id, now, now))
        return job_id

    def get(self, job_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise QDBError("JOB_NOT_FOUND", f"unknown job: {job_id}")
        out = dict(row)
        out["request"] = json.loads(out.pop("request_json"))
        out["result"] = json.loads(out.pop("result_json")) if out.get("result_json") else None
        return out

    def update(self, job_id: str, status: JobStatus, *, result: Any = None, error_code: str | None = None,
               error_message: str | None = None, preserve_cancelled: bool = False) -> bool:
        with self._lock, self._connect() as conn:
            statement = "UPDATE jobs SET status=?,result_json=?,error_code=?,error_message=?,updated_at=? WHERE job_id=?"
            args: tuple[Any, ...] = (status, json.dumps(result) if result is not None else None, error_code,
                                     error_message, time.time(), job_id)
            if preserve_cancelled:
                statement += " AND status<>?"
                args += (JobStatus.CANCELLED,)
            cursor = conn.execute(statement, args)
        return cursor.rowcount > 0

    def cancel(self, job_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise QDBError("JOB_NOT_FOUND", f"unknown job: {job_id}")
            if JobStatus(row["status"]) in TERMINAL_STATUSES:
                return False
            cursor = conn.execute("""UPDATE jobs SET cancel_requested=1,status=?,updated_at=?
                                     WHERE job_id=? AND status NOT IN (?,?,?,?)""",
                                  (JobStatus.CANCELLED, time.time(), job_id, JobStatus.SUCCEEDED,
                                   JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT))
        return cursor.rowcount > 0

    def register_dataset(self, *, relation: str, snapshot_version: str, key_column: str,
                         artifact_checksum: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not relation or not snapshot_version or not key_column or not artifact_checksum:
            raise QDBError("INVALID_DATASET", "relation, snapshot_version, key_column, and artifact_checksum are required")
        self._validate_checksum(artifact_checksum)
        self._validate_rows(rows)
        encoded = json.dumps(rows, separators=(",", ":"), ensure_ascii=False)
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO datasets(relation,snapshot_version,key_column,artifact_checksum,rows_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(relation) DO UPDATE SET snapshot_version=excluded.snapshot_version,
                   key_column=excluded.key_column, artifact_checksum=excluded.artifact_checksum,
                   rows_json=excluded.rows_json, updated_at=excluded.updated_at""",
                (relation, snapshot_version, key_column, artifact_checksum, encoded, now, now),
            )
            self._replace_rows(conn, relation, rows)
        return {"relation": relation, "snapshot_version": snapshot_version,
                "artifact_checksum": artifact_checksum, "row_count": len(rows)}

    def begin_dataset_upload(self, *, relation: str, snapshot_version: str, key_column: str,
                             artifact_checksum: str, expected_rows: int) -> dict[str, Any]:
        if not relation or not snapshot_version or not key_column or expected_rows < 0:
            raise QDBError("INVALID_DATASET", "relation, snapshot_version, key_column, and non-negative expected_rows are required")
        self._validate_checksum(artifact_checksum)
        upload_id, now = str(uuid.uuid4()), time.time()
        with self._lock, self._connect() as conn:
            # An incomplete upload is never visible to candidate queries.
            conn.execute("DELETE FROM dataset_upload_rows WHERE upload_id IN (SELECT upload_id FROM dataset_uploads WHERE relation=?)", (relation,))
            conn.execute("DELETE FROM dataset_uploads WHERE relation=?", (relation,))
            conn.execute("""INSERT INTO dataset_uploads(upload_id,relation,snapshot_version,key_column,artifact_checksum,expected_rows,created_at)
                            VALUES(?,?,?,?,?,?,?)""",
                         (upload_id, relation, snapshot_version, key_column, artifact_checksum, expected_rows, now))
        return {"upload_id": upload_id, "relation": relation, "expected_rows": expected_rows}

    def append_dataset_page(self, *, upload_id: str, page: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
        self._validate_rows(rows)
        with self._lock, self._connect() as conn:
            upload = conn.execute("SELECT * FROM dataset_uploads WHERE upload_id=?", (upload_id,)).fetchone()
            if upload is None:
                raise QDBError("UPLOAD_NOT_FOUND", f"unknown dataset upload: {upload_id}")
            if page != upload["next_page"]:
                raise QDBError("UPLOAD_PAGE_ORDER", f"expected page {upload['next_page']}, got {page}", retryable=True)
            first_ordinal = int(upload["received_rows"])
            if first_ordinal + len(rows) > int(upload["expected_rows"]):
                raise QDBError("UPLOAD_TOO_MANY_ROWS", "page exceeds declared dataset row count")
            conn.executemany("""INSERT INTO dataset_upload_rows(upload_id,ordinal,key_json,values_json) VALUES(?,?,?,?)""",
                             [(upload_id, first_ordinal + index,
                               json.dumps(item["key"], separators=(",", ":"), ensure_ascii=False),
                               json.dumps(item["values"], separators=(",", ":"), ensure_ascii=False))
                              for index, item in enumerate(rows)])
            conn.execute("UPDATE dataset_uploads SET next_page=next_page+1, received_rows=received_rows+1*? WHERE upload_id=?",
                         (len(rows), upload_id))
        return {"upload_id": upload_id, "page": page, "received_rows": first_ordinal + len(rows)}

    def commit_dataset_upload(self, *, upload_id: str) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            upload = conn.execute("SELECT * FROM dataset_uploads WHERE upload_id=?", (upload_id,)).fetchone()
            if upload is None:
                raise QDBError("UPLOAD_NOT_FOUND", f"unknown dataset upload: {upload_id}")
            if int(upload["received_rows"]) != int(upload["expected_rows"]):
                raise QDBError("UPLOAD_INCOMPLETE", "not all dataset rows have been uploaded", retryable=True)
            # Metadata and all rows become visible together.  rows_json is kept as a
            # compact legacy fallback, while normal reads use dataset_rows.
            conn.execute("""INSERT INTO datasets(relation,snapshot_version,key_column,artifact_checksum,rows_json,created_at,updated_at)
                            VALUES(?,?,?,?,?,?,?)
                            ON CONFLICT(relation) DO UPDATE SET snapshot_version=excluded.snapshot_version,
                            key_column=excluded.key_column, artifact_checksum=excluded.artifact_checksum,
                            rows_json=excluded.rows_json, updated_at=excluded.updated_at""",
                         (upload["relation"], upload["snapshot_version"], upload["key_column"],
                          upload["artifact_checksum"], "[]", now, now))
            conn.execute("DELETE FROM dataset_rows WHERE relation=?", (upload["relation"],))
            conn.execute("""INSERT INTO dataset_rows(relation,ordinal,key_json,values_json)
                            SELECT ?, ordinal, key_json, values_json FROM dataset_upload_rows
                            WHERE upload_id=? ORDER BY ordinal""", (upload["relation"], upload_id))
            conn.execute("DELETE FROM dataset_uploads WHERE upload_id=?", (upload_id,))
        return {"relation": upload["relation"], "snapshot_version": upload["snapshot_version"],
                "artifact_checksum": upload["artifact_checksum"], "row_count": int(upload["expected_rows"])}

    def get_dataset(self, relation: str, *, snapshot_version: str = "") -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM datasets WHERE relation=?", (relation,)).fetchone()
            stored_rows = [
                {"key": json.loads(item["key_json"]), "values": json.loads(item["values_json"])}
                for item in conn.execute("SELECT key_json,values_json FROM dataset_rows WHERE relation=? ORDER BY ordinal", (relation,))
            ]
        if row is None:
            return None
        if snapshot_version and row["snapshot_version"] != snapshot_version:
            raise QDBError("SNAPSHOT_MISMATCH", f"sidecar snapshot for {relation} does not match PostgreSQL registration", retryable=True)
        return {
            "relation": row["relation"], "snapshot_version": row["snapshot_version"],
            "key_column": row["key_column"], "artifact_checksum": row["artifact_checksum"],
            "rows": stored_rows if stored_rows else json.loads(row["rows_json"]),
        }

    def get_unqualified_dataset(self, relation_name: str, *, snapshot_version: str = "") -> dict[str, Any] | None:
        """Resolve an unqualified SQL relation only when it has one safe match.

        PostgreSQL's Custom Scan always supplies ``schema.table`` while ordinary
        SQL commonly uses a table visible through ``search_path``.  Sidecar jobs
        must not guess between identically named tables in multiple schemas, so a
        suffix match is accepted only when it is unique.
        """
        if not relation_name or "." in relation_name:
            return None
        escaped_name = relation_name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._connect() as conn:
            matches = conn.execute(
                "SELECT relation FROM datasets WHERE relation LIKE ? ESCAPE '\\'",
                (f"%.{escaped_name}",),
            ).fetchall()
        if len(matches) != 1:
            return None
        return self.get_dataset(str(matches[0]["relation"]), snapshot_version=snapshot_version)

    def unregister_dataset(self, relation: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM datasets WHERE relation=?", (relation,))
            conn.execute("DELETE FROM dataset_upload_rows WHERE upload_id IN (SELECT upload_id FROM dataset_uploads WHERE relation=?)", (relation,))
            conn.execute("DELETE FROM dataset_uploads WHERE relation=?", (relation,))
        return cursor.rowcount > 0

    @staticmethod
    def _validate_checksum(artifact_checksum: str) -> None:
        if re.fullmatch(r"[0-9a-f]{32}", artifact_checksum) is None:
            raise QDBError("INVALID_DATASET", "artifact_checksum must be a lowercase MD5 hex digest")

    @staticmethod
    def _validate_rows(rows: list[dict[str, Any]]) -> None:
        if not isinstance(rows, list) or not all(isinstance(row, dict) and "key" in row and isinstance(row.get("values"), dict) for row in rows):
            raise QDBError("INVALID_DATASET", "rows must contain {key, values} objects")

    @staticmethod
    def _replace_rows(conn: sqlite3.Connection, relation: str, rows: list[dict[str, Any]]) -> None:
        conn.execute("DELETE FROM dataset_rows WHERE relation=?", (relation,))
        conn.executemany("INSERT INTO dataset_rows(relation,ordinal,key_json,values_json) VALUES(?,?,?,?)",
                         [(relation, ordinal, json.dumps(item["key"], separators=(",", ":"), ensure_ascii=False),
                           json.dumps(item["values"], separators=(",", ":"), ensure_ascii=False))
                          for ordinal, item in enumerate(rows)])
