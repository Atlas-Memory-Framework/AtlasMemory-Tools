from __future__ import annotations

import copy
import hashlib
import hashlib
import importlib.machinery
import importlib.util
import json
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


RESULT_ROLES = [
    {"role_id": "implementation", "required_outputs": ["change_summary", "changed_files", "implementation_notes"], "consumes": [], "goal_gate": False},
    {"role_id": "test-runner", "required_outputs": ["commands_run", "test_results", "coverage_or_gap_notes"], "consumes": ["implementation"], "goal_gate": False},
    {"role_id": "code-review", "required_outputs": ["findings", "risk_level", "required_fixes"], "consumes": ["implementation", "test-runner"], "goal_gate": False},
    {"role_id": "semantic-alignment", "required_outputs": ["plan_alignment", "intent_model_alignment", "behavioral_risks", "vision_drift_notes"], "consumes": ["implementation", "test-runner"], "goal_gate": True},
    {"role_id": "evidence-rollup", "required_outputs": ["final_evidence_document", "remaining_risks", "next_actions"], "consumes": ["implementation", "test-runner", "code-review", "semantic-alignment"], "goal_gate": False},
]


def result_assessment_fixture(completed, attempted, *, goal_verdict="missing", status="ready", baseline=None):
    expected = {
        "source_type": "atlas_work_item", "source_id": "work/123", "operation_id": "op-456",
        "work_item_id": "work/123", "template_id": "work-item-change-lifecycle",
        "template_workflow_kind": "work-item", "request_workflow_kind": "work-item", "run_id": "work-123-invoke-1" if baseline else None,
        "completed_roles_before": sorted(baseline or []), "roles": copy.deepcopy(RESULT_ROLES),
        "goal_required": True, "context_hash": "a" * 64, "contract_hash": "b" * 64,
    }
    completed_set, attempted_set = set(completed), set(attempted)
    goal_review = None
    if goal_verdict in {"pass", "fail", "inconclusive"}:
        goal_review = {"verdict": goal_verdict, "reason": "Reviewed against the plan.", "evidence": ["synthetic review evidence"]}
    summary_roles = []
    for role in RESULT_ROLES:
        rid = role["role_id"]
        is_done = rid in completed_set
        summary_roles.append({
            "role_id": rid, "status": "complete" if is_done else "pending",
            "required_outputs": list(role["required_outputs"]),
            "completed_outputs": list(role["required_outputs"]) if is_done else [],
            "contract_issues": [], "dependency_blockers": [], "goal_gate": role["goal_gate"],
            "goal_review": goal_review if role["goal_gate"] and rid in attempted_set else None,
        })
    missing = {role["role_id"]: list(role["required_outputs"]) for role in RESULT_ROLES if role["role_id"] not in completed_set}
    phases = [["implementation"], ["test-runner"], ["code-review", "semantic-alignment"], ["evidence-rollup"]]
    run_status = "running" if missing else "complete"
    gate_review = summary_roles[3]["goal_review"]
    goal_evidence = {
        "verdict": goal_verdict, "reason": "Goal review not available." if goal_verdict == "missing" else gate_review["reason"],
        "evidence": [] if goal_verdict == "missing" else gate_review["evidence"],
        "role_id": "semantic-alignment", "context_hash": expected["context_hash"], "contract_hash": expected["contract_hash"],
    }
    evidence = {
        "process_invocation_id": "invoke-1", "invocation_completed": True, "termination_proved": True,
        "completed_roles_before": list(expected["completed_roles_before"]), "completed_roles": [r["role_id"] for r in RESULT_ROLES if r["role_id"] in completed_set],
        "attempted_roles": [r["role_id"] for r in RESULT_ROLES if r["role_id"] in attempted_set],
        "team_roles": [r["role_id"] for r in RESULT_ROLES], "team_run_status": run_status,
        "missing_outputs": copy.deepcopy(missing), "goal_review_required": True, "goal_acceptance": goal_evidence,
        "contract_hash": expected["contract_hash"],
        "team_run": {"run_id": "work-123-invoke-1", "template_id": expected["template_id"], "work_item_id": expected["work_item_id"],
                     "workflow_kind": expected["template_workflow_kind"], "status": run_status, "role_phases": phases,
                     "missing_outputs": copy.deepcopy(missing), "roles": summary_roles},
        "workflow_continuation": {"reason": "continue staged execution", "next_status": status},
    }
    return {"status": status, "returncode": 0, "summary": "synthetic", "evidence": evidence}, expected


class ResultAssessmentTests(unittest.TestCase):
    assess = staticmethod(orchestrator._bounded_result_assessment)

    def test_budget_reduce_regression_contract_is_present(self):
        self.assertTrue(callable(orchestrator._bounded_budget_reduce))

    def test_result_assessment_five_role_staged_goal_then_rollup_and_done(self):
        first, expected = result_assessment_fixture(["implementation", "test-runner"], ["implementation", "test-runner"], goal_verdict="missing")
        first_before = copy.deepcopy(first)
        assessment = self.assess(first, expected)
        self.assertEqual(assessment, {"decision": "continue_candidate", "reason": None, "new_completed_roles": ["implementation", "test-runner"]})
        self.assertEqual(first, first_before)
        second, expected2 = result_assessment_fixture(["implementation", "test-runner", "semantic-alignment"], ["implementation", "test-runner", "semantic-alignment"], goal_verdict="pass", status="queued", baseline=["implementation", "test-runner"])
        self.assertEqual(self.assess(second, expected2)["new_completed_roles"], ["semantic-alignment"])
        third, expected3 = result_assessment_fixture([role["role_id"] for role in RESULT_ROLES], [role["role_id"] for role in RESULT_ROLES], goal_verdict="pass", status="done", baseline=["implementation", "test-runner", "semantic-alignment"])
        final = self.assess(third, expected3)
        self.assertEqual(final, {"decision": "done_candidate", "reason": None, "new_completed_roles": ["code-review", "evidence-rollup"]})

    def test_result_assessment_invalid_expected_raises_and_result_corruption_stops(self):
        result, expected = result_assessment_fixture(["implementation", "test-runner"], ["implementation", "test-runner"])
        for field, value in (("source_id", "foreign"), ("context_hash", "bad"), ("goal_required", False)):
            changed = copy.deepcopy(expected)
            changed[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.assess(result, changed)
        fresh_with_baseline = copy.deepcopy(expected)
        fresh_with_baseline["completed_roles_before"] = ["implementation"]
        with self.assertRaises(ValueError):
            self.assess(result, fresh_with_baseline)
        for mutate in (
            lambda e: e["team_roles"].pop(),
            lambda e: e.update(goal_review_required=False),
            lambda e: e["missing_outputs"].update([("foreign", ["x"])]),
            lambda e: e["team_run"].update(template_id="foreign-template"),
            lambda e: e["team_run"].update(run_id="foreign-run"),
            lambda e: e["team_run"]["roles"][0].update(required_outputs=["weaker-output"]),
            lambda e: e["goal_acceptance"].update(contract_hash="c" * 64),
        ):
            changed = copy.deepcopy(result)
            mutate(changed["evidence"])
            self.assertEqual(self.assess(changed, expected), {"decision": "stop", "reason": "invalid_result", "new_completed_roles": []})

    def test_result_assessment_result_data_errors_and_zero_progress_are_stops(self):
        result, expected = result_assessment_fixture(["implementation", "test-runner"], ["implementation", "test-runner"])
        self.assertEqual(self.assess([], expected)["reason"], "invalid_result")
        cyclic = {"status": "ready", "returncode": 0, "summary": "x", "evidence": {}}
        cyclic["evidence"]["self"] = cyclic["evidence"]
        self.assertEqual(self.assess(cyclic, expected)["reason"], "invalid_result")
        no_progress, no_progress_expected = result_assessment_fixture([], [], status="ready")
        self.assertEqual(self.assess(no_progress, no_progress_expected)["reason"], "zero_progress")
        attempted_missing_gate, attempted_expected = result_assessment_fixture([], [], status="ready")
        attempted_missing_gate["evidence"]["attempted_roles"] = ["semantic-alignment"]
        self.assertEqual(self.assess(attempted_missing_gate, attempted_expected)["reason"], "invalid_result")
        uncertain = copy.deepcopy(result)
        uncertain["evidence"]["termination_proved"] = False
        self.assertEqual(self.assess(uncertain, expected)["reason"], "process_uncertain")
        inconsistent_done, done_expected = result_assessment_fixture(
            ["implementation", "test-runner"], ["implementation", "test-runner"], status="ready")
        inconsistent_done["status"] = "done"
        inconsistent_done["evidence"]["termination_proved"] = False
        self.assertEqual(self.assess(inconsistent_done, done_expected)["reason"], "invalid_result")
        failed, failed_expected = result_assessment_fixture([], [], status="blocked")
        failed["returncode"] = 3
        self.assertEqual(self.assess(failed, failed_expected)["reason"], "blocked")

    def test_result_assessment_malformed_continuation_and_executed_goal_failure(self):
        no_progress, expected = result_assessment_fixture([], [], status="ready")
        no_progress["evidence"]["workflow_continuation"]["extra"] = "bad"
        self.assertEqual(self.assess(no_progress, expected)["reason"], "invalid_result")
        failed_goal, failed_expected = result_assessment_fixture(
            ["implementation", "test-runner"],
            ["implementation", "test-runner", "semantic-alignment"],
            goal_verdict="fail",
        )
        evidence = failed_goal["evidence"]
        gate = evidence["team_run"]["roles"][3]
        gate["status"] = "blocked"
        gate["goal_review"] = {"verdict": "fail", "reason": "The plan is not met.", "evidence": ["synthetic failing review"]}
        evidence["goal_acceptance"].update(gate["goal_review"])
        evidence["team_run"]["missing_outputs"] = {
            role["role_id"]: list(role["required_outputs"])
            for role in RESULT_ROLES if role["role_id"] not in evidence["completed_roles"]
        }
        evidence["missing_outputs"] = copy.deepcopy(evidence["team_run"]["missing_outputs"])
        self.assertEqual(self.assess(failed_goal, failed_expected)["reason"], "goal_review_failed")

    def test_result_assessment_uses_full_accepted_goal_review_shape(self):
        passing, expected = result_assessment_fixture(
            ["implementation", "test-runner", "semantic-alignment"],
            ["implementation", "test-runner", "semantic-alignment"],
            goal_verdict="pass", status="queued", baseline=["implementation", "test-runner"],
        )
        passing["evidence"]["team_run"]["roles"][3]["goal_review"]["evidence"] = []
        passing["evidence"]["goal_acceptance"]["evidence"] = []
        self.assertEqual(self.assess(passing, expected)["reason"], "invalid_result")

    def test_result_assessment_malformed_continuation_and_executed_goal_failure(self):
        no_progress, expected = result_assessment_fixture([], [], status="ready")
        no_progress["evidence"]["workflow_continuation"]["extra"] = "bad"
        self.assertEqual(self.assess(no_progress, expected)["reason"], "invalid_result")
        failed_goal, failed_expected = result_assessment_fixture(
            ["implementation", "test-runner"],
            ["implementation", "test-runner", "semantic-alignment"],
            goal_verdict="fail",
        )
        evidence = failed_goal["evidence"]
        gate = evidence["team_run"]["roles"][3]
        gate["status"] = "blocked"
        gate["goal_review"] = {"verdict": "fail", "reason": "The plan is not met.", "evidence": ["synthetic failing review"]}
        evidence["goal_acceptance"].update(gate["goal_review"])
        evidence["team_run"]["missing_outputs"] = {
            role["role_id"]: list(role["required_outputs"])
            for role in RESULT_ROLES if role["role_id"] not in evidence["completed_roles"]
        }
        evidence["missing_outputs"] = copy.deepcopy(evidence["team_run"]["missing_outputs"])
        self.assertEqual(self.assess(failed_goal, failed_expected)["reason"], "goal_review_failed")

    def test_result_assessment_uses_full_accepted_goal_review_shape(self):
        passing, expected = result_assessment_fixture(
            ["implementation", "test-runner", "semantic-alignment"],
            ["implementation", "test-runner", "semantic-alignment"],
            goal_verdict="pass", status="queued", baseline=["implementation", "test-runner"],
        )
        passing["evidence"]["team_run"]["roles"][3]["goal_review"]["evidence"] = []
        passing["evidence"]["goal_acceptance"]["evidence"] = []
        self.assertEqual(self.assess(passing, expected)["reason"], "invalid_result")


def pins_fixture():
    return {
        "schema_version": 1,
        "kind": "atlas-local-supervisor-pins",
        "queue_path": "/work/queue.json",
        "runtime": {"checkout_path": "/work/runtime", "head": "a" * 40},
        "execution_checkouts": [{"checkout_path": "/work/repo", "head": "b" * 40, "entry_changes": []}],
        "inputs": [
            {"kind": "role_command_config", "path": "/work/config.json", "sha256": "1" * 64},
            {"kind": "team_template", "path": "/work/templates/a.json", "sha256": "2" * 64},
        ],
        "admitted_item_ids": ["item-a"],
        "item_closure": [
            {"item_id": "dep-b", "operation_id": "op-b", "execution_checkout": "/work/repo", "depends_on": [], "immutable_sha256": "3" * 64},
            {"item_id": "item-a", "operation_id": "op-a", "execution_checkout": "/work/repo", "depends_on": ["dep-b"], "immutable_sha256": "4" * 64},
        ],
        "template_source": {"mode": "directory", "path": "/work/templates", "candidates": ["/work/templates/a.json"]},
    }


class PinsDecodeTests(unittest.TestCase):
    decode = staticmethod(orchestrator._decode_cycle_pins)

    def encode(self, value):
        return json.dumps(value, separators=(",", ":")).encode("utf-8")

    def test_pins_decode_valid_complete_closure_returns_fresh_value(self):
        pins = pins_fixture()
        raw = self.encode(pins)
        decoded = self.decode(raw)
        self.assertEqual(decoded, pins)
        self.assertIsNot(decoded, pins)
        self.assertIsNot(decoded["item_closure"], pins["item_closure"])
        self.assertEqual(self.decode(raw), pins)

    def test_pins_decode_allows_shared_runtime_and_execution_checkout(self):
        pins = pins_fixture()
        pins["runtime"]["checkout_path"] = "/work/repo"
        self.assertEqual(self.decode(self.encode(pins)), pins)

    def test_pins_decode_strict_json_and_exact_shape(self):
        for raw in (b"[]", b"null", b"{} {}", b"\xff", b"{\"schema_version\":1,\"schema_version\":1}", b"{\"x\":NaN}", b"{\"x\":Infinity}"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.decode(raw)
        with self.assertRaises(ValueError): self.decode("{}")
        pins = pins_fixture()
        for bad in (
            {**pins, "unexpected": True},
            {key: value for key, value in pins.items() if key != "runtime"},
            {**pins, "schema_version": True},
            {**pins, "schema_version": 1.0},
            {**pins, "schema_version": 2},
            {**pins, "runtime": {**pins["runtime"], "extra": 1}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError): self.decode(self.encode(bad))

    def test_pins_decode_path_digest_order_and_template_mapping_refuse(self):
        base = pins_fixture()
        mutations = (
            lambda p: p.update(queue_path="/work/../queue.json"),
            lambda p: p["runtime"].update(head="A" * 40),
            lambda p: p["inputs"].__setitem__(0, {**p["inputs"][0], "path":"/work/has*glob"}),
            lambda p: p["inputs"].reverse(),
            lambda p: p["inputs"].__setitem__(1, {**p["inputs"][1], "sha256":p["inputs"][0]["sha256"]}),
            lambda p: p["template_source"].update(candidates=["/work/templates/z.json", "/work/templates/a.json"]),
            lambda p: p["template_source"].update(candidates=["/work/templates/other.json"]),
            lambda p: p["template_source"].update(mode="file", path="/work/templates/a.json", candidates=["/work/templates/other.json"]),
        )
        for mutate in mutations:
            bad = copy.deepcopy(base)
            mutate(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError): self.decode(self.encode(bad))

    def test_pins_decode_rejects_dangling_cyclic_and_irrelevant_closure(self):
        for dependency_change in (
            ["missing"],
            ["item-a"],
            [],
        ):
            bad = pins_fixture()
            bad["item_closure"][1]["depends_on"] = dependency_change
            if dependency_change == []:
                bad["item_closure"][0]["item_id"] = "z-unreachable"
            with self.subTest(dependencies=dependency_change), self.assertRaises(ValueError): self.decode(self.encode(bad))
        cycle = pins_fixture()
        cycle["item_closure"][0]["depends_on"] = ["item-a"]
        cycle["item_closure"][1]["depends_on"] = ["dep-b"]
        with self.assertRaises(ValueError): self.decode(self.encode(cycle))

    def test_pins_decode_accepts_long_finite_dependency_chain_and_rejects_deep_cycle(self):
        pins = pins_fixture()
        count = 1300
        pins["item_closure"] = [
            {"item_id": f"item-{index:04d}", "operation_id": f"operation-{index:04d}",
             "execution_checkout": "/work/repo",
             "depends_on": [f"item-{index - 1:04d}"] if index else [],
             "immutable_sha256": hashlib.sha256(str(index).encode()).hexdigest()}
            for index in range(count)
        ]
        pins["admitted_item_ids"] = [f"item-{count - 1:04d}"]
        decoded = self.decode(self.encode(pins))
        self.assertEqual(len(decoded["item_closure"]), count)
        self.assertEqual(decoded["admitted_item_ids"], [f"item-{count - 1:04d}"])

        cyclic = copy.deepcopy(pins)
        cyclic["item_closure"][0]["depends_on"] = [f"item-{count - 1:04d}"]
        with self.assertRaises(ValueError):
            self.decode(self.encode(cyclic))

    def test_pins_decode_handles_shared_dense_dag_without_enumerating_paths(self):
        pins = pins_fixture()
        count = 36
        pins["item_closure"] = [
            {"item_id": f"node-{index:02d}", "operation_id": f"dense-op-{index:02d}",
             "execution_checkout": "/work/repo",
             "depends_on": [f"node-{prior:02d}" for prior in range(index)],
             "immutable_sha256": hashlib.sha256(f"dense-{index}".encode()).hexdigest()}
            for index in range(count)
        ]
        pins["admitted_item_ids"] = [f"node-{count - 1:02d}"]
        decoded = self.decode(self.encode(pins))
        self.assertEqual(len(decoded["item_closure"]), count)
        self.assertEqual(sum(len(node["depends_on"]) for node in decoded["item_closure"]), count * (count - 1) // 2)

    def test_pins_decode_entry_state_and_declared_file_consistency(self):
        pins = pins_fixture()
        entry = {"path": "src/main.py", "index_sha256": "5" * 64, "worktree_sha256": "6" * 64,
                 "index_state": "modified", "worktree_state": "modified"}
        pins["execution_checkouts"][0]["entry_changes"] = [entry]
        pins["inputs"].append({"kind": "entry_file", "path": "/work/repo/src/main.py", "sha256": "6" * 64})
        pins["inputs"].sort(key=lambda item: item["path"])
        self.assertEqual(self.decode(self.encode(pins)), pins)
        for mutation in (
            lambda p: p["execution_checkouts"][0]["entry_changes"][0].update(index_sha256=None),
            lambda p: p["execution_checkouts"][0]["entry_changes"][0].update(worktree_sha256=None),
            lambda p: next(item for item in p["inputs"] if item["kind"] == "entry_file").update(sha256="8" * 64),
            lambda p: p["inputs"].pop(0),
            lambda p: p["execution_checkouts"][0]["entry_changes"][0].update(index_state=[]),
        ):
            bad = copy.deepcopy(pins)
            mutation(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError): self.decode(self.encode(bad))


def receipt_event(seq=0, *, prior=None, elapsed=0.0, counters=None):
    queue_path = "/work/queue.json"
    return {
        "schema_version": 1, "kind": "atlas-local-supervisor-event", "queue_path": queue_path,
        "queue_key": hashlib.sha256(queue_path.encode()).hexdigest(), "cycle_id": "c" * 32,
        "seq": seq, "event": "opened", "elapsed_seconds": elapsed,
        "prior_event_acknowledged": prior, "initialization_ack": "acknowledged",
        "pins_sha256": "a" * 64, "admitted_fingerprints": {"item-1": "b" * 64},
        "limits": {"max_steps": 3, "max_claims": 2, "max_roles": 5, "role_max": 3,
                   "cycle_seconds": 30.0, "worker_timeout_seconds": 60.0,
                   "worker_termination_grace_seconds": 2.0, "stop_file": "/work/stop.flag"},
        "counters": counters or {"steps": 0, "claims_reserved": 0, "roles_reserved": 0, "observed_completed_roles": 0},
        "operation_id": None, "source_id": None, "claim_key": None, "invocation_id": None,
        "effects": {name: {"attempted": False, "ack": "not_attempted"} for name in ("claim", "launch", "result")},
        "result_sha256": None, "stored_result_sha256": None, "controller_reason": None,
        "terminal_outcome": None, "unresolved": False,
    }


class ReceiptDecodeTests(unittest.TestCase):
    decode = staticmethod(orchestrator._decode_cycle_receipt)

    def line(self, value):
        return json.dumps(value, separators=(",", ":"), allow_nan=True).encode("utf-8") + b"\n"

    def test_receipt_decode_preserves_ack_observations_and_returns_fresh_events(self):
        first = receipt_event()
        second = receipt_event(1, prior=0, elapsed=2.5, counters={"steps": 1, "claims_reserved": 1, "roles_reserved": 0, "observed_completed_roles": 0})
        second["effects"]["claim"] = {"attempted": False, "ack": "pending"}
        second["effects"]["result"] = {"attempted": True, "ack": "unknown"}
        raw = self.line(first) + self.line(second)
        first_before = copy.deepcopy(first)
        decoded = self.decode(raw)
        self.assertEqual(decoded, [first, second])
        self.assertIsNot(decoded[0], first)
        self.assertEqual(decoded[1]["effects"]["claim"]["ack"], "pending")
        self.assertEqual(decoded[1]["effects"]["result"]["ack"], "unknown")
        decoded[0]["counters"]["steps"] = 99
        self.assertEqual(first, first_before)

    def test_receipt_decode_requires_strict_newline_jsonl(self):
        valid = self.line(receipt_event())
        for raw in (b"", valid[:-1], valid.replace(b"\n", b"\r\n"), valid + b" \n", valid + b"\n", b"\xff\n", b"{\"x\":NaN}\n", b"{\"x\":Infinity}\n", b"{\"x\":1,\"x\":2}\n"):
            with self.subTest(raw=raw), self.assertRaises(ValueError): self.decode(raw)
        with self.assertRaises(ValueError): self.decode("{}\n")

    def test_receipt_decode_rejects_exact_shape_types_and_lexical_values(self):
        valid = receipt_event()
        bad_events = []
        for mutate in (
            lambda e: e.pop("unresolved"),
            lambda e: e.update(extra="no"),
            lambda e: e.update(schema_version=True),
            lambda e: e.update(schema_version=1.0),
            lambda e: e.update(schema_version=2),
            lambda e: e.update(seq=True),
            lambda e: e.update(event="mystery"),
            lambda e: e.update(queue_path="/work/../queue.json"),
            lambda e: e.update(queue_key="0" * 64),
            lambda e: e.update(cycle_id="C" * 32),
            lambda e: e.update(pins_sha256="z" * 64),
            lambda e: e.update(initialization_ack="pending"),
            lambda e: e.update(elapsed_seconds=float("inf")),
            lambda e: e.update(elapsed_seconds=True),
            lambda e: e.update(admitted_fingerprints={}),
            lambda e: e.update(admitted_fingerprints={"": "b" * 64}),
            lambda e: e["limits"].update(max_steps=True),
            lambda e: e["limits"].update(role_max=101),
            lambda e: e["limits"].update(cycle_seconds=float("nan")),
            lambda e: e["limits"].update(stop_file="relative/path"),
            lambda e: e["counters"].update(steps=True),
            lambda e: e["counters"].update(observed_completed_roles=1),
            lambda e: e["effects"]["claim"].update(ack="mystery"),
            lambda e: e["effects"]["claim"].update(ack="pending", attempted=True),
            lambda e: e.update(result_sha256="bad"),
            lambda e: e.update(controller_reason="unknown"),
            lambda e: e.update(terminal_outcome="unknown"),
            lambda e: e.update(unresolved=1),
        ):
            bad = copy.deepcopy(valid)
            mutate(bad)
            bad_events.append(bad)
        for bad in bad_events:
            with self.subTest(event=bad), self.assertRaises(ValueError): self.decode(self.line(bad))

    def test_receipt_decode_enforces_identity_sequence_and_monotone_bounds(self):
        first = receipt_event(elapsed=1.0, counters={"steps": 1, "claims_reserved": 0, "roles_reserved": 0, "observed_completed_roles": 0})
        second = receipt_event(1, prior=0, elapsed=2.0, counters={"steps": 2, "claims_reserved": 1, "roles_reserved": 2, "observed_completed_roles": 1})
        self.assertEqual(len(self.decode(self.line(first) + self.line(second))), 2)
        for mutate in (
            lambda events: events[0].update(seq=1),
            lambda events: events[1].update(seq=3),
            lambda events: events[1].update(prior_event_acknowledged=None),
            lambda events: events[1].update(queue_path="/work/other.json", queue_key=hashlib.sha256(b"/work/other.json").hexdigest()),
            lambda events: events[1].update(cycle_id="d" * 32),
            lambda events: events[1].update(pins_sha256="e" * 64),
            lambda events: events[1].update(admitted_fingerprints={"item-2": "f" * 64}),
            lambda events: events[1]["limits"].update(max_claims=4),
            lambda events: events[1].update(elapsed_seconds=0.5),
            lambda events: events[1]["counters"].update(steps=0),
            lambda events: events[1]["counters"].update(claims_reserved=3),
            lambda events: events[1]["counters"].update(observed_completed_roles=3),
        ):
            events = [copy.deepcopy(first), copy.deepcopy(second)]
            mutate(events)
            with self.subTest(events=events), self.assertRaises(ValueError): self.decode(self.line(events[0]) + self.line(events[1]))



if __name__ == "__main__":
    unittest.main()
