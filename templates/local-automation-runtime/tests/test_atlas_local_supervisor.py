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


if __name__ == "__main__":
    unittest.main()
