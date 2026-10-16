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




class CycleAdapterHarness:
    """In-memory public-seam doubles; never runs a command or opens a queue."""
    def __init__(self, *, ids=None, role_max=1, max_roles=8, max_claims=10, max_steps=20):
        self.ids = ids or ["work/123"]
        self.rows = {sid: {"id": sid, "operation_id": "op-" + sid.split("/")[-1], "status": "ready"} for sid in self.ids}
        self.dependencies = {}
        self.trace, self.events, self.frames, self.results, self.allowances = [], [], [], [], []
        self.guard_operations = []
        self.hooks = {}
        self.now, self.cancelled = 100.0, False
        self.claim_count = self.worker_count = self.record_count = self.load_count = self.ready_count = self.release_count = self.close_count = 0
        self.claim_none = False
        self.fail_event = None
        self.fail_after_event = False
        self.worker_transform = None
        self.guard_transform = None
        self.inputs = {"queue_path": "/synthetic/queue.json", "pins_path": "/synthetic/pins.json",
                       "pins_raw_sha256": "a" * 64, "cycle_id": "b" * 32, "entry_monotonic": 100.0,
                       "limits": {"max_steps": max_steps, "max_claims": max_claims, "max_roles": max_roles,
                                  "role_max": role_max, "cycle_seconds": 30.0, "worker_timeout_seconds": 5.0,
                                  "worker_termination_grace_seconds": 0.0, "stop_file": "/synthetic/stop"},
                       "admitted_item_ids": sorted(self.ids), "progress_by_item": {}}
        self.provider = self.Provider(self)
        self.journal = self.Journal(self)
        self.cancellation = self.Cancellation(self)

    def hit(self, label):
        self.trace.append(label)
        callback = self.hooks.get(label)
        if callback:
            callback(self)

    def clock(self):
        return self.now

    def expectation(self, sid):
        _, expected = result_assessment_fixture([], [])
        expected.update(source_id=sid, work_item_id=sid, operation_id=self.rows[sid]["operation_id"])
        progress = self.inputs["progress_by_item"][sid]
        expected.update(run_id=progress["run_id"], completed_roles_before=copy.deepcopy(progress["completed_roles"]))
        return expected

    def guard(self, checkpoint, operation):
        self.hit("guard:" + checkpoint)
        if checkpoint == "entry":
            self.assert_empty = self.inputs["progress_by_item"] == {}
            self.inputs["progress_by_item"].update({sid: {"run_id": None, "completed_roles": []} for sid in self.ids})
        assert operation is None or type(operation) is dict
        self.guard_operations.append((checkpoint, copy.deepcopy(operation)))
        frame = {"changed": False, "reason": None, "head_changed": False,
                 "trusted_expectation": None if operation is None else self.expectation(operation["source_id"])}
        if self.guard_transform:
            frame = self.guard_transform(self, checkpoint, frame)
        self.frames.append((checkpoint, copy.deepcopy(frame)))
        return frame

    def worker_factory(self, allowance):
        self.hit("factory")
        self.allowances.append(allowance)
        return self.Worker(self, allowance)

    def run(self):
        return orchestrator._run_bounded_cycle(self.inputs, provider=self.provider,
            worker_factory=self.worker_factory, monotonic=self.clock,
            cancellation=self.cancellation, journal=self.journal, guard=self.guard)

    class Cancellation:
        def __init__(self, h): self.h = h
        def is_set(self):
            self.h.hit("cancel")
            return self.h.cancelled

    class Store:
        path = Path("/synthetic/queue.json")
        def __init__(self, h): self.h = h
        def load(self):
            self.h.load_count += 1
            self.h.hit("load")
            return {"work_items": copy.deepcopy(list(self.h.rows.values()))}

    class Provider:
        claimed_by = "synthetic-controller"
        def __init__(self, h):
            self.h, self.store = h, CycleAdapterHarness.Store(h)
        def project(self, item, by_id):
            sid = item["id"]
            ready = item["status"] in {"ready", "queued"} and all(
                by_id[dep]["status"] == "done" for dep in self.h.dependencies.get(sid, []))
            return orchestrator.atlas_work_items.OperationState(
                operation_id=item["operation_id"], source_type="atlas_work_item", source_id=sid,
                title="Synthetic " + sid, state=item["status"], ready=ready,
                metadata={"workflow_kind": "work-item", "team_template": "work-item-change-lifecycle"})
        def ready_operations(self):
            self.h.ready_count += 1
            self.h.hit("ready")
            return [op for row in self.h.rows.values() if (op := self.project(row, self.h.rows)).ready]
        def claim(self, operation):
            self.h.claim_count += 1
            self.h.hit("claim")
            if self.h.claim_none:
                return None
            row = self.h.rows[operation.source_id]
            row["claim"] = {"operation": copy.deepcopy(operation.to_dict()), "claimed_by": self.claimed_by,
                            "claimed_at": "synthetic-" + str(self.h.claim_count), "pid": 0}
            row["status"] = "running"
            self.h.hit("claim_applied")
            return self.project(row, self.h.rows)
        def record_result(self, operation, result):
            self.h.record_count += 1
            self.h.hit("record")
            row = self.h.rows[operation.source_id]
            row["result"] = copy.deepcopy(result.to_dict())
            row["status"] = result.status
            if result.status in {"ready", "queued"}:
                row.setdefault("previous_claims", []).append(row.pop("claim"))
            if ("process_uncertainty" in row and type(result.evidence) is dict
                and result.evidence.get("process_invocation_id") == row["process_uncertainty"]["invocation_id"]
                and result.evidence.get("invocation_completed") is True and result.evidence.get("termination_proved") is True):
                row["process_uncertainty"]["status"] = "resolved"
            self.h.hit("record_applied")

    class Worker:
        def __init__(self, h, allowance): self.h, self.allowance = h, allowance
        def run(self, operation, path, *, cancel_event):
            h = self.h
            h.worker_count += 1
            h.hit("worker")
            h.held_operation = operation
            assert path == h.provider.store.path
            assert cancel_event.is_set() is False
            sid = operation.source_id
            baseline = h.inputs["progress_by_item"][sid]["completed_roles"]
            previous = set(baseline)
            new = [r["role_id"] for r in RESULT_ROLES if r["role_id"] not in previous][:self.allowance]
            completed = [r["role_id"] for r in RESULT_ROLES if r["role_id"] in previous or r["role_id"] in new]
            raw, _ = result_assessment_fixture(completed, completed,
                goal_verdict="pass" if "semantic-alignment" in completed else "missing",
                status="done" if len(completed) == len(RESULT_ROLES) else "ready", baseline=baseline)
            run_id = h.inputs["progress_by_item"][sid]["run_id"] or orchestrator.atlas_work_items.safe_id(sid) + "-invoke-1"
            raw["evidence"]["team_run"].update(run_id=run_id, work_item_id=sid)
            raw["evidence"]["process_invocation_id"] = "invoke-1" if not baseline else "invoke-" + str(h.worker_count)
            h.rows[sid]["process_uncertainty"] = {"status": "unresolved", "invocation_id": raw["evidence"]["process_invocation_id"]}
            if h.worker_transform:
                raw = h.worker_transform(h, raw, cancel_event)
            h.hit("worker_return")
            result = orchestrator.atlas_work_items.OperationResult(**raw)
            h.results.append((result, copy.deepcopy(result.to_dict())))
            return result

    class Journal:
        PATCH = {"event", "elapsed_seconds", "counters", "operation_id", "source_id", "claim_key", "invocation_id",
                 "effects", "result_sha256", "stored_result_sha256", "controller_reason", "terminal_outcome", "unresolved"}
        def __init__(self, h): self.h, self.poisoned, self.lines = h, False, []
        def acquire_and_open(self, patch):
            self.h.hit("open")
            self.append(patch)
        def append(self, patch):
            h = self.h
            assert not self.poisoned
            assert set(patch) == self.PATCH
            if patch["event"] == "terminal" and h.events and h.events[-1]["event"] in {"claim_settled", "claim_not_acquired"}:
                previous = h.events[-1]
                for key in ("operation_id", "source_id", "claim_key", "invocation_id", "result_sha256", "stored_result_sha256", "effects"):
                    assert patch[key] == previous[key], "terminal erased a settled observation: " + key
                assert 0 <= patch["counters"]["steps"] - previous["counters"]["steps"] <= 1
                assert all(patch["counters"][key] == previous["counters"][key]
                    for key in ("claims_reserved", "roles_reserved", "observed_completed_roles"))
            h.hit("journal:" + patch["event"])
            fail = h.fail_event == patch["event"]
            if fail and not h.fail_after_event:
                self.poisoned = True
                raise OSError("synthetic receipt acknowledgment loss")
            h.events.append(copy.deepcopy(patch))
            seq = len(self.lines)
            owned = {"schema_version": 1, "kind": "atlas-local-supervisor-event",
                "queue_path": h.inputs["queue_path"], "queue_key": hashlib.sha256(h.inputs["queue_path"].encode()).hexdigest(),
                "cycle_id": h.inputs["cycle_id"], "seq": seq, "prior_event_acknowledged": seq - 1 if seq else None,
                "initialization_ack": "acknowledged", "pins_sha256": h.inputs["pins_raw_sha256"],
                "admitted_fingerprints": {sid: "c" * 64 for sid in h.ids}, "limits": copy.deepcopy(h.inputs["limits"])}
            self.lines.append((json.dumps(owned | patch, sort_keys=True) + "\n").encode())
            if fail:
                self.poisoned = True
                raise OSError("synthetic readable tail without acknowledgment")
        def close(self, patch):
            self.h.close_count += 1
            assert patch["event"] == "terminal" and patch["unresolved"] is False
            self.append(patch)
            closed = copy.deepcopy(patch)
            closed["event"] = "closed"
            self.append(closed)
            self.h.hit("close_ack")
            return (hashlib.sha256(self.h.inputs["queue_path"].encode()).hexdigest(), self.h.inputs["cycle_id"],
                    hashlib.sha256(self.lines[-1]).hexdigest())
        def release(self):
            self.h.release_count += 1
            self.h.hit("release")


class CycleAdapterTests(unittest.TestCase):
    def assert_resolved(self, h, result):
        self.assertFalse(result["unresolved"])
        self.assertIsNotNone(result["closure_witness"])
        self.assertEqual(result["closure_witness"][2], hashlib.sha256(h.journal.lines[-1]).hexdigest())
        self.assertEqual(h.release_count, 1)
        self.assertEqual(set(result), {"terminal_outcome", "unresolved", "counters", "elapsed_seconds", "closure_witness", "progress_by_item", "failure"})
        for returned, original in h.results:
            self.assertEqual(returned.to_dict(), original)

    def test_cycle_adapter_staged_five_roles_progress_after_ack_then_goal_and_done(self):
        h = CycleAdapterHarness()
        progress_at_settlement = []
        h.hooks["journal:claim_settled"] = lambda h: progress_at_settlement.append(copy.deepcopy(h.inputs["progress_by_item"]))
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["terminal_outcome"], "completed")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count, h.load_count), (5, 5, 5, 10))
        self.assertEqual(result["counters"], {"steps": 6, "claims_reserved": 5, "roles_reserved": 5, "observed_completed_roles": 5})
        self.assertEqual(progress_at_settlement[0]["work/123"], {"run_id": None, "completed_roles": []})
        self.assertEqual(progress_at_settlement[1]["work/123"]["completed_roles"], ["implementation"])
        self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], sorted(r["role_id"] for r in RESULT_ROLES))
        held = [f for checkpoint, f in h.frames if checkpoint == "after_claim"]
        self.assertIsNone(held[0]["trusted_expectation"]["run_id"])
        self.assertEqual(held[1]["trusted_expectation"]["run_id"], "work-123-invoke-1")
        self.assertEqual(held[0]["trusted_expectation"]["completed_roles_before"], [])
        self.assertEqual(h.allowances, [1] * 5)
        self.assertEqual([p["event"] for p in h.events][-2:], ["terminal", "closed"])

    def test_cycle_adapter_dependency_chain_reprojects_and_excludes_new_queue_item(self):
        h = CycleAdapterHarness(ids=["work/123", "work/456"], role_max=5, max_roles=20)
        h.dependencies["work/456"] = ["work/123"]
        h.rows["unadmitted"] = {"id": "unadmitted", "operation_id": "op-foreign", "status": "ready"}
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["terminal_outcome"], "completed")
        self.assertEqual((h.claim_count, h.worker_count), (2, 2))
        self.assertEqual([p["source_id"] for p in h.events if p["event"] == "claimed"], ["work/123", "work/456"])
        self.assertEqual(h.rows["unadmitted"]["status"], "ready")

    def test_cycle_adapter_reoffered_completed_item_cannot_replay_or_starve_unfinished_item(self):
        h = CycleAdapterHarness(ids=["work/123", "work/456"], role_max=5, max_roles=20)
        accepted_first = []
        def reoffer_completed(h):
            if h.worker_count:
                h.rows["work/123"]["status"] = "ready"
                accepted_first.append(copy.deepcopy(h.inputs["progress_by_item"]["work/123"]))
        h.hooks["ready"] = reoffer_completed
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["terminal_outcome"], "completed")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (2, 2, 2))
        self.assertEqual([p["source_id"] for p in h.events if p["event"] == "claim_intent"], ["work/123", "work/456"])
        self.assertEqual(result["counters"], {"steps": 3, "claims_reserved": 2, "roles_reserved": 10, "observed_completed_roles": 10})
        self.assertTrue(accepted_first)
        self.assertTrue(all(record == result["progress_by_item"]["work/123"] for record in accepted_first))
        self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], sorted(role["role_id"] for role in RESULT_ROLES))

    def test_cycle_adapter_trusted_complete_resume_is_skipped_before_claim_reservation(self):
        for remaining in (False, True):
            with self.subTest(remaining=remaining):
                ids = ["work/123", "work/456"] if remaining else ["work/123"]
                h = CycleAdapterHarness(ids=ids, role_max=5, max_steps=3 if remaining else 1)
                complete = {"run_id": "accepted-prior-run", "completed_roles": sorted(role["role_id"] for role in RESULT_ROLES)}
                def initialize_complete(h, point, frame):
                    if point == "entry":
                        h.inputs["progress_by_item"]["work/123"] = copy.deepcopy(complete)
                    return frame
                h.guard_transform = initialize_complete
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["terminal_outcome"], "completed")
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (int(remaining),) * 3)
                self.assertEqual(result["progress_by_item"]["work/123"], complete)
                self.assertEqual(result["counters"]["claims_reserved"], int(remaining))
                self.assertEqual(result["counters"]["roles_reserved"], 5 * int(remaining))
                self.assertEqual(result["counters"]["observed_completed_roles"], 5 * int(remaining))
                self.assertEqual([p["source_id"] for p in h.events if p["event"] == "claim_intent"], ["work/456"] if remaining else [])
                self.assertNotIn("claim", h.rows["work/123"])
                self.assertNotIn("result", h.rows["work/123"])

    def test_cycle_adapter_elapsed_overflow_retains_finite_evidence_and_held_settlement(self):
        import math
        for mode in ("before_effect", "returned", "returned_uncertain"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness(ids=["work/123", "work/456"])
                h.inputs["entry_monotonic"] = -1e308
                h.now = 1e308 if mode == "before_effect" else -1e308
                if mode != "before_effect":
                    h.hooks["worker_return"] = lambda h: setattr(h, "now", 1e308)
                if mode == "returned_uncertain":
                    def uncertain(h, raw, token):
                        raw["status"] = "blocked"
                        raw["evidence"]["invocation_completed"] = False
                        return raw
                    h.worker_transform = uncertain
                result = h.run()
                self.assertEqual(h.release_count, 1)
                self.assertTrue(math.isfinite(result["elapsed_seconds"]))
                self.assertEqual(result["elapsed_seconds"], 0.0)
                self.assertTrue(all(math.isfinite(p["elapsed_seconds"]) and p["elapsed_seconds"] == 0.0 for p in h.events))
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (0, 0, 0) if mode == "before_effect" else (1, 1, 1))
                self.assertTrue(all(not p["completed_roles"] and p["run_id"] is None for p in result["progress_by_item"].values()))
                if mode == "returned_uncertain":
                    self.assertTrue(result["unresolved"])
                    self.assertIsNone(result["closure_witness"])
                    self.assertEqual(result["failure"], "process_uncertain")
                    self.assertEqual(h.rows["work/123"]["process_uncertainty"]["status"], "unresolved")
                else:
                    self.assert_resolved(h, result)
                    self.assertEqual(result["failure"], "invalid_result")
                if mode != "before_effect":
                    self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
                    self.assertEqual(h.rows["work/123"]["process_uncertainty"]["status"], "unresolved" if mode == "returned_uncertain" else "resolved")
                orchestrator._decode_cycle_receipt(b"".join(h.journal.lines))

    def test_cycle_adapter_no_work_and_competing_none_claim_consume_finite_budgets(self):
        h = CycleAdapterHarness()
        h.rows["work/123"]["status"] = "blocked"
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["terminal_outcome"], "no_work")
        self.assertEqual((h.ready_count, h.claim_count, h.worker_count), (1, 0, 0))
        h = CycleAdapterHarness(max_claims=2)
        h.claim_none = True
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["terminal_outcome"], "budget_stop")
        self.assertEqual(result["counters"], {"steps": 2, "claims_reserved": 2, "roles_reserved": 0, "observed_completed_roles": 0})
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (2, 0, 0))

    def test_cycle_adapter_partial_last_role_reservation_and_last_step_claim(self):
        h = CycleAdapterHarness(role_max=3, max_roles=4, max_steps=2, max_claims=2)
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(h.allowances, [3, 1])
        self.assertEqual(result["counters"], {"steps": 2, "claims_reserved": 2, "roles_reserved": 4, "observed_completed_roles": 4})
        self.assertEqual(result["terminal_outcome"], "budget_stop")
        self.assertIn("semantic-alignment", result["progress_by_item"]["work/123"]["completed_roles"])
        self.assertNotIn("evidence-rollup", result["progress_by_item"]["work/123"]["completed_roles"])

    def test_cycle_adapter_terminal_retains_settled_observations_after_each_budget_exhaustion(self):
        for limit in ("max_steps", "max_claims", "max_roles"):
            with self.subTest(limit=limit):
                h = CycleAdapterHarness(**{limit: 1})
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["failure"], "budget_stop")
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 1, 1))
                settled = next(p for p in h.events if p["event"] == "claim_settled")
                terminal = h.events[-2]
                self.assertEqual(terminal["event"], "terminal")
                self.assertEqual(terminal["counters"], settled["counters"])
                for key in ("operation_id", "source_id", "claim_key", "invocation_id", "result_sha256", "stored_result_sha256", "effects"):
                    self.assertEqual(terminal[key], settled[key])
                self.assertEqual(result["progress_by_item"]["work/123"],
                    {"run_id": "work-123-invoke-1", "completed_roles": ["implementation"]})

    def test_cycle_adapter_terminal_retains_acknowledged_unacquired_claim_after_budget_stop(self):
        h = CycleAdapterHarness(max_claims=1)
        h.claim_none = True
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["failure"], "budget_stop")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 0, 0))
        previous, terminal = h.events[-3], h.events[-2]
        self.assertEqual(previous["event"], "claim_not_acquired")
        self.assertEqual(terminal["counters"], previous["counters"])
        self.assertEqual(terminal["source_id"], "work/123")
        self.assertEqual(terminal["effects"], previous["effects"])
        self.assertEqual(terminal["effects"]["claim"], {"attempted": True, "ack": "acknowledged"})
        self.assertIsNone(terminal["claim_key"])
        self.assertEqual(result["progress_by_item"]["work/123"], {"run_id": None, "completed_roles": []})

    def test_cycle_adapter_terminal_preserves_settlement_when_next_reservation_or_guard_refuses(self):
        for mode in ("guard", "cancel", "clock"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness()
                def progressed():
                    return bool(h.inputs["progress_by_item"].get("work/123", {}).get("completed_roles"))
                if mode == "guard":
                    def changed(h, point, frame):
                        if point == "before_step" and progressed():
                            frame.update(changed=True, reason="input_changed", trusted_expectation=None)
                        return frame
                    h.guard_transform = changed
                elif mode == "cancel":
                    h.hooks["cancel"] = lambda h: setattr(h, "cancelled", progressed())
                else:
                    h.clock = lambda: float("nan") if progressed() else h.now
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["failure"], {"guard": "input_changed", "cancel": "stop", "clock": "invalid_result"}[mode])
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 1, 1))
                self.assertEqual(h.ready_count, 1)
                settled = next(p for p in h.events if p["event"] == "claim_settled")
                terminal = h.events[-2]
                for key in ("operation_id", "source_id", "claim_key", "invocation_id", "result_sha256", "stored_result_sha256", "effects"):
                    self.assertEqual(terminal[key], settled[key])
                self.assertEqual(terminal["counters"]["steps"], settled["counters"]["steps"] + (mode == "guard"))
                self.assertTrue(math.isfinite(result["elapsed_seconds"]))
                self.assertEqual(result["progress_by_item"]["work/123"],
                    {"run_id": "work-123-invoke-1", "completed_roles": ["implementation"]})
                self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])

    def test_cycle_adapter_stop_before_claim_and_stop_after_claim_no_launch_settlement(self):
        h = CycleAdapterHarness()
        h.cancelled = True
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (0, 0, 0))
        self.assertEqual(result["terminal_outcome"], "cancelled")
        for point in ("claim_applied", "journal:launch_intent", "factory"):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: setattr(h, "cancelled", True)
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual((h.claim_count, h.worker_count, h.record_count, h.load_count), (1, 0, 1, 2))
                self.assertEqual(result["progress_by_item"]["work/123"], {"run_id": None, "completed_roles": []})
                self.assertEqual(result["terminal_outcome"], "cancelled")
                self.assertEqual(h.rows["work/123"]["result"]["evidence"], {"supervisor_no_launch": True})
                self.assertIsNone(h.events[-1]["invocation_id"])
                self.assertEqual(h.events[-1]["effects"]["launch"], {"attempted": False, "ack": "not_attempted"})
                self.assertEqual(result["counters"]["roles_reserved"], 0 if point == "claim_applied" else 1)

    def test_cycle_adapter_preclaim_intent_stop_does_not_attempt_or_repair_claim(self):
        h = CycleAdapterHarness()
        h.hooks["journal:claim_intent"] = lambda h: setattr(h, "cancelled", True)
        result = h.run()
        self.assertTrue(result["unresolved"])
        self.assertIsNone(result["closure_witness"])
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (0, 0, 0))
        self.assertEqual(result["counters"]["claims_reserved"], 1)
        self.assertEqual(h.events[-1]["effects"]["claim"], {"attempted": False, "ack": "pending"})

    def test_cycle_adapter_original_entry_deadline_charges_fake_queue_wait(self):
        for point in ("ready", "load"):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: setattr(h, "now", 200.0)
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["terminal_outcome"], "cancelled")
                self.assertEqual(result["failure"], "deadline")
                self.assertEqual(h.worker_count, 0)
                self.assertEqual(result["elapsed_seconds"], 100.0)
                self.assertEqual(h.record_count, 1 if point == "load" else 0)

    def test_cycle_adapter_token_cancels_held_worker_and_preserves_original_uncertainty(self):
        h = CycleAdapterHarness()
        def held_stop(h, raw, token):
            h.now = 200.0
            self.assertTrue(token.is_set())
            raw["status"] = "blocked"
            raw["evidence"].update(invocation_completed=False, termination_proved=True)
            return raw
        h.worker_transform = held_stop
        result = h.run()
        self.assertTrue(result["unresolved"])
        self.assertEqual(result["failure"], "process_uncertain")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count, h.load_count), (1, 1, 1, 2))
        self.assertIsNone(result["closure_witness"])
        self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
        self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_applied_claim_or_result_lost_ack_never_replayed_or_read_back_as_ack(self):
        for point, reason, expected_loads in (("claim_applied", "claim_unknown", 0), ("record_applied", "result_unknown", 1)):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: (_ for _ in ()).throw(OSError("synthetic lost acknowledgment"))
                result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual(result["failure"], reason)
                self.assertEqual(h.claim_count, 1)
                self.assertEqual(h.load_count, expected_loads)
                self.assertEqual(h.record_count, 1 if point == "record_applied" else 0)
                self.assertIsNone(result["closure_witness"])
                self.assertEqual(h.release_count, 1)
                self.assertEqual(h.events[-1]["effects"]["result" if point == "record_applied" else "claim"]["ack"], "unknown")

    def test_cycle_adapter_worker_exception_is_launch_unknown_without_invented_result(self):
        h = CycleAdapterHarness()
        h.hooks["worker"] = lambda h: (_ for _ in ()).throw(OSError("unknown held process"))
        result = h.run()
        self.assertEqual(result["failure"], "launch_unknown")
        self.assertTrue(result["unresolved"])
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 1, 0))
        self.assertIsNone(h.events[-1]["result_sha256"])
        self.assertIsNone(h.events[-1]["invocation_id"])

    def test_cycle_adapter_receipt_failure_every_transition_has_no_repair_write(self):
        events = ("opened", "step_started", "claim_intent", "claimed", "launch_intent", "worker_returned",
                  "result_intent", "result_acknowledged", "claim_settled", "terminal", "closed")
        for event in events:
            for readable_tail in (False, True):
                with self.subTest(event=event, readable_tail=readable_tail):
                    h = CycleAdapterHarness()
                    h.fail_event, h.fail_after_event = event, readable_tail
                    result = h.run()
                    self.assertTrue(result["unresolved"])
                    self.assertEqual(result["failure"], "receipt_unknown")
                    self.assertIsNone(result["closure_witness"])
                    self.assertEqual(h.release_count, 1)
                    tail = h.trace[h.trace.index("journal:" + event) + 1:]
                    self.assertFalse(any(v.startswith("journal:") for v in tail))
                    if event in {"opened", "step_started", "claim_intent"}:
                        self.assertEqual(h.claim_count, 0)
                    if event in {"claimed", "launch_intent"}:
                        self.assertEqual(h.worker_count, 0)
                    if event in {"worker_returned", "result_intent"}:
                        self.assertEqual(h.record_count, 0)
                    if event == "claim_settled":
                        self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_input_drift_before_and_after_launch_preserves_result_and_progress(self):
        for checkpoint in ("before_claim", "after_claim", "after_worker"):
            with self.subTest(checkpoint=checkpoint):
                h = CycleAdapterHarness()
                def changed(h, point, frame):
                    if point == checkpoint:
                        frame.update(changed=True, reason="input_changed", head_changed=point == "after_worker", trusted_expectation=None)
                    return frame
                h.guard_transform = changed
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["terminal_outcome"], "input_changed")
                self.assertEqual(h.worker_count, 1 if checkpoint == "after_worker" else 0)
                self.assertEqual(h.record_count, 0 if checkpoint == "before_claim" else 1)
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])
                if checkpoint == "after_worker":
                    self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
                    self.assertEqual(h.rows["work/123"]["result"]["status"], "ready")

    def test_cycle_adapter_cancellation_after_return_or_during_settlement_preserves_worker_result(self):
        for point in ("worker_return", "journal:result_intent", "record_applied", "journal:claim_settled"):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: setattr(h, "cancelled", True)
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["terminal_outcome"], "cancelled")
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 1, 1))
                self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_zero_progress_and_wrong_result_stop_after_one_settlement(self):
        for mode in ("zero", "invalid", "too_many"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness()
                def alter(h, raw, token):
                    if mode == "zero":
                        raw, _ = result_assessment_fixture([], [])
                    elif mode == "invalid":
                        raw["evidence"]["goal_acceptance"]["context_hash"] = "c" * 64
                    else:
                        raw, _ = result_assessment_fixture(["implementation", "test-runner"], ["implementation", "test-runner"])
                    return raw
                h.worker_transform = alter
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["failure"], "zero_progress" if mode == "zero" else "invalid_result")
                self.assertEqual((h.worker_count, h.record_count), (1, 1))
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_verifying_read_disagreement_is_once_and_unresolved(self):
        h = CycleAdapterHarness()
        h.hooks["record_applied"] = lambda h: h.rows["work/123"]["result"].update(summary="foreign stored result")
        result = h.run()
        self.assertTrue(result["unresolved"])
        self.assertEqual(result["failure"], "queue_disagreement")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count, h.load_count), (1, 1, 1, 2))
        self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])
        self.assertIsNone(result["closure_witness"])

    def test_cycle_adapter_changed_guard_expectation_or_progress_cannot_replace_held_trust(self):
        for mode in ("expectation", "progress"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness()
                def corrupt(h, point, frame):
                    if point == "after_worker":
                        if mode == "expectation":
                            frame["trusted_expectation"]["context_hash"] = "c" * 64
                        else:
                            h.inputs["progress_by_item"]["work/123"]["run_id"] = "foreign-run"
                    return frame
                h.guard_transform = corrupt
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["failure"], "invalid_result")
                self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
                self.assertEqual(h.inputs["progress_by_item"], result["progress_by_item"])
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_failed_close_or_release_never_reports_witness_success(self):
        for point in ("close_ack", "release"):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: (_ for _ in ()).throw(OSError("synthetic cleanup acknowledgment loss"))
                result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertIsNone(result["closure_witness"])
                self.assertEqual(result["failure"], "receipt_unknown")
                self.assertEqual(h.release_count, 1)
                self.assertEqual(h.events[-1]["event"], "closed")

    def test_cycle_adapter_invalid_input_clock_or_cancel_observation_refuses_before_worker(self):
        for mode in ("extra", "fraction", "bad_raw_digest"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness()
                if mode == "extra": h.inputs["unexpected"] = True
                elif mode == "fraction": h.inputs["limits"]["max_claims"] = 1.5
                else: h.inputs["pins_raw_sha256"] = "bad"
                with self.assertRaises(ValueError): h.run()
                self.assertEqual((h.claim_count, h.worker_count, h.release_count), (0, 0, 1))
                self.assertEqual(h.events, [])
        for value in (99.0, float("nan")):
            h = CycleAdapterHarness()
            h.hooks["ready"] = lambda h, value=value: setattr(h, "now", value)
            result = h.run()
            self.assert_resolved(h, result)
            self.assertEqual(result["failure"], "invalid_result")
            self.assertEqual((h.claim_count, h.worker_count), (0, 0))
        h = CycleAdapterHarness()
        h.cancellation.is_set = lambda: (_ for _ in ()).throw(OSError("synthetic inspection failure"))
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["failure"], "stop_inspection_error")
        self.assertEqual(h.claim_count, 0)

    def test_cycle_adapter_frozen_held_operation_survives_nested_worker_and_guard_mutation(self):
        h = CycleAdapterHarness(max_roles=1)
        original_guard = h.guard
        def mutate_guard(checkpoint, operation):
            frame = original_guard(checkpoint, operation)
            if checkpoint == "after_claim":
                operation["metadata"]["team_template"] = "guard-mutated"
            return frame
        h.guard = mutate_guard
        def mutate_held(h, raw, token):
            h.held_operation.metadata["team_template"] = "worker-mutated"
            return raw
        h.worker_transform = mutate_held
        result = h.run()
        self.assert_resolved(h, result)
        after_claim = next(op for point, op in h.guard_operations if point == "after_claim")
        after_worker = next(op for point, op in h.guard_operations if point == "after_worker")
        self.assertEqual(after_worker, after_claim)
        self.assertEqual(after_worker["metadata"]["team_template"], "work-item-change-lifecycle")
        self.assertEqual(h.held_operation.metadata["team_template"], "worker-mutated")
        self.assertEqual(h.record_count, 1)

    def test_cycle_adapter_malformed_return_never_advances_or_invents_process_proof(self):
        for mode in ("evidence_list", "nonfinite", "wrong_invocation"):
            with self.subTest(mode=mode):
                h = CycleAdapterHarness()
                def corrupt(h, raw, token):
                    if mode == "evidence_list": raw["evidence"] = []
                    elif mode == "nonfinite": raw["evidence"]["extra"] = float("nan")
                    else: raw["evidence"]["process_invocation_id"] = "foreign-invocation"
                    return raw
                h.worker_transform = corrupt
                result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertIsNone(result["closure_witness"])
                self.assertEqual(h.worker_count, 1)
                self.assertEqual(h.record_count, 0 if mode == "nonfinite" else 1)
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])
                self.assertEqual(h.release_count, 1)

    def test_cycle_adapter_goal_fail_and_inconclusive_stop_after_original_settlement(self):
        for verdict in ("fail", "inconclusive"):
            with self.subTest(verdict=verdict):
                h = CycleAdapterHarness(role_max=5)
                def fail_goal(h, raw, token):
                    raw, _ = result_assessment_fixture(["implementation", "test-runner", "code-review"],
                        ["implementation", "test-runner", "code-review", "semantic-alignment"],
                        goal_verdict=verdict, status="blocked")
                    return raw
                h.worker_transform = fail_goal
                result = h.run()
                self.assert_resolved(h, result)
                self.assertEqual(result["failure"], "goal_review_failed")
                self.assertEqual((h.worker_count, h.record_count), (1, 1))
                self.assertEqual(h.rows["work/123"]["result"], h.results[0][1])
                self.assertEqual(result["progress_by_item"]["work/123"]["completed_roles"], [])

    def test_cycle_adapter_patches_decode_with_exact_journal_owned_fields(self):
        for no_launch in (False, True):
            with self.subTest(no_launch=no_launch):
                h = CycleAdapterHarness(role_max=3)
                if no_launch:
                    h.hooks["claim_applied"] = lambda h: setattr(h, "cancelled", True)
                result = h.run()
                self.assert_resolved(h, result)
                events = []
                for seq, patch in enumerate(h.events):
                    owned = {"schema_version": 1, "kind": "atlas-local-supervisor-event",
                        "queue_path": h.inputs["queue_path"], "queue_key": hashlib.sha256(h.inputs["queue_path"].encode()).hexdigest(),
                        "cycle_id": h.inputs["cycle_id"], "seq": seq, "prior_event_acknowledged": seq - 1 if seq else None,
                        "initialization_ack": "acknowledged", "pins_sha256": h.inputs["pins_raw_sha256"],
                        "admitted_fingerprints": {sid: "c" * 64 for sid in h.ids}, "limits": h.inputs["limits"]}
                    self.assertFalse(set(owned) & set(patch))
                    events.append(owned | copy.deepcopy(patch))
                raw = b"".join((json.dumps(event, sort_keys=True) + "\n").encode() for event in events)
                self.assertEqual(orchestrator._decode_cycle_receipt(raw), events)
                self.assertEqual(events[-1]["counters"], result["counters"])
                self.assertEqual(events[-1]["elapsed_seconds"], events[-2]["elapsed_seconds"])

    def test_cycle_adapter_guard_and_provider_observation_failures_do_not_retry(self):
        for point in ("guard:entry", "guard:after_claim", "guard:after_worker", "ready", "load"):
            with self.subTest(point=point):
                h = CycleAdapterHarness()
                h.hooks[point] = lambda h: (_ for _ in ()).throw(OSError("synthetic observation failure"))
                result = h.run()
                self.assertEqual(h.trace.count(point), 1)
                self.assertEqual(h.release_count, 1)
                self.assertEqual(h.worker_count, 1 if point == "guard:after_worker" else 0)
                self.assertEqual(h.record_count, 1 if point in {"guard:after_claim", "guard:after_worker"} else 0)
                self.assertTrue(all(not v["completed_roles"] for v in result["progress_by_item"].values()))
                if point == "guard:entry":
                    self.assertEqual(h.events, [])
                    self.assertIsNone(result["closure_witness"])
                elif point in {"ready", "load"}:
                    self.assertTrue(result["unresolved"])
                    self.assertIsNone(result["closure_witness"])
                else:
                    self.assert_resolved(h, result)

    def test_cycle_adapter_return_elapsed_includes_close_without_rewriting_receipt(self):
        h = CycleAdapterHarness(max_roles=1)
        h.hooks["close_ack"] = lambda h: setattr(h, "now", 105.0)
        result = h.run()
        self.assert_resolved(h, result)
        self.assertEqual(result["elapsed_seconds"], 5.0)
        self.assertEqual(h.events[-1]["elapsed_seconds"], 0.0)
        self.assertEqual(h.events[-1]["counters"], result["counters"])
        self.assertEqual(orchestrator._decode_cycle_receipt(b"".join(h.journal.lines))[-1]["event"], "closed")

    def test_cycle_adapter_remains_unreachable_from_production_entry(self):
        import ast
        tree = ast.parse((ROOT / "atlas-agent-orchestrator").read_text())
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in {"main", "process_once", "process_atlas_work_items_once"}:
                self.assertFalse(any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == "_run_bounded_cycle" for call in ast.walk(node)))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
        branch = next(node for node in main.body if isinstance(node, ast.If) and ast.unparse(node.test) == "args.atlas_bounded")
        self.assertEqual(sum(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == "_run_bounded_cli" for call in ast.walk(branch)), 1)
        self.assertTrue(any(isinstance(node, ast.Return) for node in branch.body))


class CycleJournalTests(unittest.TestCase):
    def make(self, *, h=None, directory=None, cycle="b" * 32, closures=None):
        import tempfile
        if directory is None:
            temporary = tempfile.TemporaryDirectory(prefix="atlas-journal-")
            self.addCleanup(temporary.cleanup)
            directory = Path(temporary.name)
        h = h or CycleAdapterHarness(role_max=3)
        queue = directory / "queue.json"
        if not queue.exists():
            queue.write_text(json.dumps({"version": 1, "work_items": []}))
        h.inputs.update(queue_path=str(queue), pins_raw_sha256="e" * 64, cycle_id=cycle)
        pins = pins_fixture()
        pins.update(queue_path=str(queue), admitted_item_ids=sorted(h.ids), item_closure=[
            {"item_id": sid, "operation_id": h.rows[sid]["operation_id"], "execution_checkout": "/work/repo",
             "depends_on": [], "immutable_sha256": str(index + 3) * 64} for index, sid in enumerate(sorted(h.ids))])
        closures = {} if closures is None else closures
        journal = orchestrator._CycleJournal(str(queue), pins, h.inputs["pins_raw_sha256"], h.inputs["limits"],
            cycle_id=cycle, acknowledged_closures=closures)
        self.addCleanup(journal.release)
        h.journal = journal
        state = directory / ".atlas-supervisor" / hashlib.sha256(str(queue).encode()).hexdigest()
        return h, journal, state, closures

    def patches(self):
        h = CycleAdapterHarness(role_max=5)
        h.run()
        return copy.deepcopy(h.events)

    def open_to(self, patches, target):
        h, journal, state, closures = self.make(h=CycleAdapterHarness(role_max=5))
        for patch in patches:
            if patch["event"] == "opened": journal.acquire_and_open(patch)
            elif patch["event"] == "terminal": journal.close(patch)
            elif patch["event"] != "closed": journal.append(patch)
            if patch["event"] == target: break
        return h, journal, state, closures

    def test_cycle_journal_real_adapter_staged_receipt_exact_raw_digest_and_closure(self):
        h, journal, state, closures = self.make()
        result = h.run()
        self.assertEqual(result["terminal_outcome"], "completed")
        self.assertFalse(result["unresolved"])
        raw = (state / (h.inputs["cycle_id"] + ".jsonl")).read_bytes()
        events = orchestrator._decode_cycle_receipt(raw)
        self.assertEqual([e["event"] for e in events].count("claim_settled"), 2)
        self.assertEqual(events[-1]["event"], "closed")
        self.assertEqual(events[-1]["counters"], result["counters"])
        self.assertEqual(events[-1]["pins_sha256"], "e" * 64)
        digest = hashlib.sha256(raw.splitlines(keepends=True)[-1]).hexdigest()
        self.assertEqual(result["closure_witness"], (state.name, h.inputs["cycle_id"], digest))
        self.assertEqual(closures[(state.name, h.inputs["cycle_id"])], digest)
        self.assertEqual(raw, b"".join(journal._line(event) for event in events))
        self.assertTrue(journal._released)

    def test_cycle_journal_real_adapter_no_launch_before_and_after_launch_intent(self):
        for point in ("claim_applied", "factory"):
            with self.subTest(point=point):
                h, journal, state, closures = self.make()
                h.hooks[point] = lambda h: setattr(h, "cancelled", True)
                result = h.run()
                self.assertEqual((h.worker_count, h.record_count), (0, 1))
                self.assertFalse(result["unresolved"])
                events = journal._events
                intent = next(e for e in events if e["event"] == "result_intent")
                self.assertEqual(intent["effects"]["launch"], {"attempted": False, "ack": "not_attempted"})
                self.assertIsNone(intent["invocation_id"])
                self.assertEqual(any(e["event"] == "launch_intent" for e in events), point == "factory")
                self.assertIsNotNone(result["closure_witness"])

    def test_cycle_journal_constructor_is_pure_and_retains_frozen_copies(self):
        from unittest.mock import patch
        h, journal, state, closures = self.make()
        with patch.object(orchestrator.os, "open", side_effect=AssertionError("constructor IO")):
            duplicate = orchestrator._CycleJournal(h.inputs["queue_path"], journal._pins, "f" * 64,
                h.inputs["limits"], cycle_id="c" * 32, acknowledged_closures={})
        h.inputs["limits"]["max_claims"] = 999
        self.assertNotEqual(journal._owned["limits"], h.inputs["limits"])
        duplicate.release()
        self.assertFalse(state.exists())

    def test_cycle_journal_same_process_witness_allows_next_cycle_but_missing_or_changed_witness_refuses(self):
        h, journal, state, closures = self.make()
        self.assertFalse(h.run()["unresolved"])
        directory = state.parent.parent
        fresh, next_journal, _, _ = self.make(directory=directory, cycle="c" * 32, closures=closures)
        self.assertFalse(fresh.run()["unresolved"])
        self.assertEqual(fresh.worker_count, 2)
        for held in ({}, dict.fromkeys(closures, "0" * 64)):
            with self.subTest(held=bool(held)):
                other, candidate, _, _ = self.make(directory=directory, cycle="d" * 32, closures=held)
                result = other.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual((other.claim_count, other.worker_count), (0, 0))
                self.assertFalse((state / ("d" * 32 + ".jsonl")).exists())

    def test_cycle_journal_new_process_refuses_readable_closed_receipt(self):
        import subprocess
        h, journal, state, closures = self.make()
        self.assertFalse(h.run()["unresolved"])
        script = """import importlib.machinery,importlib.util,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).parent))
loader=importlib.machinery.SourceFileLoader('journal_child',sys.argv[1]);spec=importlib.util.spec_from_loader(loader.name,loader);m=importlib.util.module_from_spec(spec);loader.exec_module(m)
data=json.loads(sys.argv[2]);j=m._CycleJournal(data['queue'],data['pins'],data['digest'],data['limits'],cycle_id='d'*32,acknowledged_closures={})
try:
 j.acquire_and_open(data['patch'])
except ValueError as error:
 print(str(error));sys.exit(0)
finally:j.release()
sys.exit(3)
"""
        data = {"queue": h.inputs["queue_path"], "pins": journal._pins, "digest": "e" * 64,
                "limits": h.inputs["limits"], "patch": self.patches()[0]}
        child = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "atlas-agent-orchestrator"), json.dumps(data)],
            capture_output=True, text=True, timeout=5)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn("still-held closure", child.stdout)
        self.assertFalse((state / ("d" * 32 + ".jsonl")).exists())

    def test_cycle_journal_nonblocking_competitor_child_cannot_create_receipt(self):
        import subprocess
        h, journal, state, closures = self.make(h=CycleAdapterHarness(role_max=5))
        journal.acquire_and_open(self.patches()[0])
        script = """import importlib.machinery,importlib.util,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).parent))
loader=importlib.machinery.SourceFileLoader('journal_competitor',sys.argv[1]);spec=importlib.util.spec_from_loader(loader.name,loader);m=importlib.util.module_from_spec(spec);loader.exec_module(m)
d=json.loads(sys.argv[2]);j=m._CycleJournal(d['queue'],d['pins'],'e'*64,d['limits'],cycle_id='c'*32,acknowledged_closures={})
try:
 j.acquire_and_open(d['patch'])
except BlockingIOError:
 print('contended');sys.exit(0)
finally:j.release()
sys.exit(3)
"""
        data = {"queue": h.inputs["queue_path"], "pins": journal._pins, "limits": h.inputs["limits"], "patch": self.patches()[0]}
        child = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "atlas-agent-orchestrator"), json.dumps(data)],
            capture_output=True, text=True, timeout=5)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout.strip(), "contended")
        other, candidate, _, _ = self.make(directory=state.parent.parent, cycle="c" * 32)
        result = other.run()
        self.assertTrue(result["unresolved"])
        self.assertEqual(other.claim_count, 0)
        self.assertFalse((state / ("c" * 32 + ".jsonl")).exists())
        self.assertTrue((state / "controller.lock").is_file())

    def test_cycle_journal_queue_replace_keeps_path_identity_and_hardlinks_symlinks_refuse(self):
        import os
        h, journal, state, closures = self.make()
        old_inode = Path(h.inputs["queue_path"]).stat().st_ino
        replacement = state.parent.parent / "replacement"
        replacement.write_text('{"work_items": []}')
        replacement.replace(h.inputs["queue_path"])
        self.assertNotEqual(Path(h.inputs["queue_path"]).stat().st_ino, old_inode)
        self.assertFalse(h.run()["unresolved"])
        for kind in ("queue_link", "queue_hardlink", "state_link", "key_link", "lock_link", "receipt_link"):
            with self.subTest(kind=kind):
                h, journal, state, closures = self.make()
                queue = Path(h.inputs["queue_path"])
                target = queue.parent / "target"
                if kind in {"queue_link", "queue_hardlink"}:
                    queue.rename(target)
                    os.symlink(target, queue) if kind == "queue_link" else os.link(target, queue)
                elif kind == "state_link":
                    target.mkdir(); os.symlink(target, queue.parent / ".atlas-supervisor")
                elif kind == "key_link":
                    state.parent.mkdir(); target.mkdir(); os.symlink(target, state)
                else:
                    state.mkdir(parents=True)
                    target.write_text("{}")
                    os.symlink(target, state / ("controller.lock" if kind == "lock_link" else "a" * 32 + ".jsonl"))
                result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual((h.claim_count, h.worker_count), (0, 0))

    def test_cycle_journal_active_claim_or_unresolved_process_refuses_before_open(self):
        for row in ({"id": "x", "status": "running", "claim": {}},
                    {"id": "x", "status": "ready", "process_uncertainty": {"status": "unresolved"}}):
            with self.subTest(row=row):
                h, journal, state, closures = self.make()
                Path(h.inputs["queue_path"]).write_text(json.dumps({"work_items": [row]}))
                result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual(h.claim_count, 0)
                self.assertFalse(state.exists())

    def test_cycle_journal_every_initialization_sync_failure_prevents_claim_and_never_retries(self):
        from unittest.mock import patch
        real_sync = orchestrator.os.fsync
        for ordinal in range(1, 9):
            with self.subTest(ordinal=ordinal):
                h, journal, state, closures = self.make()
                calls = []
                def fail_sync(fd):
                    calls.append(fd)
                    if len(calls) == ordinal: raise OSError("synthetic initialization sync failure")
                    return real_sync(fd)
                with patch.object(orchestrator.os, "fsync", side_effect=fail_sync): result = h.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual((h.claim_count, h.worker_count), (0, 0))
                self.assertEqual(len(calls), ordinal)
                self.assertEqual(closures, {})
                self.assertTrue(journal._released)

    def test_cycle_journal_initialization_create_open_and_lock_failures_prevent_effects(self):
        from unittest.mock import patch
        import fcntl
        for kind in ("mkdir_state", "mkdir_key", "open_state", "open_key", "open_lock", "open_receipt", "lock"):
            with self.subTest(kind=kind):
                h, journal, state, closures = self.make()
                target = {"mkdir_state": ".atlas-supervisor", "mkdir_key": state.name, "open_state": ".atlas-supervisor",
                          "open_key": state.name, "open_lock": "controller.lock", "open_receipt": "b" * 32 + ".jsonl"}.get(kind)
                module, method = (fcntl, "flock") if kind == "lock" else (orchestrator.os, "mkdir" if kind.startswith("mkdir") else "open")
                real = getattr(module, method)
                calls = []
                def fail(name, *args, **kwargs):
                    if kind == "lock" or name == target:
                        calls.append(name)
                        raise OSError("synthetic initialization operation failure")
                    return real(name, *args, **kwargs)
                with patch.object(module, method, side_effect=fail): result = h.run()
                self.assertEqual(len(calls), 1)
                self.assertTrue(result["unresolved"])
                self.assertEqual((h.claim_count, h.worker_count), (0, 0))

    def test_cycle_journal_every_transition_write_flush_sync_and_short_write_poison(self):
        from unittest.mock import patch
        names = [p["event"] for p in self.patches()]
        for event in names:
            for fault in ("write", "short", "flush", "sync"):
                with self.subTest(event=event, fault=fault):
                    h, journal, state, closures = self.make(h=CycleAdapterHarness(role_max=5))
                    original_append, real_sync = journal._append, orchestrator.os.fsync
                    reached = []
                    class FaultStream:
                        def __init__(self, stream): self.stream = stream
                        def write(self, data):
                            reached.append("write")
                            if fault == "write": raise OSError("synthetic write failure")
                            if fault == "short": return self.stream.write(data[:len(data)//2])
                            return self.stream.write(data)
                        def flush(self):
                            reached.append("flush")
                            if fault == "flush": raise OSError("synthetic flush failure")
                            return self.stream.flush()
                        def fileno(self): return self.stream.fileno()
                        def close(self): return self.stream.close()
                    def append(patch_value, *, creation=False):
                        if patch_value["event"] == event:
                            journal._stream = FaultStream(journal._stream)
                        return original_append(patch_value, creation=creation)
                    def sync(fd):
                        if fault == "sync" and reached and journal._stream is not None and fd == journal._stream.fileno():
                            reached.append("sync")
                            raise OSError("synthetic receipt sync failure")
                        return real_sync(fd)
                    journal._append = append
                    with patch.object(orchestrator.os, "fsync", side_effect=sync): result = h.run()
                    self.assertTrue(reached)
                    self.assertTrue(result["unresolved"])
                    self.assertIsNone(result["closure_witness"])
                    self.assertEqual(closures, {})
                    self.assertTrue(journal._poisoned)
                    self.assertNotEqual(journal._events[-1]["event"] if journal._events else None, event)
                    self.assertEqual(reached.count("write"), 1)
                    if event in {"opened", "step_started", "claim_intent"}: self.assertEqual(h.claim_count, 0)
                    if event in {"claimed", "launch_intent"}: self.assertEqual(h.worker_count, 0)
                    if event in {"worker_returned", "result_intent"}: self.assertEqual(h.record_count, 0)

    def test_cycle_journal_invalid_transition_field_ownership_identity_and_counters_poison_before_write(self):
        from unittest.mock import patch
        patches = self.patches()
        for target in ("opened", "step_started", "claim_intent", "claimed", "launch_intent", "worker_returned", "result_intent", "result_acknowledged", "claim_settled"):
            with self.subTest(target=target):
                h, journal, state, closures = self.open_to(patches, target)
                raw = journal._raw
                invalid = copy.deepcopy(journal._events[-1])
                invalid = {key: invalid[key] for key in journal._PATCH}
                # Repeating any acknowledged event violates the transition table.
                with self.assertRaises(ValueError): journal.append(invalid)
                self.assertEqual(journal._raw, raw)
                with self.assertRaises(ValueError): journal.close(patches[-2])
                self.assertEqual(closures, {})
        for mutation in (lambda p: p.update(seq=1), lambda p: p.pop("effects"),
                         lambda p: p["counters"].update(steps=2),
                         lambda p: p.update(operation_id="op-foreign"),
                         lambda p: p["effects"]["claim"].update(ack="acknowledged", attempted=True)):
            h, journal, state, closures = self.open_to(patches, "step_started")
            value = copy.deepcopy(patches[2]); mutation(value)
            raw = journal._raw
            with self.assertRaises(ValueError): journal.append(value)
            self.assertEqual(journal._raw, raw)

    def test_cycle_journal_fresh_current_jobs_directory_is_not_an_orphaned_prior_cycle(self):
        h, journal, state, closures = self.make()
        jobs = state / (h.inputs["cycle_id"] + ".jobs")
        jobs.mkdir(parents=True)
        result = h.run()
        self.assertFalse(result["unresolved"])
        self.assertTrue(jobs.is_dir())
        self.assertIsNotNone(result["closure_witness"])

    def test_cycle_journal_settled_guard_refusal_preserves_prior_claim_observations(self):
        # Blocked by the separately assigned accepted-A3 reset-placement repair.
        h, journal, state, closures = self.make()
        def changed(h, point, frame):
            if point == "before_step" and h.worker_count:
                frame.update(changed=True, reason="input_changed", trusted_expectation=None)
            return frame
        h.guard_transform = changed
        result = h.run()
        self.assertFalse(result["unresolved"])
        self.assertEqual(result["failure"], "input_changed")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (1, 1, 1))
        self.assertEqual(result["counters"]["steps"], 2)
        terminal = journal._events[-2]
        self.assertEqual(terminal["event"], "terminal")
        self.assertEqual(terminal["source_id"], "work/123")
        self.assertEqual(terminal["effects"]["result"]["ack"], "acknowledged")

    def test_cycle_journal_guard_refusal_retains_spent_preprojection_step(self):
        h, journal, state, closures = self.make()
        def changed(h, point, frame):
            if point == "before_step":
                frame.update(changed=True, reason="input_changed", trusted_expectation=None)
            return frame
        h.guard_transform = changed
        result = h.run()
        self.assertFalse(result["unresolved"])
        self.assertEqual(result["terminal_outcome"], "input_changed")
        self.assertEqual((h.ready_count, h.claim_count, h.worker_count), (0, 0, 0))
        self.assertEqual(result["counters"]["steps"], 1)
        self.assertEqual([e["event"] for e in journal._events], ["opened", "terminal", "closed"])

    def test_cycle_journal_unknown_effect_or_process_termination_never_closes(self):
        for point, reason in (("claim_applied", "claim_unknown"), ("worker", "launch_unknown"),
                              ("record_applied", "result_unknown"), ("process", "process_uncertain")):
            with self.subTest(point=point):
                h, journal, state, closures = self.make()
                if point == "process":
                    def uncertain(h, raw, token):
                        raw["status"] = "blocked"
                        raw["evidence"]["invocation_completed"] = False
                        return raw
                    h.worker_transform = uncertain
                else:
                    h.hooks[point] = lambda h: (_ for _ in ()).throw(OSError("synthetic unknown effect"))
                result = h.run()
                self.assertEqual(result["failure"], reason)
                self.assertTrue(result["unresolved"])
                self.assertEqual(journal._events[-1]["event"], "terminal")
                self.assertEqual(closures, {})
                self.assertNotIn("closed", [event["event"] for event in journal._events])
                orchestrator._decode_cycle_receipt(journal._raw)

    def test_cycle_journal_claim_not_acquired_spends_reservation_and_has_legal_receipt(self):
        # Blocked by the separately assigned accepted-A3 reset-placement repair.
        h, journal, state, closures = self.make(h=CycleAdapterHarness(max_claims=2))
        h.claim_none = True
        result = h.run()
        self.assertFalse(result["unresolved"])
        self.assertEqual(result["failure"], "budget_stop")
        self.assertEqual((h.claim_count, h.worker_count, h.record_count), (2, 0, 0))
        self.assertEqual([e["event"] for e in journal._events].count("claim_not_acquired"), 2)
        self.assertEqual(result["counters"]["claims_reserved"], 2)
        self.assertIsNotNone(result["closure_witness"])

    def test_cycle_journal_initialization_order_and_existing_directory_sync_are_explicit(self):
        import os
        from unittest.mock import patch
        h, journal, state, closures = self.make()
        real_sync = orchestrator.os.fsync
        seen = []
        def sync(fd):
            seen.append(os.readlink("/proc/self/fd/" + str(fd)))
            return real_sync(fd)
        with patch.object(orchestrator.os, "fsync", side_effect=sync): result = h.run()
        self.assertFalse(result["unresolved"])
        expected = [str(state.parent), str(state.parent.parent), str(state), str(state.parent),
                    str(state / "controller.lock"), str(state), str(state / ("b" * 32 + ".jsonl")), str(state)]
        self.assertEqual(seen[:8], expected)
        other, candidate, _, _ = self.make(directory=state.parent.parent, cycle="c" * 32, closures=closures)
        seen.clear()
        with patch.object(orchestrator.os, "fsync", side_effect=sync): result = other.run()
        self.assertFalse(result["unresolved"])
        expected[6] = str(state / ("c" * 32 + ".jsonl"))
        self.assertEqual(seen[:8], expected)

    def test_cycle_journal_refuses_invented_identity_or_progress_in_no_launch_settlement(self):
        h = CycleAdapterHarness()
        h.hooks["factory"] = lambda h: setattr(h, "cancelled", True)
        h.run()
        patches = h.events
        for target in ("result_acknowledged", "claim_settled"):
            with self.subTest(target=target):
                _, journal, _, _ = self.make(h=CycleAdapterHarness())
                for patch in patches:
                    if patch["event"] == target:
                        value = copy.deepcopy(patch)
                        if target == "result_acknowledged": value["invocation_id"] = "invented"
                        else: value["counters"]["observed_completed_roles"] = 1
                        before = journal._raw
                        with self.assertRaises(ValueError): journal.append(value)
                        self.assertEqual(journal._raw, before)
                        break
                    if patch["event"] == "opened": journal.acquire_and_open(patch)
                    else: journal.append(patch)

    def test_cycle_journal_missing_known_receipt_without_jobs_marker_refuses_new_effects(self):
        h, journal, state, closures = self.make()
        self.assertFalse(h.run()["unresolved"])
        receipt = state / (h.inputs["cycle_id"] + ".jsonl")
        receipt.unlink()  # Synthetic corruption; the journal supplies no deletion operation.
        self.assertFalse(any(state.glob("*.jobs")))
        held = copy.deepcopy(closures)
        other, candidate, _, _ = self.make(directory=state.parent.parent, cycle="c" * 32, closures=closures)
        result = other.run()
        self.assertTrue(result["unresolved"])
        self.assertEqual(result["failure"], "receipt_unknown")
        self.assertEqual((other.claim_count, other.worker_count, other.record_count), (0, 0, 0))
        self.assertFalse((state / ("c" * 32 + ".jsonl")).exists())
        self.assertEqual(closures, held)
        self.assertTrue(candidate._released)

    def test_cycle_journal_unrelated_queue_witnesses_do_not_require_local_receipts(self):
        unrelated = {("0" * 64, "a" * 32): "1" * 64}
        h, journal, state, closures = self.make(closures=unrelated)
        self.assertFalse(h.run()["unresolved"])
        other, candidate, _, _ = self.make(directory=state.parent.parent, cycle="c" * 32, closures=closures)
        self.assertFalse(other.run()["unresolved"])
        self.assertEqual(closures[("0" * 64, "a" * 32)], "1" * 64)
        self.assertTrue((state / ("b" * 32 + ".jsonl")).exists())
        self.assertTrue((state / ("c" * 32 + ".jsonl")).exists())

    def replay_prefix(self, h, source, target):
        clone = CycleAdapterHarness(ids=h.ids, **{key: h.inputs["limits"][key]
            for key in ("role_max", "max_roles", "max_claims", "max_steps")})
        _, journal, state, _ = self.make(h=clone)
        final_index = max(index for index, event in enumerate(source._events) if event["event"] == target)
        for event in source._events[:final_index + 1]:
            value = {key: copy.deepcopy(event[key]) for key in journal._PATCH}
            if value["event"] == "opened": journal.acquire_and_open(value)
            else: journal.append(value)
        return journal, state / (clone.inputs["cycle_id"] + ".jsonl")

    def test_cycle_journal_bad_integer_reservations_poison_before_any_write(self):
        cases = (("role_step", {"role_max": 1, "max_roles": 1}, "claim_settled"),
                 ("claim_step", {"role_max": 1, "max_claims": 1}, "claim_settled"),
                 ("undersized_launch", {"role_max": 5}, "claimed"),
                 ("claim_jump", {"role_max": 5}, "step_started"),
                 ("aborted_role_step", {"role_max": 1, "max_roles": 1}, "claim_settled"))
        for mode, limits, target in cases:
            with self.subTest(mode=mode):
                h, source, _, _ = self.make(h=CycleAdapterHarness(**limits))
                self.assertFalse(h.run()["unresolved"])
                journal, path = self.replay_prefix(h, source, target)
                value = {key: copy.deepcopy(journal._events[-1][key]) for key in journal._PATCH}
                if mode in {"role_step", "claim_step"}:
                    value.update(event="step_started", **dict.fromkeys(journal._IDENTITY), effects=journal._empty_effects())
                    value["counters"]["steps"] += 1
                elif mode == "undersized_launch":
                    value["event"] = "launch_intent"
                    value["counters"]["roles_reserved"] += 1  # Exact required allowance is five.
                    value["effects"]["launch"] = {"attempted": False, "ack": "pending"}
                elif mode == "claim_jump":
                    value.update(event="claim_intent", source_id="work/123", operation_id=h.rows["work/123"]["operation_id"])
                    value["counters"]["claims_reserved"] += 2
                    value["effects"]["claim"] = {"attempted": False, "ack": "pending"}
                else:
                    value.update(event="terminal", controller_reason="input_changed", terminal_outcome="input_changed")
                    value["counters"]["steps"] += 1
                before, acknowledged = path.read_bytes(), copy.deepcopy(journal._events)
                with self.assertRaises(ValueError): journal.append(value)
                self.assertTrue(journal._poisoned)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(journal._events, acknowledged)
                with self.assertRaises(ValueError): journal.append(value)
                self.assertEqual(path.read_bytes(), before)

    def test_cycle_journal_claim_admission_requires_remaining_role_capacity(self):
        # Independently exercise this defensive admission boundary with a typed
        # prior snapshot; a correct new step could not enter this exhausted state.
        previous = receipt_event(counters={"steps": 1, "claims_reserved": 0, "roles_reserved": 5, "observed_completed_roles": 0})
        previous["event"] = "step_started"
        current = copy.deepcopy(previous)
        current.update(event="claim_intent", operation_id="op", source_id="item-1")
        current["counters"]["claims_reserved"] = 1
        current["effects"]["claim"] = {"attempted": False, "ack": "pending"}
        with self.assertRaisesRegex(ValueError, "prior integer budget capacity"):
            orchestrator._CycleJournal._transition([previous], current)

    def test_cycle_journal_later_receipt_elapsed_does_not_reconstruct_admission_timing(self):
        h, journal, _, _ = self.make(h=CycleAdapterHarness(role_max=5))
        values = self.patches()
        journal.acquire_and_open(values[0])
        step = copy.deepcopy(values[1])
        step["elapsed_seconds"] = h.inputs["limits"]["cycle_seconds"] + 1
        journal.append(step)  # Reservation may precede a slow guard/receipt append.
        terminal = copy.deepcopy(step)
        terminal.update(event="terminal", controller_reason="deadline", terminal_outcome="cancelled")
        witness = journal.close(terminal)
        self.assertEqual(journal._events[-1]["event"], "closed")
        self.assertEqual(journal._events[-1]["elapsed_seconds"], step["elapsed_seconds"])
        self.assertEqual(witness[:2], (journal._owned["queue_key"], h.inputs["cycle_id"]))

    def test_cycle_journal_last_step_last_claim_and_exact_partial_launch_still_work(self):
        cases = ({"max_steps": 1, "max_claims": 1, "role_max": 1},
                 {"max_steps": 2, "max_claims": 2, "max_roles": 4, "role_max": 3})
        for limits in cases:
            with self.subTest(limits=limits):
                h, journal, _, _ = self.make(h=CycleAdapterHarness(**limits))
                result = h.run()
                self.assertFalse(result["unresolved"])
                self.assertEqual(result["failure"], "budget_stop")
                self.assertEqual(h.allowances, [3, 1] if limits.get("max_roles") == 4 else [1])
                self.assertEqual((h.claim_count, h.worker_count, h.record_count), (len(h.allowances),) * 3)
                self.assertIsNotNone(result["closure_witness"])
                self.assertEqual(journal._events[-1]["counters"], result["counters"])

    def test_cycle_journal_unclosed_truncated_forged_or_changed_history_is_never_recovery(self):
        for kind in ("unclosed", "truncated", "changed", "noncanonical", "missing"):
            with self.subTest(kind=kind):
                h, journal, state, closures = self.make()
                self.assertFalse(h.run()["unresolved"])
                receipt = state / (h.inputs["cycle_id"] + ".jsonl")
                raw = receipt.read_bytes()
                if kind == "unclosed": receipt.write_bytes(b"".join(raw.splitlines(keepends=True)[:-1]))
                elif kind == "truncated": receipt.write_bytes(raw[:-1])
                elif kind == "changed": receipt.write_bytes(raw.replace(b'"completed"', b'"no_work"'))
                elif kind == "noncanonical": receipt.write_bytes(raw.replace(b'"kind":', b'"kind": '))
                else:
                    receipt.unlink()
                    (state / ("b" * 32 + ".jobs")).mkdir()
                other, candidate, _, _ = self.make(directory=state.parent.parent, cycle="c" * 32, closures=closures)
                result = other.run()
                self.assertTrue(result["unresolved"])
                self.assertEqual((other.claim_count, other.worker_count), (0, 0))
                self.assertFalse((state / ("c" * 32 + ".jsonl")).exists())


class InputGuardFixture:
    """Temporary real repositories and accepted provider/workflow artifacts."""
    def __init__(self, case, *, source_id="work/123"):
        import tempfile
        import atlas_workflows
        self.case = case
        self.temporary = tempfile.TemporaryDirectory()
        case.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.runtime, self.execution = self.root / "runtime", self.root / "execution"
        self.inputs_root = self.root / "inputs"
        self.runtime.mkdir(); self.execution.mkdir(); self.inputs_root.mkdir()
        for checkout in (self.runtime, self.execution):
            self.git(checkout, "init", "-q")
        implementation = self.runtime / "templates/local-automation-runtime"
        implementation.mkdir(parents=True)
        (implementation / "runtime.py").write_text("runtime implementation\n")
        for name in ("a.txt", "b.txt", "outside.txt"):
            (self.execution / name).write_text(name + " baseline\n")
        self.commit(self.runtime); self.commit(self.execution)
        self.queue = self.root / "queue.json"
        self.pins_path = self.root / "pins.json"
        self.plan, self.spec, self.config = [self.inputs_root / name for name in ("plan.md", "spec.md", "commands.json")]
        self.plan.write_text("source plan\n"); self.spec.write_text("source specification\n")
        self.config.write_text('{"commands": {"default": ["synthetic-never-executed"]}}\n')
        self.templates = self.inputs_root / "templates"; self.templates.mkdir()
        self.template_path = self.templates / "lifecycle.json"
        self.template_value = json.loads((ROOT / "team-templates/work-item-change-lifecycle.json").read_text())
        self.template_path.write_text(json.dumps(self.template_value))
        self.agent_root = self.inputs_root / "instructions"
        self.instructions = []
        for name in ("test-engineer", "code-reviewer"):
            path = self.agent_root / "agents" / (name + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("---\nname: " + name + "\n---\n" + name + " instructions\n")
            self.instructions.append(path)
        self.registry = self.inputs_root / "registry.json"
        self.registry_value = {"agents": {name: {"source": "", "description": name} for name in
            ("implementation", "semantic-alignment", "evidence-rollup")}}
        self.registry.write_text(json.dumps(self.registry_value))
        self.source_id = source_id
        self.item = {"id": source_id, "operation_id": "operation:" + source_id, "title": "Synthetic scoped change",
            "status": "ready", "goal": "Update the scoped file with useful evidence.",
            "spec_path": str(self.spec), "spec_hash": self.sha(self.spec),
            "scheduler": {"execution_repo": str(self.execution), "base_branch": "main", "write_scope": ["a.txt"],
                "workflow_kind": "work-item", "team_template": "work-item-change-lifecycle"},
            "metadata": {"acceptance_criteria": ["The change has concrete verification."],
                "source_plan": {"path": str(self.plan), "hash": self.sha(self.plan)}}}
        self.payload = {"version": 1, "work_items": [self.item]}
        self.write_queue()
        self.pins = {"schema_version": 1, "kind": "atlas-local-supervisor-pins", "queue_path": str(self.queue),
            "runtime": {"checkout_path": str(self.runtime), "head": self.head(self.runtime)},
            "execution_checkouts": [{"checkout_path": str(self.execution), "head": self.head(self.execution), "entry_changes": []}],
            "inputs": [], "template_source": {"mode": "directory", "path": str(self.templates), "candidates": [str(self.template_path)]},
            "admitted_item_ids": [source_id], "item_closure": []}
        self.extra_inputs = []
        self.repin()
        self.store = orchestrator.atlas_work_items.AtlasWorkItemStore(self.queue)
        self.provider = orchestrator.atlas_work_items.AtlasWorkItemOperationProvider(self.store, claimed_by="synthetic-input-guard")

    def git(self, checkout, *args):
        return orchestrator._cycle_guard_git(str(checkout), "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid", *args)

    def commit(self, checkout):
        self.git(checkout, "add", ".")
        self.git(checkout, "commit", "-qm", "synthetic baseline")

    def head(self, checkout):
        return self.git(checkout, "rev-parse", "HEAD").decode().strip()

    @staticmethod
    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_queue(self):
        self.queue.write_text(json.dumps(self.payload))

    def reload(self):
        self.payload = json.loads(self.queue.read_text())
        self.item = self.payload["work_items"][0]

    def repin(self):
        rows = [("plan", self.plan), ("spec", self.spec), ("role_command_config", self.config),
                ("team_template", self.template_path)]
        if self.registry is not None:
            rows.append(("registry", self.registry))
        rows.extend(("agent_instruction", path) for path in self.instructions)
        rows.extend(self.extra_inputs)
        self.pins["inputs"] = sorted([{"kind": kind, "path": str(path), "sha256": self.sha(path)} for kind, path in rows], key=lambda row: row["path"])
        closure = []
        by_id = {orchestrator.atlas_work_items.item_id(item): item for item in self.payload["work_items"]}
        for source_id in sorted(by_id):
            item = by_id[source_id]
            operation = orchestrator._cycle_guard_project(item, by_id)
            scheduler = item.get("scheduler", {})
            deps = sorted(set(orchestrator.atlas_work_items.list_value(scheduler.get("depends_on") or item.get("depends_on"))))
            closure.append({"item_id": source_id, "operation_id": operation["operation_id"],
                "execution_checkout": operation["execution_repo"], "depends_on": deps,
                "immutable_sha256": orchestrator.atlas_work_items.content_hash(orchestrator._cycle_guard_immutable(operation, deps))})
        self.pins["item_closure"] = closure
        self.write_pins()

    def write_pins(self):
        raw = (json.dumps(self.pins, indent=2) + "\n").encode()
        self.pins_path.write_bytes(raw)
        self.pins = orchestrator._decode_cycle_pins(raw)
        self.frozen = {"pins_path": str(self.pins_path), "pins_raw_sha256": hashlib.sha256(raw).hexdigest(),
            "cycle_id": "a" * 32, "source_snapshot": None, "progress_by_item": {}}

    @property
    def jobs(self):
        key = hashlib.sha256(str(self.queue).encode()).hexdigest()
        return self.queue.parent / ".atlas-supervisor" / key / (self.frozen["cycle_id"] + ".jobs")

    def observe(self, checkpoint="entry", operation=None):
        return orchestrator._observe_cycle_inputs(self.pins, self.frozen, checkpoint, operation)

    def operation(self):
        self.reload()
        return self.provider.project(self.item, {orchestrator.atlas_work_items.item_id(row): row for row in self.payload["work_items"]})

    def selectors(self):
        import atlas_workflows
        templates = atlas_workflows.load_team_templates(self.templates)
        registry = atlas_workflows.load_agent_registry(self.registry) if self.registry else None
        return orchestrator._cycle_guard_selectors(self.pins, templates, registry)

    def worker(self):
        selected = self.selectors()
        return orchestrator.atlas_work_items.LocalCommandOperationWorker(None, jobs_dir=self.jobs,
            templates_dir=selected["templates_dir"], agent_registry_path=selected["agent_registry_path"], agent_root=selected["agent_root"])

    def stage(self, operation, role_number, *, invocation=None, job_dir=None):
        import atlas_workflows
        invocation = invocation or format(role_number + 1, "032x")
        worker = self.worker()
        job_dir = job_dir or self.jobs / ("atlas-work-item-" + orchestrator.atlas_work_items.safe_id(operation.source_id) + "-" + invocation)
        job_dir.mkdir(parents=True)
        evidence = worker.write_workflow_artifacts(operation, job_dir, invocation, self.queue)
        self.case.assertNotIn("workflow_error", evidence)
        template = atlas_workflows.load_team_template(self.template_path)
        role = template.roles[role_number]
        review = {"verdict": "pass", "reason": "Scoped implementation matches every stated acceptance condition.",
                  "evidence": ["Inspected the implementation and focused verification output."]} if role.goal_gate else None
        result = atlas_workflows.TeamRunRoleResult(role.id, "complete", {key: "Substantive " + key for key in role.must_produce},
            evidence=["Synthetic focused verification passed."], goal_review=review)
        results_path = job_dir / "team-role-results.json"
        results_path.write_text(json.dumps([result.to_dict()]))
        evidence = worker.apply_workflow_role_results(evidence, results_path)
        self.case.assertNotIn("workflow_result_error", evidence)
        status = "done" if evidence["team_run_status"] == "complete" else "ready"
        if status == "ready":
            evidence["workflow_continuation"] = {"reason": "required workflow outputs remain incomplete", "next_status": "ready"}
        return orchestrator.atlas_work_items.OperationResult(status, 0, "Synthetic role completed", evidence | {
            "process_invocation_id": invocation, "invocation_completed": True, "termination_proved": True})

    def settle(self, operation, result):
        self.provider.record_result(operation, result)
        self.reload()
        self.case.assertEqual(self.item["result"], result.to_dict())
        self.frozen["progress_by_item"][operation.source_id] = {"run_id": result.evidence["team_run"]["run_id"],
            "completed_roles": sorted(result.evidence["completed_roles"])}

    def declared_resume(self, *, complete=False):
        import atlas_workflows
        template = atlas_workflows.load_team_template(self.template_path)
        operation = self.operation()
        run = atlas_workflows.TeamRun.start(run_id="preexisting-logical-run", template=template, work_item_id=self.source_id)
        count = len(template.roles) if complete else 1
        for role in template.roles[:count]:
            review = {"verdict": "pass", "reason": "All intended requirements and checks are satisfied.",
                "evidence": ["Reviewed implementation and tests against the specification."]} if role.goal_gate else None
            run.record_role_result(atlas_workflows.TeamRunRoleResult(role.id, "complete", {name: "accepted " + name for name in role.must_produce}, goal_review=review))
        run.refresh_status(template)
        path = self.execution / "resume.json"
        atlas_workflows.save_team_run(path, run)
        self.git(self.execution, "add", "resume.json"); self.git(self.execution, "commit", "-qm", "declared resume")
        self.pins["execution_checkouts"][0]["head"] = self.head(self.execution)
        expected = orchestrator._cycle_guard_expected(operation.to_dict(), template)
        self.item["workflow_runs"] = [{"contract_hash": expected["contract_hash"], "rework_count": 0,
            "team_run": atlas_workflows.team_run_summary(template, run), "artifacts": {"team_run_path": str(path)}}]
        self.write_queue()
        self.extra_inputs.append(("entry_file", path)); self.repin()
        return path


class InputGuardTests(unittest.TestCase):
    def healthy(self, frame):
        self.assertEqual(set(frame), {"changed", "reason", "head_changed", "trusted_expectation"})
        self.assertFalse(frame["changed"], frame)
        self.assertIsNone(frame["reason"])
        self.assertFalse(frame["head_changed"])

    def refused(self, fixture, checkpoint="entry", operation=None, *, reason="input_changed", head=False):
        before = copy.deepcopy(fixture.frozen)
        frame = fixture.observe(checkpoint, operation)
        self.assertEqual(frame, {"changed": True, "reason": reason, "head_changed": head, "trusted_expectation": None})
        self.assertEqual(fixture.frozen, before)
        return frame

    def test_input_guard_fresh_shape_expectations_and_write_once_custody(self):
        f = InputGuardFixture(self)
        self.healthy(f.observe())
        self.assertEqual(set(f.frozen), {"pins_path", "pins_raw_sha256", "cycle_id", "source_snapshot", "progress_by_item"})
        self.assertEqual(set(f.frozen["source_snapshot"]), {"input_digests", "template_candidates", "runtime_head", "execution_heads", "entry_changes", "immutable_inputs", "expected_static"})
        self.assertEqual(f.frozen["progress_by_item"], {f.source_id: {"run_id": None, "completed_roles": []}})
        frame = f.observe("before_claim", f.operation().to_dict()); self.healthy(frame)
        expected = frame["trusted_expectation"]
        self.assertEqual(len(expected["roles"]), 5)
        self.assertEqual(expected["completed_roles_before"], [])
        self.assertIsNone(expected["run_id"])
        expected["roles"][0]["required_outputs"].append("foreign")
        self.assertEqual(len(f.frozen["source_snapshot"]["expected_static"][f.source_id]["roles"][0]["required_outputs"]), 3)
        self.refused(f)
        self.healthy(f.observe("before_step"))

    def test_input_guard_five_real_stages_move_artifacts_keep_run_and_provider_rollup(self):
        from unittest.mock import patch
        f = InputGuardFixture(self, source_id="Unicode/é")
        self.healthy(f.observe())
        f.jobs.mkdir(parents=True)
        run_id = None
        seen_paths = []
        for number in range(5):
            with self.subTest(role=number):
                self.healthy(f.observe("before_step"))
                selected = f.operation()
                before = f.observe("before_claim", selected.to_dict()); self.healthy(before)
                claimed = f.provider.claim(selected)
                held = f.observe("after_claim", claimed.to_dict()); self.healthy(held)
                result = f.stage(claimed, number)
                after = f.observe("after_worker", claimed.to_dict()); self.healthy(after)
                self.assertEqual(after["trusted_expectation"], held["trusted_expectation"])
                assessment = orchestrator._bounded_result_assessment(result.to_dict(), held["trusted_expectation"])
                self.assertEqual(assessment["decision"], "done_candidate" if number == 4 else "continue_candidate")
                path = result.evidence["team_run_path"]; seen_paths.append(path)
                run_id = run_id or result.evidence["team_run"]["run_id"]
                self.assertEqual(result.evidence["team_run"]["run_id"], run_id)
                reads = []
                original = Path.read_text
                def read_text(path, *args, **kwargs):
                    if path.name == "team-rollup.md":
                        reads.append(str(path))
                    return original(path, *args, **kwargs)
                with patch.object(Path, "read_text", read_text):
                    f.settle(claimed, result)
                self.assertEqual(reads, [result.evidence["team_rollup_path"]])
                self.assertEqual(Path(reads[0]).parent, Path(path).parent)
                self.healthy(f.observe("before_step"))
                if number < 3:
                    self.assertEqual(result.evidence["goal_acceptance"]["verdict"], "missing")
                else:
                    self.assertEqual(result.evidence["goal_acceptance"]["verdict"], "pass")
        self.assertEqual(len(set(seen_paths)), 5)
        self.assertTrue(all(str(f.jobs) in path for path in seen_paths))
        self.assertEqual(len(f.frozen["progress_by_item"][f.source_id]["completed_roles"]), 5)

    def test_input_guard_declared_entry_resume_and_complete_baseline(self):
        for complete in (False, True):
            with self.subTest(complete=complete):
                f = InputGuardFixture(self)
                f.declared_resume(complete=complete)
                self.healthy(f.observe())
                frame = f.observe("before_claim", f.operation().to_dict()); self.healthy(frame)
                self.assertEqual(frame["trusted_expectation"]["run_id"], "preexisting-logical-run")
                self.assertEqual(len(frame["trusted_expectation"]["completed_roles_before"]), 5 if complete else 1)
                loaded = f.worker().load_resumable_team_run(f.queue, f.source_id, "work-item-change-lifecycle",
                    contract_hash=frame["trusted_expectation"]["contract_hash"], rework_count=0, required=not complete)
                self.assertEqual(loaded.id, "preexisting-logical-run") if not complete else self.assertIsNone(loaded)

    def test_input_guard_template_membership_type_barrier_precedes_all_contents(self):
        from unittest.mock import patch
        for change in ("new", "missing", "symlink", "directory", "fifo"):
            with self.subTest(change=change):
                f = InputGuardFixture(self)
                candidate = f.templates / "extra.json"
                if change == "new": candidate.write_text("new template")
                elif change == "missing": f.template_path.unlink()
                elif change == "symlink": f.template_path.unlink(); f.template_path.symlink_to(f.plan)
                elif change == "directory": f.template_path.unlink(); f.template_path.mkdir()
                else:
                    import os
                    f.template_path.unlink(); os.mkfifo(f.template_path)
                original = orchestrator._cycle_guard_read
                reads = []
                def reader(path):
                    reads.append(path)
                    return original(path)
                with patch.object(orchestrator, "_cycle_guard_read", reader):
                    self.refused(f)
                self.assertFalse(set(f.pins["template_source"]["candidates"]) & set(reads))
                self.assertNotIn(str(candidate), reads)

    def test_input_guard_all_read_set_bytes_and_raw_pins_rechecked(self):
        for kind in ("plan", "spec", "role_command_config", "team_template", "registry", "agent_instruction", "entry_file", "raw-pins"):
            for checkpoint in ("entry", "before_step", "before_claim", "after_claim", "after_worker"):
                with self.subTest(kind=kind, checkpoint=checkpoint):
                    f = InputGuardFixture(self)
                    if kind == "entry_file":
                        path = f.execution / "dirty.txt"; path.write_text("declared dirty bytes")
                        f.extra_inputs.append(("entry_file", path))
                        f.pins["execution_checkouts"][0]["entry_changes"] = [{"path": "dirty.txt", "index_state": "untracked", "worktree_state": "untracked",
                            "index_sha256": None, "worktree_sha256": f.sha(path)}]
                        f.repin()
                    operation = f.operation().to_dict() if checkpoint not in {"entry", "before_step"} else None
                    if checkpoint != "entry": self.healthy(f.observe())
                    if kind == "raw-pins":
                        f.pins_path.write_bytes(f.pins_path.read_bytes() + b" ")
                    else:
                        path = Path(next(row["path"] for row in f.pins["inputs"] if row["kind"] == kind))
                        path.write_bytes(path.read_bytes() + b"\nchanged")
                    self.refused(f, checkpoint, operation)

    def test_input_guard_lifecycle_result_counters_new_items_do_not_change_fingerprint(self):
        f = InputGuardFixture(self)
        self.healthy(f.observe())
        initial = copy.deepcopy(f.frozen["source_snapshot"])
        f.item.update(status="running", state="running", claim={"owner": "synthetic"}, result={"status": "ready"}, evidence=["mutable"],
            lifecycle={"state": "running", "rework_count": 9}, previous_claims=[{"owner": "old"}], process_uncertainty={"status": "resolved"})
        f.payload["work_items"].append({"id": "new-unadmitted", "goal": "does not join cycle"})
        f.write_queue()
        self.healthy(f.observe("before_step"))
        self.assertEqual(f.frozen["source_snapshot"], initial)
        self.assertEqual(set(f.frozen["progress_by_item"]), {f.source_id})

    def test_input_guard_immutable_effective_fields_rework_and_dependency_drift(self):
        mutations = [lambda f: f.item.update(goal="Changed instructions"), lambda f: f.item.update(title="Changed title"),
            lambda f: f.item["scheduler"].update(write_scope=["b.txt"]), lambda f: f.item["scheduler"].update(depends_on=["foreign"]),
            lambda f: f.item["scheduler"].update(workflow_kind="review"), lambda f: f.item["scheduler"].update(required_outputs=["foreign"]),
            lambda f: f.item.update(labels=["priority:p0"]), lambda f: f.item["scheduler"].update(parallel_group="other"),
            lambda f: f.item.update(previous_attempts=[{"reason": "new rework", "evidence": ["changed"]}]),
            lambda f: f.item["metadata"]["source_plan"].update(hash="f" * 64), lambda f: f.item.update(operation_id="foreign-operation")]
        for index, mutation in enumerate(mutations):
            with self.subTest(field=index):
                f = InputGuardFixture(self); self.healthy(f.observe()); mutation(f); f.write_queue()
                self.refused(f, "before_step")

    def test_input_guard_closure_completed_dependency_is_pinned_and_not_dispatchable(self):
        f = InputGuardFixture(self)
        dependency = copy.deepcopy(f.item)
        dependency.update(id="dependency", operation_id="operation:dependency", status="done", goal="Completed dependency goal")
        dependency["scheduler"]["workflow_kind"] = "generic"
        dependency["scheduler"]["team_template"] = ""
        f.item["scheduler"]["depends_on"] = ["dependency"]
        f.payload["work_items"].append(dependency); f.write_queue(); f.repin()
        self.healthy(f.observe())
        self.assertEqual(set(f.frozen["source_snapshot"]["immutable_inputs"]), {f.source_id, "dependency"})
        self.assertEqual(set(f.frozen["source_snapshot"]["expected_static"]), {f.source_id})
        self.refused(f, "before_claim", f.provider.project(dependency).to_dict())
        dependency["goal"] = "Changed dependency instructions"; f.write_queue()
        self.refused(f, "before_step")

    def test_input_guard_execution_scope_add_delete_rename_and_commit(self):
        for mode in ("in-scope", "out-of-scope", "delete", "rename", "commit-in", "commit-out", "runtime-dirty", "runtime-unrelated", "runtime-head"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); self.healthy(f.observe())
                if mode in {"in-scope", "commit-in"}: (f.execution / "a.txt").write_text("new scoped bytes")
                elif mode in {"out-of-scope", "commit-out"}: (f.execution / "outside.txt").write_text("escaped bytes")
                elif mode == "delete": (f.execution / "outside.txt").unlink()
                elif mode == "rename": (f.execution / "a.txt").rename(f.execution / "outside-new.txt")
                elif mode == "runtime-dirty": (f.runtime / "templates/local-automation-runtime/runtime.py").write_text("modified runtime")
                elif mode == "runtime-unrelated":
                    (f.runtime / "notes.md").write_text("unrelated")
                    (f.runtime / "unrelated-link").symlink_to(f.plan)
                elif mode == "runtime-head":
                    (f.runtime / "notes.md").write_text("committed unrelated"); f.commit(f.runtime)
                if mode.startswith("commit-"): f.commit(f.execution)
                if mode in {"in-scope", "runtime-unrelated"}: self.healthy(f.observe("before_step"))
                else:
                    self.refused(f, "before_step", reason="out_of_scope_change" if mode in {"out-of-scope", "delete", "rename", "commit-out"} else "input_changed",
                        head=mode.startswith("commit-") or mode == "runtime-head")

    def test_input_guard_entry_index_and_worktree_exact_states(self):
        for mode in ("modified", "staged", "staged-and-modified", "added", "deleted", "staged-deleted", "untracked"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                path = f.execution / ("new.txt" if mode in {"added", "untracked"} else "a.txt")
                if mode in {"deleted", "staged-deleted"}:
                    path.unlink()
                else:
                    path.write_text("entry dirty " + mode)
                if mode in {"staged", "staged-and-modified", "added", "staged-deleted"}: f.git(f.execution, "add", "-A")
                if mode == "staged-and-modified": path.write_text("worktree differs from staged")
                _, tree, index, paths = orchestrator._cycle_guard_checkout(str(f.execution))
                rows = orchestrator._cycle_guard_changes(str(f.execution), tree, index, paths)
                f.pins["execution_checkouts"][0]["entry_changes"] = rows
                if path.exists(): f.extra_inputs.append(("entry_file", path))
                f.repin(); self.healthy(f.observe())
                self.assertEqual(f.frozen["source_snapshot"]["entry_changes"][str(f.execution)], rows)
                self.healthy(f.observe("before_step"))
                if rows[0]["index_sha256"]:
                    f.pins["execution_checkouts"][0]["entry_changes"][0]["index_sha256"] = "f" * 64
                    f.write_pins(); self.refused(f)

    def test_input_guard_unexpected_entry_changes_and_layer_digest_mismatch(self):
        for mode in ("untracked", "deletion", "staged", "symlink", "ignored"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                if mode == "untracked": (f.execution / "new.txt").write_text("unexpected")
                elif mode == "deletion": (f.execution / "a.txt").unlink()
                elif mode == "staged": (f.execution / "a.txt").write_text("unexpected staged"); f.git(f.execution, "add", "a.txt")
                elif mode == "symlink": (f.execution / "a.txt").unlink(); (f.execution / "a.txt").symlink_to(f.plan)
                else:
                    (f.execution / ".gitignore").write_text("ignored.txt\n"); f.commit(f.execution)
                    f.pins["execution_checkouts"][0]["head"] = f.head(f.execution); f.write_pins()
                    (f.execution / "ignored.txt").write_text("ignored is still untracked")
                self.refused(f)

    def test_input_guard_shape_cycles_and_partial_initialization_refuse_before_read(self):
        from unittest.mock import patch
        for mutation in (lambda f: f.frozen.pop("cycle_id"), lambda f: f.frozen.update(cycle_id="stale"),
            lambda f: f.frozen.update(extra="owner"), lambda f: f.frozen.update(progress_by_item=[]),
            lambda f: f.frozen.update(pins_raw_sha256=True)):
            f = InputGuardFixture(self); mutation(f)
            with patch.object(orchestrator, "_cycle_guard_read", side_effect=AssertionError("must refuse before reads")):
                self.refused(f)
        f = InputGuardFixture(self)
        f.frozen["progress_by_item"][f.source_id] = {"run_id": None, "completed_roles": []}
        self.refused(f)
        f = InputGuardFixture(self); self.healthy(f.observe())
        for checkpoint, operation in (("unknown", None), ("entry", {}), ("before_claim", None)):
            self.refused(f, checkpoint, operation)

    def test_input_guard_selector_registry_first_zero_one_multiple_and_sources(self):
        import atlas_workflows
        from unittest.mock import patch
        f = InputGuardFixture(self)
        # Registry shadows a Markdown reference, so its nonexistent local root
        # must not constrain the derived root or cause a fallback probe.
        f.registry_value["agents"]["shadow"] = {"ref": "agents/test-engineer.md", "source": str(f.instructions[1])}
        f.registry.write_text(json.dumps(f.registry_value)); f.repin()
        self.healthy(f.observe()); self.assertEqual(f.selectors()["agent_root"], str(f.agent_root))
        template = atlas_workflows.load_team_template(f.template_path)
        registry = atlas_workflows.load_agent_registry(f.registry)
        resolved = atlas_workflows.resolve_role_agent(template.roles[1], registry=registry, agent_root=f.agent_root)
        self.assertEqual(resolved.source, str(f.instructions[1]))
        for source in ("agents/relative.md", "https://example.invalid/instruction", str(f.inputs_root / "undeclared.md")):
            with self.subTest(source=source):
                f = InputGuardFixture(self)
                f.registry_value["agents"]["implementation"]["source"] = source
                f.registry.write_text(json.dumps(f.registry_value)); f.repin()
                self.refused(f)
        f = InputGuardFixture(self)
        other = f.inputs_root / "other-registry.json"; other.write_text('{"agents":{"other":{"source":""}}}')
        f.extra_inputs.append(("registry", other)); f.repin()
        original = orchestrator._cycle_guard_read
        with patch.object(orchestrator, "_cycle_guard_read", side_effect=lambda path: (_ for _ in ()).throw(AssertionError("registry content read")) if path in {str(f.registry), str(other)} else original(path)):
            self.refused(f)
        f = InputGuardFixture(self)
        for role in f.template_value["roles"]:
            role["agent_ref"] = role["id"]
        f.template_path.write_text(json.dumps(f.template_value)); f.registry = None; f.repin()
        self.healthy(f.observe()); self.assertIsNone(f.selectors()["agent_registry_path"]); self.assertIsNone(f.selectors()["agent_root"])

    def test_input_guard_selector_root_ambiguity_unresolved_uri_and_absolute_sentinel(self):
        import atlas_workflows
        for mode in ("ambiguous", "absent", "uri", "absolute"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                if mode == "ambiguous":
                    for instruction in list(f.instructions):
                        alternate = f.inputs_root / "other-instructions" / "agents" / instruction.name
                        alternate.parent.mkdir(parents=True, exist_ok=True); alternate.write_text("different " + instruction.name)
                        f.instructions.append(alternate)
                elif mode == "absent": f.instructions = f.instructions[:1]
                elif mode == "uri": f.registry = None
                else:
                    for role in f.template_value["roles"]:
                        if role["agent_ref"].startswith("agents/"):
                            role["agent_ref"] = str(f.agent_root / role["agent_ref"])
                    f.template_path.write_text(json.dumps(f.template_value))
                f.repin()
                if mode != "absolute": self.refused(f)
                else:
                    self.healthy(f.observe()); selectors = f.selectors()
                    self.assertEqual(selectors["agent_root"], str(f.queue.parent))
                    template = atlas_workflows.load_team_template(f.template_path)
                    self.assertIsNone(atlas_workflows.resolve_role_agent(template.roles[1], agent_root=None))
                    self.assertEqual(atlas_workflows.resolve_role_agent(template.roles[1], agent_root=selectors["agent_root"]).source, str(f.instructions[0]))

    def test_input_guard_declared_resume_drift_missing_metadata_and_loaded_evidence(self):
        mutations = {
            "contract": lambda f, p: f.item["workflow_runs"][-1].update(contract_hash="f" * 64),
            "rework": lambda f, p: f.item["workflow_runs"][-1].update(rework_count=1),
            "missing-path": lambda f, p: f.item["workflow_runs"][-1].update(artifacts={}),
            "undeclared": lambda f, p: f.item["workflow_runs"][-1]["artifacts"].update(team_run_path=str(f.root / "unreadable-foreign.json")),
            "newest-wrong": lambda f, p: f.item["workflow_runs"].append({"team_run": {"template_id": "foreign"}}),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                f = InputGuardFixture(self); path = f.declared_resume(); mutate(f, path); f.write_queue()
                self.refused(f)
        for mode in ("identity", "run-id", "role-key", "outputs", "goal", "summary", "missing", "symlink", "hardlink"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); path = f.declared_resume()
                if mode == "missing": path.unlink()
                elif mode == "symlink": path.unlink(); path.symlink_to(f.plan)
                elif mode == "hardlink":
                    import os
                    os.link(path, f.execution / "hardlink.json")
                elif mode == "summary": f.item["workflow_runs"][-1]["team_run"]["work_item_id"] = "foreign"; f.write_queue()
                else:
                    value = json.loads(path.read_text())
                    if mode == "identity": value["work_item_id"] = "foreign"
                    elif mode == "run-id": value["id"] = "foreign"
                    elif mode == "role-key": value["role_results"]["implementation"]["role_id"] = "foreign"
                    elif mode == "outputs": value["role_results"]["implementation"]["outputs"] = {}
                    else: value["role_results"]["unknown-goal"] = value["role_results"]["implementation"]
                    path.write_text(json.dumps(value))
                    # Pin malformed bytes deliberately, so content validation is
                    # independently tested rather than only hash refusal.
                    f.git(f.execution, "add", "resume.json"); f.git(f.execution, "commit", "-qm", "malformed resume fixture")
                    f.pins["execution_checkouts"][0]["head"] = f.head(f.execution); f.repin()
                self.refused(f)

    def test_input_guard_owned_resume_path_refusal_precedes_target_probe(self):
        from unittest.mock import patch
        for mode in ("foreign-cycle", "lookalike", "traversal", "uri", "extra-level", "wrong-slug", "bad-uuid", "pre-entry"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); self.healthy(f.observe()); f.jobs.mkdir(parents=True)
                operation = f.provider.claim(f.operation()); result = f.stage(operation, 0); f.settle(operation, result)
                path = Path(result.evidence["team_run_path"])
                if mode == "foreign-cycle": bad = str(path).replace("a" * 32 + ".jobs", "b" * 32 + ".jobs")
                elif mode == "lookalike": bad = str(path).replace("a" * 32 + ".jobs", "a" * 32 + ".jobs-lookalike")
                elif mode == "traversal": bad = str(path.parent / ".." / path.parent.name / "team-run.json")
                elif mode == "uri": bad = "file://" + str(path)
                elif mode == "extra-level": bad = str(path.parent / "extra" / "team-run.json")
                elif mode == "wrong-slug": bad = str(path).replace("atlas-work-item-work-123-", "atlas-work-item-other-")
                elif mode == "bad-uuid": bad = str(path).replace("00000000000000000000000000000001", "unknown")
                else: bad = str(path)
                f.item["workflow_runs"][-1]["artifacts"]["team_run_path"] = bad; f.write_queue()
                if mode == "pre-entry": f.frozen["source_snapshot"] = None; f.frozen["progress_by_item"].clear()
                original = orchestrator._cycle_guard_read
                def reader(target):
                    if target == bad: raise AssertionError("inadmissible artifact target read")
                    return original(target)
                with patch.object(orchestrator, "_cycle_guard_read", reader):
                    self.refused(f, "entry" if mode == "pre-entry" else "before_step")

    def test_input_guard_owned_resume_held_progress_links_missing_and_safe_id_collision(self):
        for mode in ("missing", "symlink", "ancestor-link", "wrong-run", "wrong-item-collision", "progress", "contract", "rework"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); self.healthy(f.observe()); f.jobs.mkdir(parents=True)
                operation = f.provider.claim(f.operation()); result = f.stage(operation, 0); f.settle(operation, result)
                path = Path(result.evidence["team_run_path"])
                if mode == "missing": path.unlink()
                elif mode == "symlink": path.unlink(); path.symlink_to(f.plan)
                elif mode == "ancestor-link":
                    saved = path.parent.with_name("saved-invocation"); path.parent.rename(saved); path.parent.symlink_to(saved, target_is_directory=True)
                elif mode in {"wrong-run", "wrong-item-collision"}:
                    value = json.loads(path.read_text())
                    if mode == "wrong-run": value["id"] = "foreign-logical-run"
                    else:
                        value["work_item_id"] = "work?123"
                        self.assertEqual(orchestrator.atlas_work_items.safe_id(value["work_item_id"]), orchestrator.atlas_work_items.safe_id(f.source_id))
                    path.write_text(json.dumps(value))
                elif mode == "progress": f.frozen["progress_by_item"][f.source_id]["completed_roles"] = []
                elif mode == "contract": f.item["workflow_runs"][-1]["contract_hash"] = "f" * 64; f.write_queue()
                else: f.item["lifecycle"]["rework_count"] = 1; f.write_queue()
                self.refused(f, "before_step")

    def test_input_guard_canonical_paths_hardlinks_and_reference_declarations(self):
        for mode in ("queue-link", "input-link", "checkout-alias", "input-hardlink", "undeclared-spec", "undeclared-plan", "deleted-closure", "duplicate-id"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                if mode == "queue-link":
                    moved = f.root / "actual-queue.json"; f.queue.rename(moved); f.queue.symlink_to(moved)
                elif mode == "input-link":
                    moved = f.inputs_root / "actual-plan.md"; f.plan.rename(moved); f.plan.symlink_to(moved)
                elif mode == "checkout-alias":
                    alias = f.root / "execution-alias"; alias.symlink_to(f.execution, target_is_directory=True)
                    f.item["scheduler"]["execution_repo"] = str(alias); f.pins["execution_checkouts"][0]["checkout_path"] = str(alias)
                    f.write_queue(); f.repin()
                elif mode == "input-hardlink":
                    import os
                    os.link(f.plan, f.inputs_root / "plan-hardlink.md")
                elif mode == "undeclared-spec":
                    f.pins["inputs"] = [row for row in f.pins["inputs"] if row["kind"] != "spec"]; f.write_pins()
                elif mode == "undeclared-plan":
                    f.pins["inputs"] = [row for row in f.pins["inputs"] if row["kind"] != "plan"]; f.write_pins()
                elif mode == "deleted-closure": f.payload["work_items"].clear(); f.write_queue()
                else: f.payload["work_items"].append(copy.deepcopy(f.item)); f.write_queue()
                self.refused(f)

    def test_input_guard_safe_git_ignores_external_helpers_and_ambient_configuration(self):
        import os
        from unittest.mock import patch
        f = InputGuardFixture(self)
        marker = f.root / "forbidden-helper-ran"
        helper = f.root / "helper.sh"; helper.write_text("#!/bin/sh\ntouch '" + str(marker) + "'\nexit 1\n"); helper.chmod(0o755)
        f.git(f.execution, "config", "core.fsmonitor", str(helper))
        f.git(f.execution, "config", "diff.external", str(helper))
        f.git(f.execution, "config", "core.hooksPath", str(helper))
        with patch.dict(os.environ, {"GIT_DIR": "/unrelated", "GIT_WORK_TREE": "/unrelated", "GIT_EXTERNAL_DIFF": str(helper), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": str(helper)}):
            self.healthy(f.observe()); (f.execution / "a.txt").write_text("allowed change")
            self.healthy(f.observe("before_step"))
        self.assertFalse(marker.exists())

    def test_input_guard_actual_adapter_provider_journal_five_stage_composition(self):
        from unittest.mock import patch
        f = InputGuardFixture(self)
        limits = {"max_steps": 8, "max_claims": 7, "max_roles": 6, "role_max": 1, "cycle_seconds": 100,
            "worker_timeout_seconds": 10, "worker_termination_grace_seconds": 0, "stop_file": str(f.root / "stop")}
        inputs = {"queue_path": str(f.queue), "pins_path": str(f.pins_path), "pins_raw_sha256": f.frozen["pins_raw_sha256"],
            "cycle_id": f.frozen["cycle_id"], "entry_monotonic": 0, "limits": limits, "admitted_item_ids": [f.source_id],
            "progress_by_item": f.frozen["progress_by_item"]}
        journal = orchestrator._CycleJournal(str(f.queue), f.pins, f.frozen["pins_raw_sha256"], limits,
            cycle_id=f.frozen["cycle_id"], acknowledged_closures={})
        calls = []
        class Worker:
            def run(self, operation, store_path, *, cancel_event):
                self_number = len(calls); calls.append(operation.source_id)
                return f.stage(operation, self_number)
        class Cancellation:
            def is_set(self): return False
        initialized = False
        def guard(checkpoint, operation):
            nonlocal initialized
            if checkpoint == "before_step" and not initialized:
                self.assertTrue(journal._opened)
                f.jobs.mkdir(); initialized = True
            return f.observe(checkpoint, operation)
        with patch.object(orchestrator.common, "read_config", side_effect=AssertionError("ambient config forbidden")):
            result = orchestrator._run_bounded_cycle(inputs, provider=f.provider, worker_factory=lambda allowance: Worker(),
                monotonic=lambda: 0, cancellation=Cancellation(), journal=journal, guard=guard)
        self.assertFalse(result["unresolved"], result)
        self.assertEqual(result["terminal_outcome"], "completed", result)
        self.assertEqual(len(calls), 5)
        self.assertIsNotNone(result["closure_witness"])
        self.assertEqual(len(result["progress_by_item"][f.source_id]["completed_roles"]), 5)


    def test_input_guard_exact_missing_file_scope_refuses_directory_and_link_substitution(self):
        for mode in ("file", "directory", "ancestor-link"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                f.item["scheduler"]["write_scope"] = ["planned/new.py" if mode == "ancestor-link" else "new.py"]
                f.write_queue(); f.repin(); self.healthy(f.observe())
                if mode == "file":
                    (f.execution / "new.py").write_text("new scoped file")
                    self.healthy(f.observe("before_step"))
                elif mode == "directory":
                    (f.execution / "new.py").mkdir(); (f.execution / "new.py/extra.py").write_text("escaped descendant")
                    self.refused(f, "before_step", reason="out_of_scope_change")
                else:
                    (f.execution / "planned").symlink_to(f.inputs_root, target_is_directory=True)
                    self.refused(f, "before_step", reason="out_of_scope_change")

    def test_input_guard_resume_metadata_barrier_precedes_declared_artifact_hash_read(self):
        from unittest.mock import patch
        for mode in ("contract", "rework", "newest-template", "missing-path"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); path = f.declared_resume()
                if mode == "contract": f.item["workflow_runs"][-1]["contract_hash"] = "f" * 64
                elif mode == "rework": f.item["workflow_runs"][-1]["rework_count"] = 1
                elif mode == "newest-template": f.item["workflow_runs"].append({"team_run": {"template_id": "foreign"}})
                else: f.item["workflow_runs"][-1]["artifacts"] = {}
                f.write_queue()
                original = orchestrator._cycle_guard_read
                def reader(target):
                    if target == str(path): raise AssertionError("artifact read preceded resume metadata admission")
                    return original(target)
                with patch.object(orchestrator, "_cycle_guard_read", reader):
                    self.refused(f)

    def test_input_guard_pending_resume_evidence_and_optional_review_shape(self):
        import atlas_workflows
        for mode in ("pending", "malformed-nongate-review", "failed-goal", "dependency-gap"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self); path = f.declared_resume()
                value = json.loads(path.read_text())
                if mode == "pending":
                    value["role_results"]["test-runner"] = atlas_workflows.TeamRunRoleResult("test-runner", "pending", {}).to_dict()
                elif mode == "malformed-nongate-review":
                    value["role_results"]["implementation"]["goal_review"] = {"unexpected": "malformed review"}
                elif mode == "failed-goal":
                    value["role_results"]["semantic-alignment"] = atlas_workflows.TeamRunRoleResult("semantic-alignment", "pending", {},
                        goal_review={"verdict": "fail", "reason": "A stated acceptance condition remains unmet.", "evidence": ["A focused check failed."]}).to_dict()
                else:
                    value["role_results"] = {"test-runner": atlas_workflows.TeamRunRoleResult("test-runner", "complete",
                        {name: "accepted evidence" for name in ("commands_run", "test_results", "coverage_or_gap_notes")}).to_dict()}
                path.write_text(json.dumps(value))
                template = atlas_workflows.load_team_template(f.template_path)
                run = atlas_workflows.TeamRun.from_dict(value); run.refresh_status(template)
                f.item["workflow_runs"][-1]["team_run"] = atlas_workflows.team_run_summary(template, run)
                f.write_queue(); f.commit(f.execution); f.pins["execution_checkouts"][0]["head"] = f.head(f.execution); f.repin()
                if mode == "pending":
                    self.healthy(f.observe())
                    self.assertEqual(f.frozen["progress_by_item"][f.source_id]["completed_roles"], ["implementation"])
                else: self.refused(f)

    def test_input_guard_raw_git_never_executes_clean_filter_or_hides_eol_changes(self):
        for mode in ("filter", "eol"):
            with self.subTest(mode=mode):
                f = InputGuardFixture(self)
                (f.execution / ".gitattributes").write_text("a.txt filter=guard-forbidden\n" if mode == "filter" else "a.txt text eol=lf\n")
                f.commit(f.execution)
                f.pins["execution_checkouts"][0]["head"] = f.head(f.execution); f.repin()
                marker = f.root / "clean-filter-ran"
                if mode == "filter":
                    command = "touch '" + str(marker) + "'; cat"
                    f.git(f.execution, "config", "filter.guard-forbidden.clean", command)
                    f.git(f.execution, "config", "filter.guard-forbidden.required", "true")
                    self.healthy(f.observe()); (f.execution / "a.txt").write_text("scoped replacement")
                    self.healthy(f.observe("before_step")); self.assertFalse(marker.exists())
                else:
                    (f.execution / "a.txt").write_bytes((f.execution / "a.txt").read_bytes().replace(b"\n", b"\r\n"))
                    self.refused(f)

    def test_input_guard_admitted_complete_baseline_skips_actual_claim_and_worker(self):
        f = InputGuardFixture(self); f.declared_resume(complete=True)
        limits = {"max_steps": 2, "max_claims": 1, "max_roles": 1, "role_max": 1, "cycle_seconds": 100,
            "worker_timeout_seconds": 10, "worker_termination_grace_seconds": 0, "stop_file": str(f.root / "stop")}
        inputs = {"queue_path": str(f.queue), "pins_path": str(f.pins_path), "pins_raw_sha256": f.frozen["pins_raw_sha256"],
            "cycle_id": f.frozen["cycle_id"], "entry_monotonic": 0, "limits": limits, "admitted_item_ids": [f.source_id],
            "progress_by_item": f.frozen["progress_by_item"]}
        journal = orchestrator._CycleJournal(str(f.queue), f.pins, f.frozen["pins_raw_sha256"], limits,
            cycle_id=f.frozen["cycle_id"], acknowledged_closures={})
        from unittest.mock import patch
        class Cancellation:
            def is_set(self): return False
        def forbidden(*args, **kwargs): raise AssertionError("complete baseline must not claim or launch")
        with patch.object(f.provider, "claim", forbidden):
            result = orchestrator._run_bounded_cycle(inputs, provider=f.provider, worker_factory=forbidden,
                monotonic=lambda: 0, cancellation=Cancellation(), journal=journal, guard=f.observe)
        self.assertEqual(result["terminal_outcome"], "completed", result)
        self.assertFalse(result["unresolved"])
        self.assertEqual(result["counters"]["claims_reserved"], 0)
        self.assertEqual(result["counters"]["roles_reserved"], 0)
        self.assertEqual(len(result["progress_by_item"][f.source_id]["completed_roles"]), 5)

    def test_input_guard_sizing_exact_worker_formula_and_unqualified_refusal(self):
        import atlas_local_sizing
        import atlas_workflows
        for invalid in (False, True):
            with self.subTest(invalid=invalid):
                f = InputGuardFixture(self)
                purposes = {"implementation": "implementation", "test-runner": "validation", "code-review": "review",
                    "semantic-alignment": "goal-review", "evidence-rollup": "review"}
                f.item["metadata"]["local_execution_v1"] = {"policy_id": "local-luna-unit-v1", "role_purposes": purposes,
                    "changed_interfaces": ["one_file()"], "unresolved_questions": ["unresolved"] if invalid else [], "complexity_flags": []}
                f.write_queue(); f.repin()
                if invalid:
                    self.refused(f)
                else:
                    self.healthy(f.observe())
                    operation = f.operation(); template = atlas_workflows.load_team_template(f.template_path)
                    sizing = atlas_local_sizing.qualify(operation.work_item_context,
                        roles=[{"role_id": role.id, "goal_gate": role.goal_gate} for role in template.roles])
                    self.assertEqual(sizing["status"], "qualified")
                    expected = f.observe("before_claim", operation.to_dict())["trusted_expectation"]
                    self.assertEqual(expected["contract_hash"], orchestrator.atlas_work_items.content_hash({"context": operation.work_item_context,
                        "template": template.to_dict(), "local_sizing": sizing}))

    def test_input_guard_entry_multi_item_initialization_has_no_partial_custody(self):
        f = InputGuardFixture(self)
        other = copy.deepcopy(f.item)
        other.update(id="z-other", operation_id="operation:z-other", goal="A second admitted scoped goal")
        other["scheduler"]["write_scope"] = ["b.txt"]
        other["workflow_runs"] = [{"team_run": {"template_id": "foreign"}}]
        f.payload["work_items"].append(other); f.pins["admitted_item_ids"] = sorted([f.source_id, "z-other"])
        f.write_queue(); f.repin(); self.refused(f)
        self.assertIsNone(f.frozen["source_snapshot"])
        self.assertEqual(f.frozen["progress_by_item"], {})
        other.pop("workflow_runs"); f.write_queue()
        self.healthy(f.observe())
        self.assertEqual(set(f.frozen["progress_by_item"]), {f.source_id, "z-other"})

    def test_input_guard_later_context_shapes_and_snapshot_progress_custody(self):
        for checkpoint in ("before_step", "before_claim", "after_claim", "after_worker"):
            for mutation in (lambda f: f.frozen.update(cycle_id=True),
                             lambda f: f.frozen["source_snapshot"].update(extra="hidden owner"),
                             lambda f: f.frozen["progress_by_item"][f.source_id].update(extra="hidden owner"),
                             lambda f: f.frozen["progress_by_item"].clear()):
                with self.subTest(checkpoint=checkpoint, mutation=mutation):
                    f = InputGuardFixture(self); self.healthy(f.observe()); mutation(f)
                    operation = None if checkpoint == "before_step" else f.operation().to_dict()
                    self.refused(f, checkpoint, operation)

    def test_input_guard_file_template_mode_all_relevant_candidates_and_foreign_operation(self):
        f = InputGuardFixture(self)
        f.pins["template_source"] = {"mode": "file", "path": str(f.template_path), "candidates": [str(f.template_path)]}
        f.write_pins(); self.healthy(f.observe())
        self.healthy(f.observe("before_claim", f.operation().to_dict()))
        foreign = f.operation().to_dict(); foreign["source_id"] = "foreign"
        self.refused(f, "before_claim", foreign)
        f = InputGuardFixture(self)
        extra = f.templates / "unselected.json"
        value = copy.deepcopy(f.template_value); value["id"] = "unselected-lifecycle"
        extra.write_text(json.dumps(value))
        f.extra_inputs.append(("team_template", extra)); f.pins["template_source"]["candidates"] = sorted([str(f.template_path), str(extra)])
        f.repin(); self.healthy(f.observe()); extra.write_text(extra.read_text() + "\nchanged")
        self.refused(f, "before_step")

class BoundedCliTests(unittest.TestCase):
    """Real composition; only the source-location and inference launch are synthetic."""
    def fixture(self):
        f = InputGuardFixture(self)
        f.item["metadata"]["local_execution_v1"] = {
            "policy_id": "local-luna-unit-v1", "role_purposes": {"implementation": "implementation",
                "test-runner": "validation", "code-review": "review", "semantic-alignment": "goal-review", "evidence-rollup": "review"},
            "changed_interfaces": ["Synthetic scoped file"], "unresolved_questions": [], "complexity_flags": []}
        f.write_queue(); f.repin()
        return f

    def argv(self, f, **changes):
        values = {"atlas-work-items": str(f.queue), "atlas-role-command-config": str(f.config),
            "atlas-cycle-pins": str(f.pins_path), "atlas-max-steps": 8, "atlas-max-claims": 8,
            "atlas-max-roles": 8, "atlas-role-max": 1, "atlas-cycle-seconds": 120,
            "atlas-worker-timeout-seconds": 10, "atlas-worker-termination-grace-seconds": 0.2,
            "atlas-stop-file": str(f.root / "stop")}
        values.update(changes)
        return ["--atlas-bounded"] + ["--" + key + "=" + str(value) for key, value in values.items() if value is not None]

    def invoke(self, argv):
        from unittest.mock import patch
        import contextlib, io
        output, error = io.StringIO(), io.StringIO()
        code = 0
        with patch.object(sys, "argv", ["atlas-agent-orchestrator", *argv]), contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            try:
                orchestrator.main()
            except SystemExit as exc:
                code = exc.code
        text = output.getvalue().strip()
        return code, json.loads(text) if text.startswith("{") else None, error.getvalue()

    def run_fixture(self, f, *, argv=None, verdict="pass", hook=None, **patches):
        from unittest.mock import patch
        from contextlib import ExitStack
        import subprocess
        original_popen = subprocess.Popen
        worker_class = orchestrator.atlas_work_items.LocalCommandOperationWorker
        original_init = worker_class.__init__
        constructions, launches, reads = [], [], []
        fake_runtime = f.runtime / "templates/local-automation-runtime"
        producer = '''import os,sys,json
sys.path.insert(0,sys.argv[1])
import atlas_local_sizing
rows=json.load(open(os.environ['ATLAS_TEAM_ROLE_TASKS_FILE']))
tasks=rows['tasks'] if isinstance(rows,dict) else rows
complete={t['role_id'] for t in tasks if t.get('status')=='complete' and not t.get('missing_outputs')}
results=[]
for task in tasks:
 if task['role_id'] in complete or not set(task.get('consumes',[])).issubset(complete): continue
 atlas_local_sizing.assignment_for_task(task)
 review={'verdict':sys.argv[3], 'reason':'Inspected the scoped implementation and substantive verification against its goal.', 'evidence':['Focused synthetic verification satisfies the acceptance contract.']} if task.get('goal_gate') else None
 result={'role_id':task['role_id'],'status':'complete','outputs':{key:'Substantive synthetic '+key for key in task['must_produce']},'evidence':['Finite Python role fixture completed.'],'goal_review':review}
 results.append(result);complete.add(task['role_id'])
 if len(results)>=int(sys.argv[2]) or review and review['verdict']!='pass':break
json.dump(results,open(os.environ['ATLAS_TEAM_ROLE_RESULTS_FILE'],'w'))
'''
        def init(worker, command, **kwargs):
            constructions.append((command, dict(kwargs)))
            return original_init(worker, command, **kwargs)
        def popen(command, *args, **kwargs):
            if isinstance(command, list) and command and command[0] == str(fake_runtime / "atlas-agent-role-runner"):
                launches.append((list(command), dict(kwargs)))
                if hook:
                    hook(len(launches), kwargs)
                command = [sys.executable, "-B", "-c", producer, str(ROOT), command[4], verdict]
            return original_popen(command, *args, **kwargs)
        original_read = Path.read_text
        def read(path, *args, **kwargs):
            if path.name in {"team-rollup.md", "team-run.json"}:
                reads.append(str(path))
            return original_read(path, *args, **kwargs)
        with ExitStack() as stack:
            stack.enter_context(patch.object(orchestrator, "_bounded_cli_runtime", return_value=fake_runtime))
            stack.enter_context(patch.object(orchestrator.atlas_work_items, "__file__", str(fake_runtime / "atlas_work_items.py")))
            stack.enter_context(patch.object(worker_class, "__init__", init))
            stack.enter_context(patch.object(subprocess, "Popen", popen))
            stack.enter_context(patch.object(Path, "read_text", read))
            for name in ("process_once", "process_atlas_work_items_once", "target_repos"):
                stack.enter_context(patch.object(orchestrator, name, side_effect=AssertionError("forbidden legacy " + name)))
            for name in ("read_config", "jobs_dir"):
                stack.enter_context(patch.object(orchestrator.common, name, side_effect=AssertionError("forbidden ambient " + name)))
            for name, value in patches.items():
                stack.enter_context(patch.object(orchestrator, name, value))
            result = self.invoke(argv or self.argv(f))
        return result, constructions, launches, reads

    def test_bounded_cli_five_staged_roles_canonical_factory_and_moving_artifacts(self):
        f = self.fixture()
        (code, result, error), factories, launches, reads = self.run_fixture(f)
        self.assertEqual(code, 0, (result, error))
        self.assertEqual(result["terminal_outcome"], "completed")
        self.assertEqual(len(launches), 5)
        self.assertEqual(len(factories), 5)
        f.reload(); self.assertEqual(f.item["status"], "done")
        paths = [kwargs["env"]["ATLAS_TEAM_RUN_FILE"] for command, kwargs in launches]
        self.assertEqual(len(set(paths)), 5)
        artifacts = [json.loads(Path(path).read_text()) for path in paths]
        self.assertEqual(len({run["id"] for run in artifacts}), 1)
        self.assertEqual([len(run["role_results"]) for run in artifacts], [1, 2, 3, 4, 5])
        self.assertNotIn("semantic-alignment", artifacts[2]["role_results"])
        self.assertEqual(artifacts[3]["role_results"]["semantic-alignment"]["goal_review"]["verdict"], "pass")
        self.assertNotIn("evidence-rollup", artifacts[3]["role_results"])
        roots = {str(Path(path).parent.parent) for path in paths}
        self.assertEqual(len(roots), 1)
        jobs = Path(next(iter(roots)))
        self.assertRegex(jobs.name, r"^[0-9a-f]{32}\.jobs$")
        for command, kwargs in factories:
            self.assertEqual(command, [str(f.runtime / "templates/local-automation-runtime/atlas-agent-role-runner"), "--command-config", str(f.config), "--max-roles", "1"])
            self.assertEqual(kwargs, {"jobs_dir": jobs, "templates_dir": str(f.templates), "agent_registry_path": str(f.registry),
                "agent_root": str(f.agent_root), "timeout_seconds": 10.0, "termination_grace_seconds": 0.2})
        self.assertTrue(any(Path(path).name == "team-rollup.md" for path in reads))
        self.assertTrue(all(Path(path).is_relative_to(jobs) for path in reads))
        receipt = next(jobs.parent.glob("*.jsonl"))
        events = orchestrator._decode_cycle_receipt(receipt.read_bytes())
        self.assertEqual({event["cycle_id"] for event in events}, {jobs.stem})
        self.assertEqual(events[-1]["event"], "closed")
        self.assertEqual(result["counters"]["observed_completed_roles"], 5)

    def test_bounded_cli_required_options_duplicates_equal_and_forbidden_mixes(self):
        from unittest.mock import patch
        f = self.fixture(); base = self.argv(f)
        with patch.object(orchestrator, "_cycle_guard_read", side_effect=AssertionError("must refuse before reads")), patch.object(orchestrator, "process_once", side_effect=AssertionError("legacy")):
            for index in range(len(base)):
                with self.subTest(missing=base[index]):
                    code, result, error = self.invoke(base[:index] + base[index + 1:])
                    self.assertEqual(code, 2); self.assertIsNone(result)
            for option in ["--daemon", "--publish", "--dry-run", "--atlas-work-item-command=", "--sleep-seconds=60", "--limit=20", "--repos-file=", "--triage-needs-human", "--dispatch-deploy-candidates", "--auto-queue-max=1", "--no-write-scope-locks", "--atlas-role-max=1", "--atlas-max-st=1"]:
                with self.subTest(option=option):
                    self.assertEqual(self.invoke(base + [option])[0], 2)

    def test_bounded_cli_abbreviations_without_mode_refuse_and_legacy_stays_ordinary(self):
        from unittest.mock import patch
        for option in ["--atlas-cycle-pin=/tmp/x", "--atlas-max-st=1", "--atlas-max-cl=1", "--atlas-max-ro=1", "--atlas-cycle-sec=1", "--atlas-worker-timeout-sec=1", "--atlas-worker-termination-grace-sec=0", "--atlas-stop-fil=/tmp/x"]:
            with self.subTest(option=option), patch.object(orchestrator, "process_once", side_effect=AssertionError("legacy reached")):
                self.assertEqual(self.invoke(["--once", option])[0], 2)
        with patch.object(orchestrator, "process_once", return_value=0) as legacy:
            self.assertEqual(self.invoke(["--once"])[0], 0); legacy.assert_called_once()

    def test_bounded_cli_numeric_and_path_domains(self):
        f = self.fixture()
        for key, value in [("atlas-max-steps", 0), ("atlas-max-claims", -1), ("atlas-max-roles", "1.5"), ("atlas-role-max", 101),
            ("atlas-cycle-seconds", "nan"), ("atlas-cycle-seconds", "inf"), ("atlas-worker-timeout-seconds", 0),
            ("atlas-worker-termination-grace-seconds", -1), ("atlas-work-items", "relative.json"), ("atlas-stop-file", str(f.root / ".." / "stop"))]:
            with self.subTest(key=key, value=value):
                (code, result, error), factories, launches, _ = self.run_fixture(f, argv=self.argv(f, **{key: value}))
                self.assertEqual(code, 2, (result, error)); self.assertFalse(launches); self.assertFalse(factories)

    def test_bounded_cli_explicit_qualified_routing_required_before_claim(self):
        for contract in ["missing", None, [], {}, {"policy_id": "wrong"}]:
            with self.subTest(contract=contract):
                f = self.fixture()
                if contract == "missing": f.item["metadata"].pop("local_execution_v1")
                else: f.item["metadata"]["local_execution_v1"] = contract
                f.write_queue(); f.repin()
                (code, result, error), factories, launches, _ = self.run_fixture(f)
                self.assertEqual(code, 2, (result, error)); self.assertFalse(factories); self.assertFalse(launches)
                f.reload(); self.assertEqual(f.item["status"], "ready")

    def test_bounded_cli_source_and_selectors_are_exact(self):
        from unittest.mock import patch
        f = self.fixture()
        with patch.object(orchestrator, "_bounded_cli_runtime", return_value=ROOT):
            code, result, error = self.invoke(self.argv(f))
        self.assertEqual(code, 2); self.assertIn("executing runtime", error)
        for key in ["team-templates", "agent-registry", "agent-root", "atlas-role-command-config", "atlas-work-items"]:
            with self.subTest(key=key):
                (code, result, error), factories, launches, _ = self.run_fixture(f, argv=self.argv(f, **{key: str(f.root / "wrong")}))
                self.assertEqual(code, 2); self.assertFalse(factories); self.assertFalse(launches)

    def test_bounded_cli_signal_restore_normal_preflight_partial_install(self):
        from unittest.mock import patch
        import signal
        f = self.fixture(); original = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        self.run_fixture(f, argv=self.argv(f, **{"atlas-work-items": str(f.root / "wrong")}))
        self.assertEqual({sig: signal.getsignal(sig) for sig in original}, original)
        changes = []
        def install(sig, handler):
            changes.append((sig, handler))
            if sig == signal.SIGTERM: raise RuntimeError("partial installation")
        with patch.object(signal, "signal", install):
            self.assertEqual(self.invoke(self.argv(f))[0], 2)
        self.assertEqual(changes[-1], (signal.SIGINT, original[signal.SIGINT]))
        token = orchestrator._BoundedCliCancellation(str(f.root / "stop"))
        with patch.object(orchestrator, "_cycle_guard_open", side_effect=AssertionError("signal performed IO")):
            token.signal(signal.SIGTERM, None); self.assertTrue(token.is_set())

    def test_bounded_cli_stop_parent_errors_and_presence_latch(self):
        from unittest.mock import patch
        f = self.fixture(); token = orchestrator._BoundedCliCancellation(str(f.root / "stop"))
        self.assertFalse(token.is_set()); (f.root / "stop").symlink_to(f.root / "missing")
        self.assertTrue(token.is_set()); (f.root / "stop").unlink(); self.assertTrue(token.is_set())
        for path in [f.root / "missing" / "stop", f.root / "alias" / "stop"]:
            if path.parent.name == "alias": path.parent.symlink_to(f.inputs_root)
            with self.subTest(path=path):
                token = orchestrator._BoundedCliCancellation(str(path))
                with self.assertRaises(OSError): token.is_set()
                with patch.object(orchestrator, "_cycle_guard_open", side_effect=AssertionError("retried failed inspection")):
                    with self.assertRaises(OSError): token.is_set()
        (f.root / "stop").touch()
        (code, result, _), factories, launches, _ = self.run_fixture(f)
        self.assertEqual(result["terminal_outcome"], "cancelled"); self.assertFalse(factories); self.assertFalse(launches)

    def test_bounded_cli_deadline_charges_preflight_and_restores_signals(self):
        from unittest.mock import patch
        f = self.fixture(); now = [0.0]; original = orchestrator._cycle_guard_read
        def read(path):
            now[0] += 200
            return original(path)
        with patch.object(orchestrator.time, "monotonic", lambda: now[0]):
            (code, result, _), factories, launches, _ = self.run_fixture(f, _cycle_guard_read=read)
        self.assertEqual(result["terminal_outcome"], "cancelled"); self.assertEqual(result["failure"], "deadline")
        self.assertGreaterEqual(result["elapsed_seconds"], 200); self.assertFalse(factories); self.assertFalse(launches)

    def test_bounded_cli_root_ack_before_readiness_and_failure_no_launch(self):
        from unittest.mock import patch
        original = orchestrator._bounded_cli_jobs
        for failure in ["mkdir", "parent_open", "child_open", "child_fsync", "parent_fsync", "collision"]:
            f = self.fixture(); seen = []
            def initialize(root, identity=None):
                if identity is None:
                    receipt = next(root.parent.glob("*.jsonl"))
                    self.assertEqual(orchestrator._decode_cycle_receipt(receipt.read_bytes())[-1]["event"], "opened")
                    seen.append("opened")
                    if failure == "collision": root.mkdir()
                    import os
                    if failure == "mkdir":
                        with patch.object(orchestrator.os, "mkdir", side_effect=OSError("synthetic init fault")):
                            return original(root, identity)
                    if failure in {"parent_open", "child_open", "child_fsync", "parent_fsync"}:
                        name = "open" if failure.endswith("open") else "fsync"
                        actual = getattr(os, name); calls = [0]
                        def fault(*args, **kwargs):
                            calls[0] += 1
                            hit = (failure == "parent_open" or failure == "child_open" and args[0] == root.name
                                or failure == "child_fsync" and calls[0] == 1 or failure == "parent_fsync" and calls[0] == 2)
                            if hit: raise OSError("synthetic init fault")
                            return actual(*args, **kwargs)
                        with patch.object(orchestrator.os, name, fault):
                            return original(root, identity)
                return original(root, identity)
            with self.subTest(failure=failure):
                (code, result, _), factories, launches, _ = self.run_fixture(f, _bounded_cli_jobs=initialize)
                self.assertEqual(code, 2); self.assertEqual(seen, ["opened"]); self.assertFalse(factories); self.assertFalse(launches)
                f.reload(); self.assertEqual(f.item["status"], "ready")

    def test_bounded_cli_captured_cycle_refuses_mutation_before_next_observation(self):
        original = orchestrator._observe_cycle_inputs
        for value in [None, "wrong", "b" * 32, "missing"]:
            f = self.fixture(); calls = []
            def observe(pins, frozen, checkpoint, operation):
                calls.append(checkpoint)
                result = original(pins, frozen, checkpoint, operation)
                if checkpoint == "entry":
                    if value == "missing": frozen.pop("cycle_id")
                    else: frozen["cycle_id"] = value
                return result
            with self.subTest(value=value):
                (code, result, _), factories, launches, _ = self.run_fixture(f, _observe_cycle_inputs=observe)
                self.assertEqual(code, 2); self.assertEqual(calls, ["entry"]); self.assertFalse(launches); self.assertFalse(factories)

    def test_bounded_cli_failed_goal_stops_before_rollup(self):
        f = self.fixture()
        (code, result, _), _, launches, _ = self.run_fixture(f, verdict="fail")
        self.assertEqual(code, 2); self.assertEqual(len(launches), 4)
        f.reload(); self.assertNotEqual(f.item["status"], "done")
        self.assertNotIn("evidence-rollup", f.item["result"]["evidence"]["completed_roles"])

    def test_bounded_cli_declared_resume_and_prior_cycle_refusal(self):
        f = self.fixture(); f.declared_resume()
        (code, result, error), _, launches, _ = self.run_fixture(f)
        self.assertEqual(code, 0, (result, error)); self.assertEqual(len(launches), 4)
        f.reload(); self.assertEqual(f.item["workflow_runs"][-1]["team_run"]["run_id"], "preexisting-logical-run")
        # A fresh invocation cannot reconstruct the previous process-held closure witness.
        (code, result, _), _, launches, _ = self.run_fixture(f)
        self.assertEqual(code, 2); self.assertFalse(launches)

    def test_bounded_cli_two_real_providers_one_queue_single_claim(self):
        from unittest.mock import patch
        f = self.fixture(); provider_type = orchestrator.atlas_work_items.AtlasWorkItemOperationProvider
        competitor = provider_type(orchestrator.atlas_work_items.AtlasWorkItemStore(f.queue), claimed_by="competing-owner")
        stale = competitor.ready_operations()[0]
        original = provider_type.claim; calls = []; competing = []
        def claim(provider, operation):
            if provider is not competitor and not competing:
                competing.append(original(competitor, stale))
            result = original(provider, operation); calls.append((provider, result)); return result
        with patch.object(provider_type, "claim", claim):
            (code, result, _), factories, launches, _ = self.run_fixture(f)
        self.assertIsNotNone(competing[0]); self.assertEqual(len(calls), 1); self.assertIsNone(calls[0][1])
        self.assertFalse(factories); self.assertFalse(launches)
        self.assertEqual(result["counters"]["claims_reserved"], 1)
        f.reload(); self.assertEqual(f.item["claim"]["claimed_by"], "competing-owner"); self.assertNotIn("result", f.item)

    def test_bounded_cli_dependency_chain_and_new_item_exclusion(self):
        f = self.fixture(); second = copy.deepcopy(f.item); second.update(id="work/second", operation_id="operation:second")
        second["scheduler"]["depends_on"] = [f.source_id]
        f.payload["work_items"].append(second); f.pins["admitted_item_ids"].append(second["id"])
        f.write_queue(); f.repin()
        def inject(count, kwargs):
            if count == 1:
                payload = json.loads(f.queue.read_text()); extra = copy.deepcopy(f.item)
                extra.update(id="new/unadmitted", operation_id="new:operation")
                payload["work_items"].append(extra); f.queue.write_text(json.dumps(payload))
        (code, result, error), _, launches, _ = self.run_fixture(f,
            argv=self.argv(f, **{"atlas-role-max": 5, "atlas-max-roles": 10}), hook=inject)
        self.assertEqual(code, 0, (result, error)); self.assertEqual(len(launches), 2)
        states = {item["id"]: item["status"] for item in json.loads(f.queue.read_text())["work_items"]}
        self.assertEqual(states, {f.source_id: "done", second["id"]: "done", "new/unadmitted": "ready"})

    def test_bounded_cli_real_controller_lock_loser_leaves_no_jobs_orphan(self):
        import subprocess
        f = self.fixture()
        key = hashlib.sha256(str(f.queue).encode()).hexdigest(); state = f.queue.parent / ".atlas-supervisor" / key
        state.mkdir(parents=True)
        # A finite child holds the exact OS lock while the real bounded entry attempts it.
        script = "import fcntl,sys; f=open(sys.argv[1],'a+b'); fcntl.flock(f,fcntl.LOCK_EX); print('held',flush=True); sys.stdin.readline()"
        child = subprocess.Popen([sys.executable, "-c", script, str(state / "controller.lock")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            (code, result, _), factories, launches, _ = self.run_fixture(f)
            self.assertEqual(code, 2, result); self.assertFalse(factories); self.assertFalse(launches)
            self.assertEqual(list(state.glob("*.jobs")), [])
        finally:
            child.communicate("release\n", timeout=5)
        self.assertEqual(child.returncode, 0)

    def test_bounded_cli_source_location_canonical_positive_and_copied_driver_refusal(self):
        from unittest.mock import patch
        original = orchestrator._bounded_cli_runtime
        self.assertEqual(original(), ROOT)
        f = self.fixture(); runtime = f.runtime / "templates/local-automation-runtime"
        with patch.object(orchestrator, "__file__", str(runtime / "atlas-agent-orchestrator")), patch.object(orchestrator.common, "RUNTIME_DIR", runtime):
            (code, result, error), _, launches, _ = self.run_fixture(f, _bounded_cli_runtime=original)
        self.assertEqual(code, 0, (result, error)); self.assertEqual(len(launches), 5)
        for driver in [f.root / "copied-driver.py", ROOT / "renamed-orchestrator"]:
            with self.subTest(driver=driver), patch.object(orchestrator, "__file__", str(driver)):
                with self.assertRaises(ValueError): original()

    def test_bounded_cli_partial_final_allowance_and_explicit_selectors(self):
        f = self.fixture()
        argv = self.argv(f, **{"atlas-role-max": 2, "atlas-max-roles": 5, "team-templates": str(f.templates),
            "agent-registry": str(f.registry), "agent-root": str(f.agent_root), "atlas-worker-termination-grace-seconds": 0})
        (code, result, error), factories, launches, _ = self.run_fixture(f, argv=argv)
        self.assertEqual(code, 0, (result, error)); self.assertEqual(len(launches), 3)
        self.assertEqual([command[-1] for command, _ in factories], ["2", "2", "1"])
        self.assertEqual(result["counters"]["roles_reserved"], 5)

    def test_bounded_cli_raw_separated_options_and_explicit_default_role_max(self):
        f = self.fixture(); argv = []
        for option in self.argv(f, **{"atlas-role-max": 100, "atlas-max-roles": 5}):
            argv.extend(option.split("=", 1))
        (code, result, error), factories, launches, _ = self.run_fixture(f, argv=argv)
        self.assertEqual(code, 0, (result, error)); self.assertEqual(len(launches), 1)
        self.assertEqual(factories[0][0][-1], "5")  # A1 allowance, not the declared 100.

    def test_bounded_cli_input_cycle_mutation_refuses_before_guard_reads(self):
        original = orchestrator._run_bounded_cycle
        observed = orchestrator._observe_cycle_inputs
        for value in [None, "wrong", "b" * 32, "missing"]:
            f = self.fixture(); calls = []
            def adapter(inputs, **kwargs):
                if value == "missing": inputs.pop("cycle_id")
                else: inputs["cycle_id"] = value
                # Exercise the captured boundary directly; don't give corrupt inputs to A3.
                frame = kwargs["guard"]("entry", None)
                self.assertEqual(frame, {"changed": True, "reason": "input_changed", "head_changed": False, "trusted_expectation": None})
                return {"terminal_outcome": "input_changed", "unresolved": False}
            def observe(*args): calls.append(args); return observed(*args)
            with self.subTest(value=value):
                (code, result, _), factories, launches, _ = self.run_fixture(f, _run_bounded_cycle=adapter, _observe_cycle_inputs=observe)
                self.assertEqual(code, 2); self.assertFalse(calls); self.assertFalse(launches); self.assertFalse(factories)

    def test_bounded_cli_before_read_resume_admission_no_foreign_content(self):
        original = orchestrator._cycle_guard_read
        for mutation in ["undeclared", "symlink", "missing"]:
            f = self.fixture(); path = f.declared_resume(); forbidden = f.root / "foreign.json"
            forbidden.write_text(path.read_text())
            if mutation == "undeclared":
                f.item["workflow_runs"][0]["artifacts"]["team_run_path"] = str(forbidden); f.write_queue()
            elif mutation == "symlink":
                path.unlink(); path.symlink_to(forbidden)
            else: path.unlink()
            reads = []
            def read(value):
                if str(value) == str(forbidden): raise AssertionError("foreign content read before admission")
                reads.append(str(value)); return original(value)
            with self.subTest(mutation=mutation):
                (code, result, _), factories, launches, _ = self.run_fixture(f, _cycle_guard_read=read)
                self.assertEqual(code, 2); self.assertFalse(launches); self.assertFalse(factories)
                self.assertNotIn(str(forbidden), reads)

    def test_bounded_cli_guard_admits_all_template_candidates_before_content(self):
        f = self.fixture(); extra = f.templates / "new.json"; extra.write_text("untrusted content")
        original = orchestrator._cycle_guard_read; reads = []
        def read(path):
            reads.append(path)
            if str(path) in {str(extra), str(f.template_path)}: raise AssertionError("template read before membership admission")
            return original(path)
        (code, result, _), _, launches, _ = self.run_fixture(f, _cycle_guard_read=read)
        self.assertEqual(code, 2); self.assertFalse(launches)
        self.assertNotIn(str(extra), reads); self.assertNotIn(str(f.template_path), reads)

    def test_bounded_cli_root_inode_replacement_refuses_without_reinitialization(self):
        f = self.fixture(); original = orchestrator._bounded_cli_jobs; calls = []
        def jobs(root, identity=None):
            calls.append(identity)
            result = original(root, identity)
            if identity is None:
                root.rename(root.with_suffix(".displaced")); root.mkdir()
            return result
        (code, result, _), factories, launches, _ = self.run_fixture(f, _bounded_cli_jobs=jobs)
        self.assertEqual(code, 2); self.assertFalse(launches); self.assertFalse(factories)
        self.assertEqual(sum(value is None for value in calls), 1)

    def test_bounded_cli_deadline_worker_construction_charged_no_process(self):
        from unittest.mock import patch
        f = self.fixture(); now = [1.0]
        worker = orchestrator.atlas_work_items.LocalCommandOperationWorker
        original = worker.__init__
        def initialize(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs); now[0] = 200.0; return result
        with patch.object(worker, "__init__", initialize), patch.object(orchestrator.time, "monotonic", lambda: now[0]):
            (code, result, error), factories, launches, _ = self.run_fixture(f)
        self.assertEqual(result["terminal_outcome"], "cancelled", (result, error)); self.assertFalse(launches)
        f.reload(); self.assertTrue(f.item["result"]["evidence"]["supervisor_no_launch"])
        self.assertEqual(result["counters"]["roles_reserved"], 1)

    def test_bounded_cli_signal_during_worker_preserves_original_uncertainty(self):
        import signal
        original = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        f = self.fixture()
        def stop(count, kwargs): signal.raise_signal(signal.SIGTERM)
        (code, result, error), _, launches, _ = self.run_fixture(f, hook=stop)
        self.assertEqual(code, 2); self.assertEqual(len(launches), 1)
        f.reload(); self.assertEqual(f.item["status"], "blocked")
        self.assertFalse(f.item["result"]["evidence"]["invocation_completed"])
        self.assertEqual(f.item["process_uncertainty"]["status"], "unresolved")
        self.assertTrue(result["unresolved"]); self.assertIsNone(result["closure_witness"])
        self.assertEqual({sig: signal.getsignal(sig) for sig in original}, original)

    def test_bounded_cli_stop_created_during_preflight_prevents_claim(self):
        f = self.fixture(); original = orchestrator._observe_cycle_inputs
        def observe(pins, frozen, checkpoint, operation):
            frame = original(pins, frozen, checkpoint, operation)
            if checkpoint == "entry": (f.root / "stop").touch()
            return frame
        (code, result, error), factories, launches, _ = self.run_fixture(f, _observe_cycle_inputs=observe)
        self.assertEqual(result["terminal_outcome"], "cancelled", (result, error)); self.assertFalse(factories); self.assertFalse(launches)
        self.assertEqual(result["counters"]["claims_reserved"], 0)


    def test_bounded_cli_unknown_result_ack_preserves_once_and_releases_lock(self):
        from unittest.mock import patch
        import fcntl, os
        f = self.fixture(); provider = orchestrator.atlas_work_items.AtlasWorkItemOperationProvider
        original = provider.record_result; calls = []
        def record(instance, operation, result):
            calls.append(copy.deepcopy(result.to_dict()))
            original(instance, operation, result)
            raise OSError("lost returned acknowledgment")
        with patch.object(provider, "record_result", record):
            (code, result, error), factories, launches, _ = self.run_fixture(f)
        self.assertEqual(code, 2); self.assertEqual(len(calls), 1); self.assertEqual(len(launches), 1)
        f.reload(); self.assertEqual(f.item["result"], calls[0]); self.assertTrue(result["unresolved"])
        self.assertEqual(result["failure"], "result_unknown"); self.assertIsNone(result["closure_witness"])
        lock = next((f.root / ".atlas-supervisor").glob("*/controller.lock"))
        fd = os.open(lock, os.O_RDWR)
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally: os.close(fd)

    def test_bounded_cli_stop_inspection_permission_failure_is_latched(self):
        from unittest.mock import patch
        f = self.fixture(); token = orchestrator._BoundedCliCancellation(str(f.root / "stop"))
        with patch.object(orchestrator, "_cycle_guard_open", side_effect=PermissionError("uninspectable")) as opening:
            for _ in range(2):
                with self.assertRaises(PermissionError): token.is_set()
            self.assertEqual(opening.call_count, 1)


if __name__ == "__main__":
    unittest.main()
