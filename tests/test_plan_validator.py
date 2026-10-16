from __future__ import annotations

import importlib.util
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "plan" / "scripts" / "validate_plan.py"


def load_validator_module():
    spec = importlib.util.spec_from_file_location("plan_validate_plan", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def base_plan(review_hash: str = "0" * 64) -> str:
    return textwrap.dedent(
        f"""\
        # Feature: Safe automation lane

        ## Plan State
        PlanFormatVersion: 2
        PlanId: safe-automation-lane
        Status: Draft
        StructuralStatus: Draft
        SubstanceStatus: NotReviewed
        ProjectionApproval: NotRequested
        DispatchApproval: NotRequested
        CurrentStage: Reviews
        PlanTier: Full
        AutomationTarget: unattended-prs
        LastUpdated: 2026-05-29T08:00:00

        ## Gate Results
        IntentModelComplete: Pass
        ProblemDefinitionComplete: Pass
        TechnicalClarity: Pass
        HumanReadabilityReview: Pass
        PlanReadiness: Pass
        AutomationReadiness: Pass
        PlanningReviewsComplete: Pass

        ## Decision Log
        ### DR-001: Keep dispatch bounded
        - Stage: Implementation
        - Date: 2026-05-29
        - Decision: Keep unattended work to one-point leaf issues.
        - Options considered:
          - A) One-point leaves
          - B) Broad workstream dispatch
          - C) Manual-only execution
        - Why chosen: It reduces review and merge risk.
        - Status: Accepted

        ## Intent Model
        Latent target:
        - What the user appears to be trying to achieve: a bounded local automation lane that exposes enough evidence for safe unattended execution.
        - What the user is reacting against: broad automation that depends on unstated human judgement.
        - Non-verbal / experiential target: operator confidence that a ready issue will not surprise them.
        - Confidence: High

        Anti-targets:
        - Do not let broad workstream dispatch masquerade as ready leaf work.
        - Do not remove manual approval for risky work.

        Expression-state notes:
        - User phrase: "safe automation lane"
          - Interpreted meaning: issue metadata and validation evidence are strong enough for bounded unattended execution.
          - Alternate plausible interpretations: a GitHub Project view only; a fully autonomous merge lane.
          - Confidence: High
          - Risk if wrong: automation may run work that still requires human judgement.

        Open Loop Ledger:
        - OL-001:
          - Type: scope-gap
          - Source: user
          - Latent object: project sync requirement for dispatch.
          - Why it matters: dispatch could depend on a signal that is not available in the hot path.
          - Candidate interpretations:
            - A) Require project sync
            - B) Use issue labels only
            - C) Block automation
          - Status: Resolved
          - Resolution evidence: DR-001 keeps dispatch bounded and manually approved.
          - Blocks: none

        Intent checksum:
        - Success means:
          - A ready leaf issue can be dispatched without extra clarification and without broadening scope.
        - Failure would look like:
          - A broad workstream is dispatched because it has a ready-looking label but lacks leaf-level evidence.
        - User confirmation needed:
          - none

        ## Problem Definition
        Problem narrative:
        Automation currently depends on a human operator noticing which work is safe. The desired workflow is a bounded local lane that exposes enough evidence for safe unattended execution.

        Current broken workflow:
        - Operator manually checks issue scope before every run.

        Desired workflow:
        - Ready issues carry scope, validation, and dependency evidence.

        Why this matters / why now:
        - Runtime dispatch is moving from manual supervision to bounded shifts.

        Current-state facts:
        - Fact 1: Runtime scripts read issue labels before dispatch. (source: file)
        - Fact 2: Project fields show dependency status. (source: command)
        - Fact 3: Operators approve dispatch manually today. (source: user)

        Success criteria (measurable):
        - SC1: A ready leaf issue can be dispatched without extra clarification.

        Constraints:
        - Preserve manual approval for risky work.

        Scope:
        - In scope:
          - Plan validation and review freshness.
        - Out of scope:
          - Product architecture changes.

        Open questions:
        - Q1: Should dispatch require project sync?
          - Status: Deferred (DR-001)
          - Trigger: Before project sync enters the hot path.

        Decision boundaries (if any):
        - Decision needed:
          - A) Keep manual approval
          - B) Auto approve all work
          - C) Disable automation
        Recommended default: A (safest)

        ## Technical Plan
        ### Technical Plan Intro
        The validator checks the authoring document for concrete readiness evidence before downstream automation consumes it. It uses local markdown structure and fails closed on stale reviews.

        ### Integration Points
        - Plan markdown files.

        ### Proposed Architecture Changes
        - Add a local validation script.

        ### Failure Modes (per integration point)
        - Missing gates - detected by validation - fixed before projection.

        ### Invariants / Non-Changes
        - GitHub issues remain execution truth.

        ## Implementation Plan
        ### Agent roster (required for PlanTier: Full)
        - implementation: validates plan structure.

        ### File Deltas (exhaustive) + rationale
        - skills/plan/scripts/validate_plan.py - create - implementation - deterministic validator

        ### Workstreams + merge points
        - WS1: Validator
          - Owner: implementation
          - Agent type: generalPurpose
          - Delegate: required
          - Intended behavior change: reject stale plans
          - Depends on: none
          - Review gates (named):
            - G-CI-Unit
          - Owns files:
            - skills/plan/scripts/validate_plan.py
          - Merge point / integration step: MP1

        ### Delegation Quality Gate (required for PlanTier: Full)
        - DQ-1 Workstream delegation metadata complete: Pass
        - DQ-2 File ownership conflict-free before merge points: Pass
        - DQ-3 Delegation coverage: Pass
        - DQ-4 Validation delegation path present: Pass

        ### Phases + tasks + exit criteria
        #### Phase 1: Validator
        - Owner(s): implementation
        - Depends on: none
        - Tasks (by owner):
          - Owner: implementation
            - [ ] Add validator
        - Exit criteria (evidence): unit tests pass
        - Gates (named):
          - G-CI-Unit

        ### Review gates (named + definitions)
        - G-CI-Unit:
          - Where it runs: Local
          - Entry point / command: python3 -m unittest tests.test_plan_validator
          - Green means: all validator tests pass

        ### Merge points -> required gates
        - MP1: validator merge
          - Blocks on:
            - G-CI-Unit

        ### Test Matrix
        - validator - stale review risk - unit - where it runs: Local

        ### Test plan (CI vs deployed)
        - CI:
          - unit tests
        - Deployed environment:
          - not applicable

        ### Rollout / Rollback
        - Rollout: run validator in planning workflow
        - Rollback trigger: false positive blocks valid plan
        - Rollback steps: disable validator gate temporarily by DR

        ## Automation Issue Manifest
        ### Dispatch policy
        - Automation target: unattended-prs
        - Dispatch strategy: sequential
        - Max concurrent work items: 1
        - Required labels: agent:ready
        - Default reviewer / reviewer pool: maintainer
        - Branch policy: feature branch per issue
        - PR policy: draft
        - Merge policy: manual
        - Rebase/update policy: update before merge
        - Failure policy: stop and report
        - Human approval required before dispatch: yes

        ### Containers
        - WS1:
          - Type: workstream
          - Parent: none
          - Dispatch: tracking-only
          - Source plan sections:
            - Implementation Plan / WS1

        ### Leaf issues
        - WS1-LEAF-001: Add validator
          - Type: story
          - Parent: WS1
          - Owner: implementation
          - Agent type: generalPurpose
          - Dispatch: agent-ready
          - Depends on:
            - none
          - Parallel group: validators
          - Blocks:
            - none
          - Critical path rank: 1
          - Merge group: validators
          - Combine policy: solo
          - Conflict class: plan-validator
          - Validation tier: T1
          - External blockers:
            - none
          - Manual blockers:
            - none
          - Files in scope:
            - skills/plan/scripts/validate_plan.py
          - Files out of scope:
            - product/runtime files
          - Required gates:
            - G-CI-Unit
          - Validation:
            - python3 -m unittest tests.test_plan_validator
          - Acceptance criteria:
            - stale reviews fail
          - One PR contract: yes
          - Risk / dispatch notes: low risk
          - Source plan sections:
            - Implementation Plan / WS1

        ### Manifest validation summary
        - Dependency graph acyclic: Pass
        - Dependencies resolvable: Pass
        - Gate coverage complete: Pass
        - File-scope conflicts resolved: Pass
        - Acceptance criteria executable: Pass
        - Required metadata complete: Pass
        - Notes / waivers (must cite DR-xxx):
          - none

        ## Planning Reviews
        ### Zero-Context Review
        - Reviewer: doc-reviewer-zero-context
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings (schema):
          - Missing context:
            - F-001: none
        - Disposition:
          - Reject: F-001 -> no issue

        ### Expert Technical Review
        - Trigger: N/A
        - Rationale: not triggered; local validator only.

        ### Security/Privacy Review
        - Reviewer: security
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings (schema):
          - Security/privacy risks:
            - F-001: none
        - Disposition:
          - Reject: F-001 -> no issue

        ### Dynamic Specialist Review Roster
        - Reviewer: planning-reviews-orchestrator
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings (schema):
          - Triggered specialist review rationale:
            - F-001: security/privacy is required for every plan
          - Skipped specialist review rationale:
            - F-002: no additional specialist reviews triggered
          - Missing or deferred specialist coverage:
            - F-003: none
        - Triggered specialist reviews:
          - Review: security/privacy
            - Why triggered: required baseline review
            - Persona/sub-agent: security-privacy-reviewer
            - Required evidence hooks: none for local validator fixture
            - Status: Complete
        - Reviews considered but not triggered:
          - Review: cloud/provider-infra
            - Why not triggered: no provider infrastructure in scope
        - Disposition:
          - Accept: F-001 -> DR-001
          - Reject: F-002 -> no issue
          - Reject: F-003 -> no issue

        ### Human Readability Review
        - Reviewer: doc-reviewer-human
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings:
          - Product/system clarity:
            - F-001: clear
        - Pass/fail readability statement: Pass
        - Disposition:
          - Accept: F-001 -> DR-001

        ### Implementer Readiness Review
        - Reviewer: doc-reviewer-implementer
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings:
          - Top 5 gotchas:
            - F-001: none
        - Disposition:
          - Reject: F-001 -> no issue

        ### Automation Readiness Review
        - Reviewer: automation-readiness
        - RefreshedAt: 2026-05-29T08:30:00
        - ReviewedPlanHash: sha256:{review_hash}
        - Findings:
          - Manifest gaps:
            - F-001: none
        - Disposition:
          - Reject: F-001 -> no issue
        """
    )


def add_leaf_issues(plan: str, dispatch_modes: list[str]) -> str:
    leaf_blocks = []
    for index, dispatch in enumerate(dispatch_modes, start=2):
        leaf_blocks.append(
            textwrap.dedent(
                f"""\
                - WS1-LEAF-{index:03d}: Extra validator work {index}
                  - Type: story
                  - Parent: WS1
                  - Owner: implementation
                  - Agent type: generalPurpose
                  - Dispatch: {dispatch}
                  - Depends on:
                    - none
                  - Parallel group: validators
                  - Blocks:
                    - none
                  - Critical path rank: {index}
                  - Merge group: validators
                  - Combine policy: solo
                  - Conflict class: plan-validator
                  - Validation tier: T1
                  - External blockers:
                    - none
                  - Manual blockers:
                    - none
                  - Files in scope:
                    - skills/plan/scripts/validate_plan.py
                  - Files out of scope:
                    - product/runtime files
                  - Required gates:
                    - G-CI-Unit
                  - Validation:
                    - python3 -m unittest tests.test_plan_validator
                  - Acceptance criteria:
                    - validator behavior is covered
                  - One PR contract: yes
                  - Risk / dispatch notes: low risk
                  - Source plan sections:
                    - Implementation Plan / WS1
                """
            )
        )
    return plan.replace(
        "\n### Manifest validation summary",
        "\n" + "\n".join(leaf_blocks) + "\n### Manifest validation summary",
    )


def add_scope_waiver(plan: str, executable_count: int) -> str:
    waiver = textwrap.dedent(
        f"""\

        ### DR-099: Scope waiver for bounded fixture
        - Stage: Automation
        - Date: 2026-05-29
        - Decision: Keep this validator fixture in one plan despite the leaf count.
        - Executable leaf count: {executable_count}
        - Rationale for not splitting: The fixture exercises validator aggregation in one local test document.
        - Validation risk: Larger manifests are harder to review, so the test keeps identical low-risk leaves.
        - Revisit trigger: Split before using this shape for real implementation work.
        - Status: Accepted
        """
    )
    return plan.replace("\n## Intent Model", waiver + "\n## Intent Model")


class PlanValidatorTests(unittest.TestCase):
    def test_explicit_no_findings_disposition_passes(self) -> None:
        module = load_validator_module()
        plan = base_plan()
        start = plan.index("### Zero-Context Review")
        end = plan.index("### Expert Technical Review")
        block = plan[start:end]
        old = """- Findings (schema):
  - Missing context:
    - F-001: none
- Disposition:
  - Reject: F-001 -> no issue
"""
        self.assertIn(old, block)
        block = block.replace(old, "- Findings: none\n- Disposition: No actionable findings.\n")
        plan = plan[:start] + block + plan[end:]
        digest = module.reviewed_plan_hash(plan)
        plan = plan.replace("sha256:" + "0" * 64, "sha256:" + digest)

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Pass", result.messages)

    def test_review_requires_disposition_for_every_finding(self) -> None:
        module = load_validator_module()
        plan = base_plan()
        start = plan.index("### Zero-Context Review")
        end = plan.index("### Expert Technical Review")
        block = plan[start:end].replace(
            "- Missing context:\n    - F-001: none",
            "- Missing context:\n    - F-001: none\n    - F-002: another observation",
        )
        plan = plan[:start] + block + plan[end:]
        digest = module.reviewed_plan_hash(plan)
        plan = plan.replace("sha256:" + "0" * 64, "sha256:" + digest)

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("missing exhaustive disposition entries" in message for message in result.messages))

    def test_no_findings_text_does_not_hide_undispositioned_finding(self) -> None:
        module = load_validator_module()
        plan = base_plan()
        start = plan.index("### Zero-Context Review")
        end = plan.index("### Expert Technical Review")
        block = plan[start:end].replace(
            "- Findings (schema):\n  - Missing context:\n    - F-001: none\n- Disposition:\n  - Reject: F-001 -> no issue",
            "- Findings: none\n  - Unresolved issue: F-001 still present\n- Disposition: No actionable findings.",
        )
        plan = plan[:start] + block + plan[end:]
        digest = module.reviewed_plan_hash(plan)
        plan = plan.replace("sha256:" + "0" * 64, "sha256:" + digest)

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("missing exhaustive disposition entries" in message for message in result.messages))

    def test_empty_disposition_requires_affirmative_declaration_inside_section(self) -> None:
        module = load_validator_module()
        invalid_blocks = (
            "Findings: none",
            "Findings: no findings\nDisposition:\n",
            "Notes: no actionable findings\nDisposition:\n",
            "Disposition: Cannot confirm no findings.",
        )
        for block in invalid_blocks:
            with self.subTest(block=block):
                self.assertFalse(module.block_has_disposition(block))

    def test_empty_disposition_accepts_canonical_inline_or_nested_statement(self) -> None:
        module = load_validator_module()
        self.assertTrue(module.block_has_disposition("Findings: none\nDisposition: No actionable findings."))
        self.assertTrue(module.block_has_disposition("Findings: none\nDisposition:\n  - No actionable findings; review complete."))

    def test_quoted_disposition_example_in_finding_prose_does_not_count(self) -> None:
        module = load_validator_module()
        block = "Findings: The example 'Reject: F-001' is not our disposition.\nDisposition:"
        self.assertFalse(module.block_has_disposition(block))

    def test_disposition_section_stops_at_peer_or_heading(self) -> None:
        module = load_validator_module()
        invalid_blocks = (
            "Findings: none\nDisposition:\n- Notes:\n  - No actionable findings.",
            "Findings: none\nDisposition:\n#### Historical review\nNo findings.",
            "Findings:\n  - F-001: issue\nDisposition:\n- History:\n  - Reject: F-001 -> example",
        )
        for block in invalid_blocks:
            with self.subTest(block=block):
                self.assertFalse(module.block_has_disposition(block))

    def test_disposition_accepts_only_complete_affirmative_empty_state(self) -> None:
        module = load_validator_module()
        accepted = (
            "Disposition: No findings",
            "Disposition: No actionable findings.",
            "Disposition:\n  - No findings to disposition; no amendment needed.",
        )
        rejected = (
            "Disposition: No findings yet",
            "Disposition: No findings have been reviewed",
            "Disposition: pending",
        )
        for block in accepted:
            with self.subTest(block=block):
                self.assertTrue(module.block_has_disposition(block))
        for block in rejected:
            with self.subTest(block=block):
                self.assertFalse(module.block_has_disposition(block))

    def test_indented_disposition_entries_stop_before_sibling_notes(self) -> None:
        module = load_validator_module()
        block = "Findings:\n  - F-001: issue\n- Disposition:\n  - Accept: F-001 -> fixed\n- Notes:\n  - Reject: F-002 -> example"
        self.assertFalse(module.block_has_disposition(block))
        self.assertFalse(module.block_has_disposition("Findings:\n  - F-001: issue\n- Disposition:\n- Notes:\n  - Accept: F-001 -> example"))

    def test_findings_after_disposition_still_require_real_dispositions(self) -> None:
        module = load_validator_module()
        self.assertFalse(module.block_has_disposition(
            "- Disposition: No findings.\n- Findings:\n  - F-001: unresolved issue"
        ))
        self.assertFalse(module.block_has_disposition(
            "- Findings:\n  - F-001: issue one\n- Disposition:\n  - Accept: F-001 -> fixed\n"
            "- Additional findings:\n  - F-002: issue two"
        ))

    def test_nested_or_fenced_disposition_examples_do_not_count(self) -> None:
        module = load_validator_module()
        invalid_blocks = (
            "- Findings: none\n- Disposition:\n  - Examples:\n    - No findings.",
            "- Findings: F-001 issue\n- Disposition:\n  - Examples:\n    - Reject: F-001 -> example only",
            "- Findings: none\n- Disposition:\n  ```text\n  No findings.\n  ```",
            "- Findings: F-001 issue\n- Disposition:\n  ```text\n  Reject: F-001 -> example only\n  ```",
        )
        for block in invalid_blocks:
            with self.subTest(block=block):
                self.assertFalse(module.block_has_disposition(block))

    def test_fenced_or_nested_fake_disposition_headers_do_not_count(self) -> None:
        module = load_validator_module()
        invalid_blocks = (
            "- Findings: none\n- Example:\n  ```text\n  Disposition: No findings.\n  ```\n- Disposition:",
            "- Findings: F-001 issue\n- Example:\n  ```text\n  Disposition: Accept: F-001 -> example only\n  ```\n- Disposition:",
            "- Findings: none\n- Examples:\n  - Disposition: No findings.\n- Disposition:",
        )
        for block in invalid_blocks:
            with self.subTest(block=block):
                self.assertFalse(module.block_has_disposition(block))

    def test_fenced_content_cannot_reduce_direct_child_indent(self) -> None:
        module = load_validator_module()
        block = "- Findings: F-001 issue\n- Disposition:\n  ```text\n example text\n  ```\n  - Accept: F-001 -> fixed"
        self.assertTrue(module.block_has_disposition(block))

    def test_nested_fake_findings_field_cannot_set_disposition_peer_depth(self) -> None:
        module = load_validator_module()
        block = (
            "- Missing context:\n  - F-001: unresolved issue\n"
            "- Examples:\n  - Findings: none\n"
            "  - Disposition: Reject: F-001 -> example only\n"
            "- Disposition:\n"
        )
        self.assertFalse(module.block_has_disposition(block))

    def test_plain_peer_list_item_sets_disposition_depth(self) -> None:
        module = load_validator_module()
        block = "- Reviewer: reviewer\n- Example\n  - Disposition: No findings.\n"
        self.assertFalse(module.block_has_disposition(block))

    def test_fenced_heading_does_not_end_disposition_section(self) -> None:
        module = load_validator_module()
        block = (
            "- Findings: F-001 issue\n- Disposition:\n  ```text\n"
            "  # Example heading\n  ```\n  - Accept: F-001 -> fixed"
        )
        self.assertTrue(module.block_has_disposition(block))

    def test_passing_plan_accepts_matching_review_hashes(self) -> None:
        module = load_validator_module()
        plan = base_plan()
        digest = module.reviewed_plan_hash(plan)
        results = module.validate(base_plan(digest))

        self.assertEqual({result.gate: result.status for result in results}, {
            "IntentModelComplete": "Pass",
            "ProblemDefinitionComplete": "Pass",
            "PlanReadiness": "Pass",
            "AutomationReadiness": "Pass",
            "PlanningReviewsComplete": "Pass",
            "PlanStateSanity": "Pass",
        })

    def test_high_risk_plan_requires_intent_model(self) -> None:
        module = load_validator_module()
        plan = module.remove_section(base_plan(), "Intent Model")

        result = next(result for result in module.validate(plan) if result.gate == "IntentModelComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("Missing ## Intent Model" in message for message in result.messages))

    def test_lite_plan_missing_intent_model_is_non_blocking(self) -> None:
        module = load_validator_module()
        plan = module.remove_section(base_plan(), "Intent Model")
        plan = plan.replace("PlanTier: Full", "PlanTier: Lite")
        plan = plan.replace("AutomationTarget: unattended-prs", "AutomationTarget: none")

        result = next(result for result in module.validate(plan) if result.gate == "IntentModelComplete")

        self.assertEqual(result.status, "N/A")
        self.assertTrue(any("Missing ## Intent Model" in message for message in result.messages))

    def test_blocking_open_intent_loops_fail_high_risk_plan(self) -> None:
        module = load_validator_module()
        plan = base_plan().replace("Status: Resolved", "Status: Open", 1)
        plan = plan.replace("Blocks: none", "Blocks: Implementation", 1)

        result = next(result for result in module.validate(plan) if result.gate == "IntentModelComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("Blocking open loops" in message for message in result.messages))

    def test_problem_definition_requires_three_sourced_facts(self) -> None:
        module = load_validator_module()
        plan = base_plan(module.reviewed_plan_hash(base_plan())).replace(
            "- Fact 3: Operators approve dispatch manually today. (source: user)\n",
            "",
        )
        result = next(result for result in module.validate(plan) if result.gate == "ProblemDefinitionComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("at least 3 sourced facts" in message for message in result.messages))

    def test_planning_reviews_require_hash_or_refreshed_at(self) -> None:
        module = load_validator_module()
        digest = module.reviewed_plan_hash(base_plan())
        plan = base_plan(digest)
        plan = plan.replace("- RefreshedAt: 2026-05-29T08:30:00\n", "- Refreshed: 2026-05-29\n")
        plan = plan.replace(f"- ReviewedPlanHash: sha256:{digest}\n", "")

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("Legacy Refreshed date is not enough" in message for message in result.messages))

    def test_planning_reviews_require_dynamic_specialist_roster(self) -> None:
        module = load_validator_module()
        digest = module.reviewed_plan_hash(base_plan())
        plan = base_plan(digest)
        start = plan.index("### Dynamic Specialist Review Roster")
        end = plan.index("### Human Readability Review")
        plan = plan[:start] + plan[end:]

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("Dynamic Specialist Review Roster" in message for message in result.messages))

    def test_planning_review_titles_allow_parenthetical_annotations(self) -> None:
        module = load_validator_module()
        digest = module.reviewed_plan_hash(base_plan())
        plan = base_plan(digest).replace("### Zero-Context Review", "### Zero-Context Review (required)")

        result = next(result for result in module.validate(plan) if result.gate == "PlanningReviewsComplete")

        self.assertEqual(result.status, "Pass")

    def test_plan_state_sanity_blocks_open_questions(self) -> None:
        module = load_validator_module()
        digest = module.reviewed_plan_hash(base_plan())
        plan = base_plan(digest).replace("Status: Deferred (DR-001)", "Status: Open")

        result = next(result for result in module.validate(plan) if result.gate == "PlanStateSanity")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("Open questions remain" in message for message in result.messages))

    def test_automation_readiness_warns_above_eight_executable_leaves(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["agent-ready"] * 8)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Pass")
        self.assertTrue(any("above the recommended budget of 8" in message for message in result.messages))

    def test_automation_readiness_fails_above_twelve_executable_leaves_without_waiver(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["agent-ready"] * 12)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("exceeds 12" in message for message in result.messages))

    def test_automation_readiness_counts_manual_review_and_blocked_leaves(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["manual-review"] * 6 + ["blocked"] * 6)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("exceeds 12" in message for message in result.messages))

    def test_automation_readiness_does_not_count_tracking_only_leaves(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["agent-ready"] * 7 + ["tracking-only"] * 20)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Pass")
        self.assertFalse(any("executable leaf count" in message for message in result.messages))

    def test_automation_readiness_accepts_complete_dr_backed_scope_waiver(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["agent-ready"] * 12)
        plan = add_scope_waiver(plan, executable_count=13)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Pass")
        self.assertTrue(any("above the recommended budget of 8" in message for message in result.messages))

    def test_automation_readiness_rejects_incomplete_scope_waiver(self) -> None:
        module = load_validator_module()
        plan = add_leaf_issues(base_plan(), ["agent-ready"] * 12)
        plan = add_scope_waiver(plan, executable_count=12)

        result = next(result for result in module.validate(plan) if result.gate == "AutomationReadiness")

        self.assertEqual(result.status, "Fail")
        self.assertTrue(any("must exactly match 13" in message for message in result.messages))


if __name__ == "__main__":
    unittest.main()
