from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from data_plane.quantum.executor import QuantumExecutor
from data_plane.tn.compute import TNCompute
from data_plane.tn.exproter import TNExporter


def main() -> None:
    samples = [
        [[0.1, -0.2], [0.4, 0.3]],
        [[0.2, -0.1], [0.35, 0.25]],
        [[-0.1, 0.05], [0.45, 0.1]],
        [[0.0, -0.05], [0.5, 0.2]],
    ]
    page = TNCompute(seed=7).fit_mps_from_samples(samples, page_id="q-smoke", num_sites=4, phys_dim=4, chi_max=4)
    exporter = TNExporter()
    packet = exporter.export(page, target_backend="qpanda3-sim", allowed_encodings=["fft_topk"])
    ir = exporter.to_quantum_ir(packet)

    qx = QuantumExecutor()
    preflight = qx.execute({"action": "preflight", "payload": {"ir": ir}})
    compiled = qx.execute({"action": "compile", "payload": {"ir": ir}})
    estimate = qx.execute({"action": "estimate", "payload": {"ir": ir}})
    result = qx.execute({"action": "run", "payload": {"compiled": compiled, "shots": 256}})

    print("preflight_ok", preflight.ok, "route_edges", len(preflight.route_edges))
    print("compiled_ops", len(compiled.operations), "depth_est", estimate["depth_est"])
    print("shots", result.shots, "counts", result.counts)


if __name__ == "__main__":
    main()