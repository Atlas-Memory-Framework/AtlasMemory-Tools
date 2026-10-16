from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

loader = importlib.machinery.SourceFileLoader("atlas_local_sizing_test", str(ROOT / "atlas_local_sizing.py"))
spec = importlib.util.spec_from_loader(loader.name, loader)
sizing = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = sizing
loader.exec_module(sizing)


def make_context(
    *,
    paths: list[str] | None = None,
    criteria: list[str] | None = None,
    purposes: dict[str, str] | None = None,
    interfaces: list[str] | None = None,
    questions: list[str] | None = None,
    flags: list[str] | None = None,
) -> dict:
    return {
        "write_scope": paths if paths is not None else ["src/acceptance.py"],
        "acceptance_criteria": criteria if criteria is not None else [
            "The local operation records a clear acceptance result."
        ],
        "local_execution_v1": {
            "policy_id": "local-luna-unit-v1",
            "role_purposes": purposes if purposes is not None else {"implementation": "implementation"},
            "changed_interfaces": interfaces if interfaces is not None else [],
            "unresolved_questions": questions if questions is not None else [],
            "complexity_flags": flags if flags is not None else [],
        },
    }


class LocalSizingTests(unittest.TestCase):
    CANONICAL_PURPOSES = {
        "implementation": "implementation",
        "test-runner": "validation",
        "local-validation": "validation",
        "deployed-validation": "validation",
        "test-planning": "decomposition",
        "validation": "decomposition",
        "architecture": "decomposition",
        "auth": "decomposition",
        "security": "decomposition",
        "data-models": "decomposition",
        "data-contracts": "decomposition",
        "scaling": "decomposition",
        "runtime-operations": "decomposition",
        "product-semantics": "decomposition",
        "code-review": "review",
        "security-review": "review",
        "evidence-rollup": "review",
        "review-rollup": "review",
        "validation-rollup": "review",
        "rollup-editor": "review",
        "semantic-alignment": "goal-review",
        "semantic-review": "goal-review",
    }

    def default_template_roles(self, filename: str) -> list[dict]:
        payload = json.loads((ROOT / "team-templates" / filename).read_text(encoding="utf-8"))
        return [
            {"role_id": role["id"], "goal_gate": role.get("goal_gate", False)}
            for role in payload["roles"]
        ]

    def test_absent_opt_in_contract_preserves_legacy_route(self) -> None:
        result = sizing.qualify({"write_scope": ["src/a.py"]})
        self.assertEqual(result["status"], "legacy")
        self.assertEqual(result["assignments"], {})
        self.assertEqual(result["policy_version"], 1)

    def test_missing_or_null_contract_blocks_instead_of_falling_back_to_legacy(self) -> None:
        for context in ({"local_execution_v1": None}, {"local_execution_v1": {}}):
            with self.subTest(context=context):
                self.assertEqual(sizing.qualify(context)["status"], "blocked")

    def test_policy_rejects_unknown_fields_and_does_not_echo_values(self) -> None:
        context = make_context()
        context["local_execution_v1"]["provider"] = "private-provider-token-value"
        result = sizing.qualify(context)
        self.assertEqual(result["status"], "blocked")
        rendered = repr(result)
        self.assertIn("provider", rendered)
        self.assertNotIn("private-provider-token-value", rendered)

    def test_unknown_policy_and_purpose_block_without_echoing_policy_value(self) -> None:
        context = make_context()
        context["local_execution_v1"]["policy_id"] = "unknown-private-policy-value"
        result = sizing.qualify(context)
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["policy_id"])
        self.assertNotIn("unknown-private-policy-value", repr(result))

        context = make_context(purposes={"implementation": "autonomous"})
        self.assertEqual(sizing.qualify(context)["status"], "blocked")

    def test_contract_rejects_wrong_types_booleans_and_model_overrides(self) -> None:
        mutations = [
            ("changed_interfaces", True),
            ("unresolved_questions", [False]),
            ("complexity_flags", "migration"),
            ("role_purposes", ["implementation"]),
            ("model", "gpt-6-luna"),
            ("fallback_model", "gpt-6.1-sol"),
        ]
        for key, value in mutations:
            with self.subTest(key=key):
                context = make_context()
                context["local_execution_v1"][key] = value
                self.assertEqual(sizing.qualify(context)["status"], "blocked")

    def test_exact_unit_boundary_qualifies_and_one_step_over_requires_split(self) -> None:
        four_files = ["src/a.py", "src/b.py", "tests/a_test.py", "docs/decision.md"]
        three_criteria = [
            "Users can review the local acceptance result.",
            "The stored evidence remains available after restart.",
            "Invalid review data leaves the operation blocked.",
        ]
        exact = make_context(
            paths=four_files, criteria=three_criteria, interfaces=["local acceptance API"]
        )
        exact_result = sizing.qualify(exact)
        self.assertEqual(exact_result["status"], "qualified")
        self.assertEqual(exact_result["observed_counts"]["write_scope_files"], 4)
        self.assertEqual(exact_result["observed_counts"]["acceptance_criteria"], 3)
        self.assertEqual(exact_result["observed_counts"]["changed_interfaces"], 1)

        too_many_files = make_context(paths=[*four_files, "src/c.py"], criteria=three_criteria)
        self.assertEqual(sizing.qualify(too_many_files)["status"], "split_required")
        too_many_criteria = make_context(
            paths=four_files,
            criteria=[*three_criteria, "The operation keeps all evidence local."],
        )
        self.assertEqual(sizing.qualify(too_many_criteria)["status"], "split_required")
        too_many_interfaces = make_context(interfaces=["public interface one", "public interface two"])
        self.assertEqual(sizing.qualify(too_many_interfaces)["status"], "split_required")

    def test_coding_scope_requires_explicit_small_file_set_and_substantive_criteria(self) -> None:
        bad_paths = [
            "src", "src/", "../outside.py", "src/../outside.py", "/tmp/a.py", "C:/repo/a.py",
            "src/*.py", "src/a\\b.py", "README",
        ]
        for path in bad_paths:
            with self.subTest(path=path):
                result = sizing.qualify(make_context(paths=[path]))
                self.assertEqual(result["status"], "blocked")
        for path in ("Makefile", "LICENSE", "Dockerfile"):
            with self.subTest(conventional_file=path):
                self.assertEqual(sizing.qualify(make_context(paths=[path]))["status"], "qualified")
        self.assertEqual(sizing.qualify(make_context(paths=[]))["status"], "blocked")
        self.assertEqual(sizing.qualify(make_context(criteria=["done"]))["status"], "blocked")
        self.assertEqual(
            sizing.qualify(make_context(paths=["src/a.py", "src/a.py"]))["status"], "blocked"
        )

    def test_exact_extensionless_orchestrator_path_is_accepted_without_broadening_paths(self) -> None:
        orchestrator = "templates/local-automation-runtime/atlas-agent-orchestrator"
        self.assertEqual(sizing.qualify(make_context(paths=[orchestrator]))["status"], "qualified")

        accepted_suffixes = (orchestrator + ".py", orchestrator + ".sh")
        for path in accepted_suffixes:
            with self.subTest(suffixed_path=path):
                self.assertEqual(sizing.qualify(make_context(paths=[path]))["status"], "qualified")

        refused = (
            "templates/local-automation-runtime/Atlas-agent-orchestrator",
            orchestrator + "-extra",
            "atlas-agent-orchestrator",
            "other/atlas-agent-orchestrator",
            "templates/local-automation-runtime/atlas-agent-orchestrator-sibling",
            "/" + orchestrator,
            "~/" + orchestrator,
            "templates/local-automation-runtime/../atlas-agent-orchestrator",
            "templates/local-automation-runtime/./atlas-agent-orchestrator",
            "templates//local-automation-runtime/atlas-agent-orchestrator",
            "templates/local-automation-runtime/atlas-agent-orchestrator/",
            "templates/local-automation-runtime/atlas-agent-orchestrator*",
            "templates/local-automation-runtime/atlas-agent-orchestrator:stream",
            "templates\\local-automation-runtime\\atlas-agent-orchestrator",
        )
        for path in refused:
            with self.subTest(refused_path=path):
                self.assertEqual(sizing.qualify(make_context(paths=[path]))["status"], "blocked")

    def test_extensionless_orchestrator_retains_normal_sizing_and_contract_guards(self) -> None:
        path = "templates/local-automation-runtime/atlas-agent-orchestrator"
        four = [path, "src/a.py", "src/b.py", "docs/decision.md"]
        criteria = ["First behavior is observable.", "Second behavior is observable.", "Third behavior is observable."]
        exact = sizing.qualify(make_context(paths=four, criteria=criteria, interfaces=["local routing API"]))
        self.assertEqual(exact["status"], "qualified")
        self.assertEqual(exact["observed_counts"]["write_scope_files"], 4)
        self.assertEqual(exact["observed_counts"]["acceptance_criteria"], 3)
        self.assertEqual(exact["observed_counts"]["changed_interfaces"], 1)

        for context in (
            make_context(paths=[path, "src/a.py", "src/b.py", "docs/decision.md", "src/c.py"]),
            make_context(
                paths=[path],
                criteria=[
                    "First observable behavior is preserved.",
                    "Second observable behavior is preserved.",
                    "Third observable behavior is preserved.",
                    "Fourth observable behavior is preserved.",
                ],
            ),
            make_context(paths=[path], interfaces=["one", "two"]),
            make_context(paths=[path], questions=["Which route is authoritative?"]),
            make_context(paths=[path], flags=["security_or_authority"]),
        ):
            with self.subTest(context=context):
                self.assertNotEqual(sizing.qualify(context)["status"], "qualified")

        malformed = make_context(paths=[path])
        malformed["local_execution_v1"]["model"] = "gpt-6.1-sol"
        self.assertEqual(sizing.qualify(malformed)["status"], "blocked")
        route = sizing.qualify(
            make_context(paths=[path], purposes={"implementation": "implementation"}),
            roles=[{"role_id": "implementation"}],
        )
        self.assertEqual(route["assignments"]["implementation"]["model"], "gpt-6-luna")
        self.assertEqual(route["assignments"]["implementation"]["reasoning"], "medium")
        with self.assertRaisesRegex(ValueError, "no qualified local assignment"):
            sizing.assignment_for_task(
                {"role_id": "implementation", "work_item_context": make_context(paths=[path] * 5)}
            )

    def test_actual_du_01_02_three_path_packet_is_classified_after_path_correction(self) -> None:
        context = make_context(
            paths=[
                "templates/local-automation-runtime/atlas-agent-orchestrator",
                "templates/local-automation-runtime/tests/test_atlas_local_supervisor.py",
                "docs/local-supervisor.md",
            ],
            purposes={
                "implementation": "implementation",
                "code-review": "review",
                "goal-review": "goal-review",
            },
            interfaces=["Existing local orchestrator finite-cycle contract"],
        )
        roles = [
            {"role_id": "implementation"},
            {"role_id": "code-review"},
            {"role_id": "goal-review"},
        ]
        result = sizing.qualify(context, roles=roles)
        self.assertEqual(result["status"], "qualified", result["reasons"])
        self.assertEqual(result["observed_counts"]["write_scope_files"], 3)
        self.assertEqual(result["assignments"]["implementation"]["model"], "gpt-6-luna")
        self.assertEqual(result["assignments"]["implementation"]["reasoning"], "medium")
        self.assertEqual(result["assignments"]["code-review"]["model"], "gpt-6.1-sol")
        self.assertEqual(result["assignments"]["goal-review"]["reasoning"], "high")

    def test_questions_and_complexity_flags_require_decomposition_before_coding(self) -> None:
        purposes = {"implementation": "implementation", "scope-decomposer": "decomposition"}
        roles = [{"role_id": "implementation"}, {"role_id": "scope-decomposer"}]
        question = sizing.qualify(
            make_context(purposes=purposes, questions=["Which local state format is authoritative?"]),
            roles=roles,
        )
        self.assertEqual(question["status"], "decomposition_required")
        self.assertEqual(list(question["assignments"]), ["scope-decomposer"])
        self.assertNotIn("implementation", question["assignments"])
        security = sizing.qualify(
            make_context(purposes=purposes, flags=["security_or_authority"]), roles=roles
        )
        self.assertEqual(security["status"], "decomposition_required")
        self.assertIn("security_or_authority", sizing.COMPLEXITY_FLAGS)
        unknown_flag = sizing.qualify(make_context(flags=["large" ]))
        self.assertEqual(unknown_flag["status"], "blocked")

    def test_decomposition_only_can_route_open_complexity_without_promoting_coding(self) -> None:
        context = make_context(
            purposes={"scope-decomposer": "decomposition"},
            questions=["Which local state format is authoritative?"],
            flags=["migration"],
        )
        result = sizing.qualify(context, roles=[{"role_id": "scope-decomposer"}])
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(result["assignments"]["scope-decomposer"]["model"], "gpt-6.1-sol")
        self.assertEqual(result["assignments"]["scope-decomposer"]["reasoning"], "high")
        self.assertTrue(any("decomposition-only" in reason for reason in result["reasons"]))

    def test_decomposition_only_can_inspect_oversized_scope_without_coding_route(self) -> None:
        context = make_context(
            paths=["src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py"],
            criteria=[
                "The first acceptance behavior is observable.",
                "The second acceptance behavior is observable.",
                "The third acceptance behavior is observable.",
                "The fourth acceptance behavior is observable.",
            ],
            purposes={"scope-decomposer": "decomposition"},
            interfaces=["interface one", "interface two"],
        )
        result = sizing.qualify(context)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(result["assignments"]["scope-decomposer"]["purpose"], "decomposition")

    def test_roles_must_have_explicit_fixed_purposes_and_gates_route_independently(self) -> None:
        purposes = {
            "implementation": "implementation",
            "test-runner": "validation",
            "code-review": "review",
            "semantic-alignment": "goal-review",
        }
        roles = [
            {"role_id": "implementation"},
            {"role_id": "test-runner"},
            {"role_id": "code-review"},
            {"role_id": "semantic-alignment", "goal_gate": True},
        ]
        result = sizing.qualify(make_context(purposes=purposes), roles=roles)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(result["assignments"]["implementation"]["model"], "gpt-6-luna")
        self.assertEqual(result["assignments"]["test-runner"]["reasoning"], "medium")
        self.assertEqual(result["assignments"]["code-review"]["model"], "gpt-6.1-sol")
        self.assertEqual(result["assignments"]["semantic-alignment"]["purpose"], "goal-review")
        self.assertEqual(result["assignments"]["semantic-alignment"]["reasoning"], "high")

        relabeled = make_context(purposes={"implementation": "review"})
        self.assertEqual(sizing.qualify(relabeled)["status"], "blocked")
        missing = sizing.qualify(make_context(), roles=[{"role_id": "test-runner"}])
        self.assertEqual(missing["status"], "blocked")
        malformed_gate = sizing.qualify(
            make_context(purposes={"custom-review": "review"}),
            roles=[{"role_id": "custom-review", "goal_gate": "true"}],
        )
        self.assertEqual(malformed_gate["status"], "blocked")

    def test_canonical_roles_in_all_default_templates_keep_fixed_purposes(self) -> None:
        templates = (
            "planning-design-doc.json",
            "review-evidence-gate.json",
            "validation-evidence-gate.json",
            "work-item-change-lifecycle.json",
        )
        for filename in templates:
            with self.subTest(template=filename):
                roles = self.default_template_roles(filename)
                purposes = {
                    role["role_id"]: self.CANONICAL_PURPOSES[role["role_id"]]
                    for role in roles
                }
                contract_context = make_context(purposes=purposes)
                result = sizing.qualify(contract_context, roles=roles)
                self.assertEqual(result["status"], "qualified", result["reasons"])
                for role in roles:
                    self.assertEqual(
                        result["assignments"][role["role_id"]]["purpose"],
                        purposes[role["role_id"]],
                    )

    def test_actual_default_review_template_cannot_downgrade_security_review(self) -> None:
        roles = self.default_template_roles("review-evidence-gate.json")
        purposes = {
            role["role_id"]: self.CANONICAL_PURPOSES[role["role_id"]]
            for role in roles
        }
        purposes["security-review"] = "implementation"
        blocked = sizing.qualify(make_context(purposes=purposes), roles=roles)
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue(any("security-review purpose must be review" in reason for reason in blocked["reasons"]))

        purposes["security-review"] = "review"
        accepted = sizing.qualify(make_context(purposes=purposes), roles=roles)
        self.assertEqual(accepted["status"], "qualified")
        self.assertEqual(accepted["assignments"]["security-review"]["model"], "gpt-6.1-sol")

    def test_assignments_are_stable_and_assignment_for_task_fails_closed(self) -> None:
        context = make_context(
            purposes={"implementation": "implementation", "semantic-alignment": "goal-review"}
        )
        roles = [{"role_id": "implementation"}, {"role_id": "semantic-alignment", "goal_gate": True}]
        first = sizing.qualify(context, roles=roles)
        second = sizing.qualify(context, roles=roles)
        self.assertEqual(first, second)
        route = sizing.assignment_for_task(
            {"role_id": "implementation", "work_item_context": context}
        )
        self.assertEqual(route, first["assignments"]["implementation"])
        with self.assertRaisesRegex(ValueError, "no qualified local assignment"):
            sizing.assignment_for_task(
                {"role_id": "implementation", "work_item_context": make_context(flags=["migration"])}
            )

    def test_assignment_for_task_checks_entire_declared_packet_before_role_route(self) -> None:
        context = make_context(
            paths=["src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py"],
            purposes={"implementation": "implementation", "code-review": "review"},
        )
        with self.assertRaisesRegex(ValueError, "no qualified local assignment"):
            sizing.assignment_for_task({"role_id": "code-review", "work_item_context": context})


if __name__ == "__main__":
    unittest.main()
