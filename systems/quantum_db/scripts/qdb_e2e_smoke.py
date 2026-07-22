#!/usr/bin/env python3
"""Run the local Unix-socket Quantum DB workflow without PostgreSQL or cloud access.

This covers the transport boundary, SQL-hint/IR derivation, automatic routing,
durable job lifecycle, candidate generation, and the Qute exact contract.  PostgreSQL
integration has a separate PGXS regression because it needs server development files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qdb.client import call


def _wait_for_socket(path: Path, process: subprocess.Popen[bytes]) -> None:
    for _ in range(100):
        if path.exists():
            return
        if process.poll() is not None:
            stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
            raise RuntimeError(f"sidecar exited early with code {process.returncode}: {stderr.strip()}")
        time.sleep(0.02)
    raise TimeoutError(f"sidecar did not create {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-state", action="store_true", help="print the temporary state directory instead of deleting it")
    args = parser.parse_args(argv)
    temp = tempfile.TemporaryDirectory(prefix="qdb-e2e-")
    root = Path(temp.name)
    socket_path = root / "qdb.sock"
    state_path = root / "jobs.sqlite3"
    process = subprocess.Popen(
        [sys.executable, "-m", "qdb.server", "--socket", str(socket_path), "--state", str(state_path)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        _wait_for_socket(socket_path, process)
        rows = [
            {"key": 1, "values": {"region": "east", "amount": 10}},
            {"key": 2, "values": {"region": "west", "amount": 15}},
            {"key": 3, "values": {"region": "east", "amount": 25}},
        ] + [{"key": key, "values": {"region": "west", "amount": 15}} for key in range(4, 21)]
        request = {
            "sql": "/*+ QDB_AUTO */ SELECT count(*) FROM public.orders WHERE region = 'east' AND amount >= 10 GROUP BY region",
            "relation": "public.orders", "snapshot_version": "smoke-v1",
        }
        health = call(str(socket_path), "health", {})
        checksum = hashlib.md5(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        upload = call(str(socket_path), "dataset.begin", {
            "relation": "public.orders", "snapshot_version": "smoke-v1", "key_column": "id",
            "artifact_checksum": checksum, "expected_rows": len(rows),
        })
        for page, start in enumerate(range(0, len(rows), 7)):
            call(str(socket_path), "dataset.append", {
                "upload_id": upload["upload_id"], "page": page, "rows": rows[start:start + 7],
            })
        registered = call(str(socket_path), "dataset.commit", {"upload_id": upload["upload_id"]})
        request["artifact_checksum"] = checksum
        explanation = call(str(socket_path), "explain", request)
        submitted = call(str(socket_path), "submit", {**request, "run_qpanda_probe": True, "wait": True, "timeout_ms": 1_000})
        job_id = submitted["job_id"]
        status = call(str(socket_path), "status", {"job_id": job_id})
        result = call(str(socket_path), "result", {"job_id": job_id})
        qute_result = call(str(socket_path), "query.execute", {
            "query_id": "e2e-smoke", "source": "public.orders",
            "rows": [{"id": item["key"], **item["values"]} for item in rows],
            "filters": [{"column": "region", "op": "=", "value": "east"}],
            "aggregate": {"type": "count"}, "policy": "C0",
        })
        if explanation["route"]["backend"] != "quantum":
            raise AssertionError(f"expected selective quantum route: {explanation}")
        if status["status"] != "succeeded" or result["result"]["candidate_keys"] != [1, 3]:
            raise AssertionError(f"unexpected durable candidate result: {result}")
        accelerator = result["result"].get("accelerator", {})
        if not accelerator.get("quantum", {}).get("executed"):
            raise AssertionError(f"expected ideal quantum probe execution: {result}")
        qpanda3 = accelerator.get("qpanda3", {})
        if qpanda3.get("executed"):
            qpanda3_probe = qpanda3.get("metadata", {}).get("execution_mode", "")
        elif "hardware_probe_unsupported" in str(qpanda3.get("reason", "")):
            # The real-hardware Grover compiler intentionally accepts only the
            # audited eight-row, single-marked-address shape.  This 20-row smoke
            # query still exercises the ideal advisory probe and exact SQL path.
            qpanda3_probe = "unsupported_shape"
        else:
            raise AssertionError(f"unexpected pyQPanda3 probe outcome: {result}")
        if qute_result["value"] != 2 or not qute_result["exact"]:
            raise AssertionError(f"unexpected exact result: {qute_result}")
        print(json.dumps({
            "health": health, "route": explanation["route"], "job_status": status["status"],
            "candidate_keys": result["result"]["candidate_keys"], "postgres_recheck_required": result["requires_recheck"],
            "qute_exact_value": qute_result["value"], "registered_rows": registered["row_count"],
            "qpanda3_probe": qpanda3_probe,
        }, ensure_ascii=False, sort_keys=True))
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if args.keep_state:
            print(f"state_dir={root}", file=sys.stderr)
            temp.cleanup = lambda: None  # type: ignore[method-assign]
        else:
            temp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
