from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import math
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
loader = importlib.machinery.SourceFileLoader("atlas_agent_orchestrator_budget_test", str(ROOT / "atlas-agent-orchestrator"))
spec = importlib.util.spec_from_loader(loader.name, loader)
orchestrator = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = orchestrator
loader.exec_module(orchestrator)


def fixtures():
    return (
        {"max_steps": 3, "max_claims": 2, "max_roles": 5, "role_max": 3, "cycle_seconds": 10.0},
        {"steps": 0, "claims_reserved": 0, "roles_reserved": 0, "cancelled": False, "cancel_reason": None},
        {"kind": "check", "elapsed_seconds": 0.0, "stop_requested": False},
    )


class BudgetReducerTests(unittest.TestCase):
    reduce = staticmethod(orchestrator._bounded_budget_reduce)

    def test_budget_reduce_each_event_shape_and_reservation(self):
        limits, state, event = fixtures()
        expected = {
            "step": {"steps": 1, "claims_reserved": 0, "roles_reserved": 0, "cancelled": False, "cancel_reason": None},
            "claim": {"steps": 0, "claims_reserved": 1, "roles_reserved": 0, "cancelled": False, "cancel_reason": None},
            "launch": {"steps": 0, "claims_reserved": 0, "roles_reserved": 3, "cancelled": False, "cancel_reason": None},
        }
        for kind, new_state in expected.items():
            with self.subTest(kind=kind):
                result = self.reduce(limits, state, {**event, "kind": kind})
                self.assertEqual(list(result), ["state", "allowed", "role_allowance", "stop_reason"])
                self.assertEqual(result["state"], new_state)
                self.assertEqual(result["allowed"], True)
                self.assertIsNone(result["stop_reason"])
                self.assertEqual(result["role_allowance"], 3 if kind == "launch" else 0)

    def test_budget_reduce_last_step_claim_last_claim_launch_and_partial_allowance(self):
        limits, state, event = fixtures()
        state.update(steps=2, claims_reserved=1)
        result = self.reduce(limits, state, {**event, "kind": "step"})
        self.assertTrue(result["allowed"])
        self.assertEqual(result["state"]["steps"], 3)
        result = self.reduce(limits, result["state"], {**event, "kind": "claim"})
        self.assertTrue(result["allowed"])
        self.assertEqual(result["state"]["claims_reserved"], 2)
        result = self.reduce(limits, result["state"], {**event, "kind": "launch"})
        self.assertEqual(result["role_allowance"], 3)
        state["roles_reserved"] = 4
        result = self.reduce(limits, state, {**event, "kind": "launch"})
        self.assertEqual(result["role_allowance"], 1)
        self.assertEqual(result["state"]["roles_reserved"], 5)

    def test_budget_reduce_exhausted_budgets_and_check_settlement(self):
        limits, state, event = fixtures()
        for field, kind in (("steps", "step"), ("claims_reserved", "claim"), ("roles_reserved", "launch")):
            exhausted = copy.deepcopy(state)
            exhausted[field] = limits[{"steps": "max_steps", "claims_reserved": "max_claims", "roles_reserved": "max_roles"}[field]]
            refused = self.reduce(limits, exhausted, {**event, "kind": kind})
            self.assertFalse(refused["allowed"], field)
            self.assertEqual(refused["stop_reason"], "budget_stop")
            settled = self.reduce(limits, exhausted, {**event, "kind": "check"})
            self.assertTrue(settled["allowed"])
            self.assertEqual(settled["state"], exhausted)
        # step gates on any exhausted cycle budget; claim gates on claims and roles.
        for field, value in (("claims_reserved", 2), ("roles_reserved", 5)):
            exhausted = {**state, field: value}
            self.assertEqual(self.reduce(limits, exhausted, {**event, "kind": "step"})["stop_reason"], "budget_stop")
        self.assertEqual(self.reduce(limits, {**state, "roles_reserved": 5}, {**event, "kind": "claim"})["stop_reason"], "budget_stop")

    def test_budget_reduce_deadline_equality_stop_precedence_and_stable_latch(self):
        limits, state, event = fixtures()
        deadline = self.reduce(limits, state, {**event, "kind": "step", "elapsed_seconds": 10})
        self.assertEqual(deadline["state"]["cancel_reason"], "deadline")
        self.assertFalse(deadline["allowed"])
        both = self.reduce(limits, state, {**event, "stop_requested": True, "elapsed_seconds": 10})
        self.assertEqual(both["state"]["cancel_reason"], "stop")
        stable = self.reduce(limits, both["state"], {**event, "kind": "claim"})
        self.assertEqual(stable["state"]["cancel_reason"], "stop")
        self.assertFalse(stable["allowed"])
        self.assertEqual(stable["stop_reason"], "cancelled")

    def test_budget_reduce_no_refund_and_inputs_never_mutate(self):
        limits, state, event = fixtures()
        before = copy.deepcopy((limits, state, event))
        first = self.reduce(limits, state, {**event, "kind": "claim"})
        lost_ack_state = first["state"]
        self.assertEqual(lost_ack_state["claims_reserved"], 1)
        self.assertEqual(self.reduce(limits, lost_ack_state, {**event, "kind": "claim"})["state"]["claims_reserved"], 2)
        self.assertEqual((limits, state, event), before)
        self.assertIsNot(first["state"], state)

    def test_budget_reduce_rejects_bad_shapes_types_and_domains(self):
        base_limits, base_state, base_event = fixtures()
        for value in (None, [], {**base_limits, "extra": 1}, {k: v for k, v in base_limits.items() if k != "max_steps"}):
            with self.subTest(group="limits-shape", value=value):
                with self.assertRaises(ValueError): self.reduce(value, base_state, base_event)
        for field in ("max_steps", "max_claims", "max_roles", "role_max"):
            for value in (True, 1.0, 0, -1):
                bad = {**base_limits, field: value}
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError): self.reduce(bad, base_state, base_event)
        with self.assertRaises(ValueError): self.reduce({**base_limits, "role_max": 101}, base_state, base_event)
        for value in (True, 0, -1, float("nan"), float("inf"), -float("inf"), "1", []):
            with self.subTest(cycle_seconds=value):
                with self.assertRaises(ValueError): self.reduce({**base_limits, "cycle_seconds": value}, base_state, base_event)
        for field, maximum in (("steps", 3), ("claims_reserved", 2), ("roles_reserved", 5)):
            for value in (True, 1.0, -1, maximum + 1):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError): self.reduce(base_limits, {**base_state, field: value}, base_event)
        for bad_state in (
            None,
            {**base_state, "unexpected": 1},
            {k: v for k, v in base_state.items() if k != "steps"},
            {**base_state, "cancelled": 1},
            {**base_state, "cancelled": True},
            {**base_state, "cancel_reason": "unknown"},
        ):
            with self.subTest(state=bad_state):
                with self.assertRaises(ValueError): self.reduce(base_limits, bad_state, base_event)
        for bad_event in (
            None,
            {**base_event, "extra": 1},
            {k: v for k, v in base_event.items() if k != "kind"},
            {**base_event, "kind": "refund"},
            {**base_event, "stop_requested": 0},
        ):
            with self.subTest(event=bad_event):
                with self.assertRaises(ValueError): self.reduce(base_limits, base_state, bad_event)
        for value in (True, -1, float("nan"), float("inf"), -float("inf"), "0", {}):
            with self.subTest(elapsed=value):
                with self.assertRaises(ValueError): self.reduce(base_limits, base_state, {**base_event, "elapsed_seconds": value})
        huge = 10**10000
        self.assertTrue(self.reduce({**base_limits, "max_steps": huge}, {**base_state, "steps": huge - 1}, {**base_event, "kind": "step"})["allowed"])
        self.assertTrue(math.isfinite(base_limits["cycle_seconds"]))


if __name__ == "__main__":
    unittest.main()
