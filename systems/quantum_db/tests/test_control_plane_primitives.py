from __future__ import annotations

import unittest
from types import SimpleNamespace

from control_plane.monitor.alert import AlertEvaluator, AlertRule
from control_plane.monitor.monitor import Monitor
from control_plane.scheduler.policy import AdaptiveSchedulingPolicy
from control_plane.scheduler.priority_queue import PriorityQueue
from data_plane.bus.bus import Bus
from data_plane.bus.command_bus import CommandBus
from data_plane.bus.data_bus import DataBus
from data_plane.quantum.fallback import QuantumFallbackPolicy
from protocol.events import AlertEvent, TaskCompletedEvent, TaskStateEvent
from protocol.status import TaskStatus


class ControlPlanePrimitiveTests(unittest.TestCase):
    def test_priority_queue_is_stable_and_supports_front_requeue(self) -> None:
        queue = PriorityQueue()
        queue.push("low", priority=1)
        queue.push("first", priority=4)
        queue.push("second", priority=4)
        queue.requeue("first", front=True)
        self.assertEqual(queue.pop(), ("first", None))
        self.assertEqual(queue.pop(), ("second", None))
        self.assertEqual(queue.pop(), ("low", None))
        self.assertIsNone(queue.pop())

    def test_adaptive_policy_reduces_dispatch_for_unhealthy_feedback(self) -> None:
        policy = AdaptiveSchedulingPolicy()
        self.assertEqual(policy.advise(SimpleNamespace(global_health="healthy"), requested_dispatch=6).max_dispatch, 6)
        critical = policy.advise(SimpleNamespace(global_health="critical", anomaly_summary=("queue",)), requested_dispatch=6)
        self.assertEqual(critical.max_dispatch, 1)
        self.assertTrue(critical.prefer_classical_fallback)

    def test_bus_lane_facades_share_transport(self) -> None:
        transport = Bus()
        commands, data = CommandBus(transport), DataBus(transport, lane="event")
        commands.start()
        commands.register("echo", lambda payload, metadata: {"payload": payload, "trace": metadata["trace_id"]})
        self.assertEqual(commands.send("echo", 3, metadata={"trace_id": "t"}), {"payload": 3, "trace": "t"})
        seen: list[str] = []
        subscription = data.subscribe("finished", lambda payload, metadata: seen.append(f"{payload}:{metadata['source']}"))
        self.assertEqual(data.publish("finished", "job", metadata={"source": "qdb"}), 1)
        self.assertEqual(seen, ["job:qdb"])
        self.assertTrue(data.unsubscribe("finished", subscription))

    def test_alerts_use_monitor_aggregates(self) -> None:
        monitor = Monitor()
        monitor.report_metric("sidecar", "performance", "queue_depth", 350)
        alerts = AlertEvaluator([AlertRule("queue_depth", 300, severity="warning")]).evaluate(monitor.snapshot())
        self.assertEqual(alerts[0].component, "sidecar")
        self.assertEqual(alerts[0].severity, "warning")

    def test_fallback_is_explicit_and_events_are_immutable_models(self) -> None:
        decision = QuantumFallbackPolicy().decide(action="run", error=TimeoutError("wait"), allow_local_fallback=True)
        self.assertTrue(decision.permitted)
        self.assertTrue(decision.retryable)
        state = TaskStateEvent("e1", "task_state", 1, "sidecar", task_id="j", status=TaskStatus.RUNNING)
        completed = TaskCompletedEvent("e2", "task_completed", 2, "sidecar", task_id="j")
        alert = AlertEvent("e3", "alert", 3, "monitor", component="sidecar", severity="critical")
        self.assertEqual((state.status, completed.status, alert.severity), (TaskStatus.RUNNING, TaskStatus.SUCCEEDED, "critical"))


if __name__ == "__main__":
    unittest.main()
