from __future__ import annotations

import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path


RUNTIME = Path(__file__).resolve().parents[1]
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

import atlas_supervised_handoff as handoff
import atlas_workflows


class SupervisedHandoffPureContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        raw = json.loads((RUNTIME / "team-templates" / "work-item-change-lifecycle.json").read_text())
        cls.template = atlas_workflows.TeamTemplate.from_dict(raw)
        cls.context = {
            "title": "Bounded adapter test",
            "goal": "Expose exact role handoff data without mutation.",
            "write_scope": ["src/adapter.py", "tests/test_adapter.py"],
            "acceptance_criteria": [
                "Select a dependency-satisfied role deterministically.",
                "Bind its packet and claim to the observed revision.",
                "Reject conflicting imports without changing the inputs.",
            ],
            "local_execution_v1": {
                "policy_id": "local-luna-unit-v1",
                "role_purposes": {
                    "implementation": "implementation",
                    "test-runner": "validation",
                    "code-review": "review",
                    "semantic-alignment": "goal-review",
                    "evidence-rollup": "review",
                },
                "changed_interfaces": ["supervised local handoff v1"],
                "unresolved_questions": [],
                "complexity_flags": [],
            },
        }

    def make_claim_item(self) -> tuple[dict, dict]:
        claim = {"claimed_by": "supervisor:test", "claimed_at": "2026-10-15T12:00:00Z", "pid": 123}
        item = {
            "id": "WI-HANDOFF", "status": "running", "operation_id": "op-WI-HANDOFF",
            "claim": claim, "lifecycle": {"rework_count": 0}, "working_tree_dirty": True,
        }
        return item, claim

    def make_run(self, results: dict | None = None, *, status: str = "running") -> atlas_workflows.TeamRun:
        return atlas_workflows.TeamRun(
            id="run-1", template_id=self.template.id, work_item_id="WI-HANDOFF",
            status=status, created_at="2026-10-15T12:00:00Z",
            role_results={
                role_id: atlas_workflows.TeamRunRoleResult.from_dict(result)
                for role_id, result in (results or {}).items()
            },
        )

    def prepared(self, run: atlas_workflows.TeamRun | None = None) -> dict:
        item, claim = self.make_claim_item()
        return handoff.prepare_role_handoff(
            item=item, claim=claim, supervisor_id="supervisor:test", context=self.context,
            template=self.template, run=run or self.make_run(), checkout="/repo/atlas",
            revision="a" * 40, generation=1, handoff_id="00000000-0000-4000-8000-000000000001",
            prior_run_snapshot_hash="b" * 64,
        )

    def result_bytes(self, role_id: str, status: str = "complete") -> bytes:
        outputs = {name: f"{name} content" for name in next(role for role in self.template.roles if role.id == role_id).must_produce}
        if role_id == "semantic-alignment":
            goal = {"verdict": "pass", "reason": "All criteria met.", "evidence": ["Observed criteria."]}
        else:
            goal = None
        record = {"role_id": role_id, "status": status, "outputs": outputs,
                  "evidence": ["result artifact"], "notes": "role completed",
                  "contract_issues": [], "goal_review": goal}
        return json.dumps({"role_results": [record]}, sort_keys=True).encode()

    def envelope(self, prepared: dict, result_bytes: bytes) -> dict:
        binding = prepared["binding"]
        assignment = binding["role_assignment"]
        return {
            "binding": copy.deepcopy(binding),
            "host_receipt": {
                "invocation_id": "task:actual-123",
                "transport": "supervised_in_app",
                "checkout": binding["checkout"],
                "revision": binding["revision"],
                "model": assignment["model"],
                "reasoning": assignment["reasoning"],
            },
            "result_sha256": hashlib.sha256(result_bytes).hexdigest(),
        }

    def test_prepare_selects_first_role_and_binds_claim_context_contract_and_packet(self) -> None:
        item, claim = self.make_claim_item()
        item_before, claim_before, context_before = copy.deepcopy(item), copy.deepcopy(claim), copy.deepcopy(self.context)
        result = handoff.prepare_role_handoff(
            item=item, claim=claim, supervisor_id="supervisor:test", context=self.context,
            template=self.template, run=self.make_run(), checkout="/repo/atlas", revision="a" * 40,
            generation=1, handoff_id="00000000-0000-4000-8000-000000000001", prior_run_snapshot_hash="b" * 64,
        )
        binding, packet = result["binding"], result["packet"]
        self.assertEqual(packet["role_id"], "implementation")
        self.assertEqual(binding["claim_fingerprint"], handoff.sha256_json(claim))
        self.assertEqual(binding["context_hash"], handoff.sha256_json(self.context))
        self.assertEqual(binding["contract_hash"], self.prepared()["binding"]["contract_hash"])
        self.assertEqual(binding["packet_hash"], handoff.sha256_json(packet))
        self.assertEqual(binding["run_id"], "run-1")
        self.assertEqual(binding["role_id"], "implementation")
        self.assertEqual(binding["generation"], 1)
        self.assertEqual(binding["revision"], "a" * 40)
        self.assertEqual(binding["role_assignment"]["model"], "gpt-6-luna")
        self.assertEqual((item, claim, self.context), (item_before, claim_before, context_before))

    def test_parallel_review_phase_selects_one_in_template_order(self) -> None:
        results = {
            "implementation": {"role_id": "implementation", "status": "complete", "outputs": {
                "change_summary": "done", "changed_files": "src/a.py", "implementation_notes": "done"}},
            "test-runner": {"role_id": "test-runner", "status": "complete", "outputs": {
                "commands_run": "python -m unittest", "test_results": "pass", "coverage_or_gap_notes": "covered"}},
        }
        prepared = self.prepared(self.make_run(results))
        self.assertEqual(prepared["packet"]["role_id"], "code-review")
        self.assertNotEqual(prepared["packet"]["role_id"], "semantic-alignment")

    def test_failed_goal_gate_or_blocked_run_cannot_unlock_rollup(self) -> None:
        results = {
            "implementation": {"role_id": "implementation", "status": "complete", "outputs": {
                "change_summary": "done", "changed_files": "src/a.py", "implementation_notes": "done"}},
            "test-runner": {"role_id": "test-runner", "status": "complete", "outputs": {
                "commands_run": "python -m unittest", "test_results": "pass", "coverage_or_gap_notes": "covered"}},
            "code-review": {"role_id": "code-review", "status": "complete", "outputs": {
                "findings": "none", "risk_level": "low", "required_fixes": "none"}},
            "semantic-alignment": {"role_id": "semantic-alignment", "status": "blocked", "outputs": {},
                "goal_review": {"verdict": "fail", "reason": "Not aligned.", "evidence": ["criterion missed"]}},
        }
        with self.assertRaises(handoff.HandoffRefusal):
            self.prepared(self.make_run(results, status="blocked"))
        results["semantic-alignment"]["status"] = "complete"
        with self.assertRaises(handoff.HandoffRefusal):
            self.prepared(self.make_run(results))
        results["semantic-alignment"]["goal_review"] = None
        with self.assertRaises(handoff.HandoffRefusal):
            self.prepared(self.make_run(results))

    def test_prior_attempts_are_renormalized_and_malformed_non_goal_results_refuse(self) -> None:
        base = {
            "implementation": {"role_id": "implementation", "status": "complete", "outputs": {
                "change_summary": "done", "changed_files": "src/adapter.py", "implementation_notes": "done"}},
            "test-runner": {"role_id": "test-runner", "status": "complete", "outputs": {
                "commands_run": "python -m unittest", "test_results": "pass", "coverage_or_gap_notes": "covered"}},
        }
        valid_review = {"role_id": "code-review", "status": "complete", "outputs": {
            "findings": "none", "risk_level": "low", "required_fixes": "none"}}
        malformed = [
            {"role_id": "code-review", "status": "complete", "outputs": {}},
            {**valid_review, "outputs": {**valid_review["outputs"], "unexpected": "value"}},
            {**valid_review, "status": "unknown-status"},
        ]
        for bad in malformed:
            with self.subTest(bad=bad):
                run = self.make_run({**base, "code-review": bad})
                before = copy.deepcopy(run.to_dict())
                normalized = copy.deepcopy(run)
                atlas_workflows.apply_role_results(template=self.template, run=normalized, results=[])
                self.assertEqual(normalized.status, "blocked")
                item, claim = self.make_claim_item()
                with self.assertRaises(handoff.HandoffRefusal):
                    handoff.prepare_role_handoff(item=item, claim=claim, supervisor_id="supervisor:test",
                        context=self.context, template=self.template, run=run, checkout="/repo/atlas",
                        revision="a" * 40, generation=1, handoff_id="00000000-0000-4000-8000-000000000003",
                        prior_run_snapshot_hash="b" * 64)
                self.assertEqual(run.to_dict(), before)

    def test_prior_attempt_key_must_match_inner_role_id_without_mutation(self) -> None:
        malformed = {"role_id": "code-review", "status": "complete", "outputs": {
            "change_summary": "done", "changed_files": "src/adapter.py", "implementation_notes": "done"}}
        run = self.make_run({"implementation": malformed})
        before = copy.deepcopy(run.to_dict())
        item, claim = self.make_claim_item()
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.prepare_role_handoff(item=item, claim=claim, supervisor_id="supervisor:test",
                context=self.context, template=self.template, run=run, checkout="/repo/atlas",
                revision="a" * 40, generation=1, handoff_id="00000000-0000-4000-8000-000000000004",
                prior_run_snapshot_hash="b" * 64)
        self.assertEqual(run.to_dict(), before)
    def test_import_accepts_one_bound_terminal_role_and_identical_replay_is_duplicate(self) -> None:
        prepared = self.prepared()
        raw = self.result_bytes("implementation")
        envelope = self.envelope(prepared, raw)
        before = copy.deepcopy((envelope, prepared["binding"], prepared["packet"]))
        accepted = handoff.classify_role_result_import(
            envelope=envelope, result_bytes=raw, expected_binding=prepared["binding"],
            expected_packet=prepared["packet"],
        )
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual((envelope, prepared["binding"], prepared["packet"]), before)
        duplicate = handoff.classify_role_result_import(
            envelope=envelope, result_bytes=raw, expected_binding=prepared["binding"],
            expected_packet=prepared["packet"], accepted_receipts={
                "00000000-0000-4000-8000-000000000001": {"binding": envelope["binding"], "host_receipt": envelope["host_receipt"],
                              "result_sha256": envelope["result_sha256"], "acknowledgement": {"status": "accepted"}},
            },
        )
        self.assertEqual(duplicate, {"status": "duplicate", "handoff_id": "00000000-0000-4000-8000-000000000001", "receipt": {"status": "accepted"}})

    def test_import_refuses_malformed_multi_role_pending_and_wrong_role(self) -> None:
        prepared = self.prepared()
        raw = self.result_bytes("implementation")
        envelope = self.envelope(prepared, raw)
        for malformed in (b"{", b'{"role_results": []}', json.dumps({"role_results": [json.loads(raw)["role_results"][0]] * 2}).encode()):
            with self.subTest(raw=malformed), self.assertRaises(handoff.HandoffRefusal):
                handoff.classify_role_result_import(envelope=envelope, result_bytes=malformed,
                    expected_binding=prepared["binding"], expected_packet=prepared["packet"])
        pending = json.dumps({"role_results": [{"role_id": "implementation", "status": "pending"}]}).encode()
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.classify_role_result_import(envelope=self.envelope(prepared, pending), result_bytes=pending,
                expected_binding=prepared["binding"], expected_packet=prepared["packet"])
        wrong = json.dumps({"role_results": [{"role_id": "test-runner", "status": "complete", "outputs": {}}]}).encode()
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.classify_role_result_import(envelope=self.envelope(prepared, wrong), result_bytes=wrong,
                expected_binding=prepared["binding"], expected_packet=prepared["packet"])

    def test_import_refuses_wrong_owner_claim_revision_context_run_and_receipt(self) -> None:
        prepared = self.prepared()
        raw = self.result_bytes("implementation")
        original = self.envelope(prepared, raw)
        for field, value in (("supervisor_id", "other"), ("revision", "c" * 40),
                             ("context_hash", "d" * 64), ("run_id", "another-run"),
                             ("claim_fingerprint", "e" * 64), ("generation", 2),
                             ("role_id", "test-runner")):
            changed = copy.deepcopy(original)
            body = changed["binding"]
            body[field] = value
            body["binding_hash"] = handoff.sha256_json({key: val for key, val in body.items() if key != "binding_hash"})
            with self.subTest(field=field), self.assertRaises(handoff.HandoffRefusal):
                handoff.classify_role_result_import(envelope=changed, result_bytes=raw,
                    expected_binding=prepared["binding"], expected_packet=prepared["packet"])
        changed = copy.deepcopy(original)
        changed["host_receipt"]["invocation_id"] = ""
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.classify_role_result_import(envelope=changed, result_bytes=raw,
                expected_binding=prepared["binding"], expected_packet=prepared["packet"])
        changed = copy.deepcopy(original)
        changed["host_receipt"]["artifact_path"] = "/caller/controlled/path"
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.classify_role_result_import(envelope=changed, result_bytes=raw,
                expected_binding=prepared["binding"], expected_packet=prepared["packet"])

    def test_prepare_refuses_foreign_claim_malformed_revision_and_unqualified_scope(self) -> None:
        item, claim = self.make_claim_item()
        changed = copy.deepcopy(claim)
        changed["claimed_by"] = "another-supervisor"
        item["claim"] = changed
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.prepare_role_handoff(item=item, claim=changed, supervisor_id="supervisor:test",
                context=self.context, template=self.template, run=self.make_run(), checkout="/repo/atlas",
                revision="a" * 40, generation=1, handoff_id="00000000-0000-4000-8000-000000000002", prior_run_snapshot_hash="b" * 64)
        item, claim = self.make_claim_item()
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.prepare_role_handoff(item=item, claim=claim, supervisor_id="supervisor:test",
                context=self.context, template=self.template, run=self.make_run(), checkout="/repo/atlas",
                revision="abc", generation=1, handoff_id="00000000-0000-4000-8000-000000000002", prior_run_snapshot_hash="b" * 64)
        bad_context = copy.deepcopy(self.context)
        bad_context["local_execution_v1"]["complexity_flags"] = ["security_or_authority"]
        with self.assertRaises(handoff.HandoffRefusal):
            handoff.prepare_role_handoff(item=item, claim=claim, supervisor_id="supervisor:test",
                context=bad_context, template=self.template, run=self.make_run(), checkout="/repo/atlas",
                revision="a" * 40, generation=1, handoff_id="00000000-0000-4000-8000-000000000002", prior_run_snapshot_hash="b" * 64)


if __name__ == "__main__":
    unittest.main()
