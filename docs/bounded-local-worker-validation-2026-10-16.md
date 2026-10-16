# DU-01-01 bounded worker candidate: integration blocked

The candidate adds finite worker execution, nested process-group shutdown and durable launch uncertainty, but it is **not accepted for integration**. Independent code and goal reviews both reproduced one remaining interruption gap after the single repair allowed by the reviewed plan. The candidate is preserved for a subsequent bounded correction; passing tests do not clear the failed reviews.

## Source and authority

- Reviewed plan: `/home/atlas/Documents/Codex/2026-10-16/task/atlas-daily-backlog/docs/plans/daily-use-20261016/01-local-supervisor.md`, checkpoint `c33d3595462ab85df8d89d9d918288002d0a2ffd`.
- Plan SHA-256: `7ad7e4a1cb9f82604918fb7f7c2cc1ecaebb20e5ec6779bb96a6122188a051b0`.
- Assignment: DU-01-01 only. The parent explicitly confirmed that this source leaf was individually reviewed; the master plan and later live qualification are not approved by this assignment.
- Tools base: `290f6b26268d6a202c4525661225dd45e58adb85`, which includes required correlation base `b3bba9aa1e679e93b6d730349e8da19e4ac2eb83` and the writing-skill commit. Existing work was preserved.
- Branch: `codex/bounded-local-worker-20261016`.
- Layers: external bootstrap tooling, agent execution/runtime, validation/evidence. This is not evidence of Atlas-native persistence or autonomous inference.
- Product changes are limited to `templates/local-automation-runtime/atlas_work_items.py` and `templates/local-automation-runtime/tests/test_atlas_work_items.py`. This report is the only additional tracked evidence file.
- Exact-path leases were acquired without conflict using the existing Atlas lease script against the Tools common repository. No canonical plan or sibling-owner file was edited.

## Candidate behavior

The worker has a finite default execution timeout of 900 seconds, with explicit configurable termination grace and cancellation polling. It starts its runner in a new process group, retains the direct child without reaping while inspecting and stopping that group, and records TERM/KILL/reap observations. Current waitable-child checks refuse further signals after custody is lost. Output goes directly to a binary file, preserving partial bytes without a pipe-buffer deadlock.

Before launch, the existing store receives a unique invocation marker. Interrupted, cancelled, timed-out, ambiguous or unproved outcomes retain unresolved uncertainty. Projection, result normalization, stale requeue, explicit rework, overlapping-scope readiness and batch continuation refuse unresolved work. Normal workflow continuation can clear the marker only with matching invocation identity, completion and termination proof recorded with the result. Canonical-runner and Azure-origin refusals remain in place. No scheduler was added or changed.

## Remaining required correction

**CR-01 / GR-F1, P1:** successful `Popen` returns before the cleanup guard begins. On the reviewed source, `invocation.update` at line 1121 and subsequent setup execute before the monitoring `try` at line 1130. An interruption in that interval escapes and leaves the known, held child running.

Both independent reviewers used bounded synthetic fixtures with a real Python sleeping child and a `sys.settrace` interruption at line 1121. They independently observed:

```json
{"interruption_escaped":true,"child_still_running":true,"stored_state":"running","uncertainty_status":"unresolved"}
```

Each fixture explicitly killed and reaped its synthetic child during cleanup. The durable marker prevents replay, but it does not satisfy finite shutdown of this known child. The existing polling-interruption test injects later, inside the guard, and therefore misses the gap.

The next bounded source correction must enclose launch and all subsequent setup in cleanup handling that tracks a held process. When launch returns no handle, preserve uncertainty without signaling a historical identity. When a handle exists, an immediate post-launch interruption must produce a bounded cleanup attempt, blocked result, original invocation identity and unresolved uncertainty. Add a regression at the first statement after successful launch, with explicit child termination/reap and bounded-return assertions. Rerun both independent reviews on the resulting bytes.

## Validation actually run

All commands ran in the isolated Tools checkout. The controls used pure data or synthetic local processes; no required case was skipped.

| Check | Observed result | Meaning |
| --- | --- | --- |
| Unchanged worker baseline | 41 passed, 58 subtests passed in 4.05s | Baseline before edits |
| Final G-DU-01-01, implementer | 52 passed, 58 subtests passed in 6.30s | Tested cases pass; independent reviews still fail |
| Final G-DU-01-01, code reviewer | 52 passed, 58 subtests passed in 6.22s | Independent rerun of frozen bytes |
| Final G-DU-01-01, goal reviewer | 52 passed, 58 subtests passed in 6.37s | Independent rerun of frozen bytes |
| Affected supervised handoff, sizing, dispatch and goal-acceptance regressions | 62 passed, 77 subtests passed in 17.19s | Existing synthetic integration behavior remains green |
| `git diff --check` | Pass | Whitespace check only |
| Independent code review | **Fail** | Residual CR-01 above |
| Independent goal review | **Fail** | Residual GR-F1 above |

Focused command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:tests:. /home/atlas/code/atlas/.venv/bin/python -B -m pytest -p no:cacheprovider -q templates/local-automation-runtime/tests/test_atlas_work_items.py
```

Affected regression command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:tests:. /home/atlas/code/atlas/.venv/bin/python -B -m pytest -p no:cacheprovider -q templates/local-automation-runtime/tests/test_atlas_supervised_handoff.py templates/local-automation-runtime/tests/test_local_sizing.py templates/local-automation-runtime/tests/test_local_sizing_dispatch.py templates/local-automation-runtime/tests/test_local_goal_acceptance.py
```

The strengthened controls establish TERM/KILL observations, direct-child reap, descendant cessation, partial output, active cancellation, large ordinary output, custody-loss refusal, post-reap fallback refusal, contradictory-result refusal, fresh-process inspection, public stale-requeue `--apply` before normalization, overlapping-scope blocking and batch stopping. They do not cover the remaining immediate post-launch interruption interval.

## Independent reviews and dispositions

The existing `atlas_local_sizing.qualify` policy `local-luna-unit-v1` qualified the exact two-file packet with three acceptance criteria and one changed interface. Implementation used its fixed `gpt-6-luna` / `medium` route. Independent code and goal reviews used `gpt-6.1-sol` / `high`. These were tool subagents; actual CLI role dispatch was not qualified.

- Implementer: `/root/worker_implementation`, sole code/test writer.
- Code reviewer: `/root/worker_code_review`, read-only.
- Goal reviewer: `/root/worker_goal_review`, read-only and independent of implementation/code-review conclusions.
- Initial CR-02 / GR-F2 accepted and repaired: optional post-launch store persistence no longer delays the child deadline. A real store-contention fixture passes.
- Initial CR-03 accepted and repaired: lost wait ownership refuses signals; post-reap fallback controls pass.
- Initial GR-F3 accepted and repaired: result normalization requires completion and termination proof for the matching invocation.
- Initial GR-F4 accepted and repaired: stronger shutdown and public recovery assertions were added.
- CR-01 / GR-F1 accepted but only partially repaired: polling interruption is covered; immediate post-launch interruption remains open.
- The plan's one consolidated repair budget is exhausted. Further implementation stopped as required by its failure policy. No source-acceptance or integration pass is recorded.

Reviewed SHA-256 values:

- `atlas_work_items.py`: `7796fcf6c53d47d4e1227aecb7a76832a4dad0c5fd8e2238908eaf3e2bf17833`.
- `test_atlas_work_items.py`: `87885f9eecde8d2cf61a51518782fc7fc2fae775d31ecdfc3a5d900b813dd71d`.

## Execution Status

Phase: DU-01-01 source candidate
Status: blocked

Workstreams:
- Worker lifetime and queue uncertainty: candidate implemented; independent reviews fail on the launch-boundary interruption.

Delegation matrix:
- Implementation -> worker_implementation -> the two assigned code/test paths -> one candidate plus one consolidated repair.
- Code review -> worker_code_review -> read-only affected source -> fail, CR-01 remains.
- Goal review -> worker_goal_review -> read-only plan/source/test controls -> fail, GR-F1 remains.
- Integration evidence -> parent agent in this task -> this report -> records the failed acceptance honestly.

Build gates:
- Focused tests: pass for the executed cases.
- Affected regressions: pass.
- Independent code and goal reviews: fail.
- Source acceptance: blocked, not ready for parent integration.

Sub-agent usage:
- Agents launched: 3.
- Parallel review batches: 2, one before and one after the consolidated repair.
- Direct orchestrator code edits: 0; this report is an integration/evidence edit.

## Live qualification and external boundaries

No real CLI inference, provider keys, network calls, database access, security-setting changes, installation, push, merge or deployment occurred. Existing database denials and uncertain provider outcomes were not retried. Later finite orchestration, admitted CLI execution and any CLI-to-Atlas storage bridge remain separate work. Escaped process groups, abrupt supervisor death and actual CLI execution are not established by this process-group fixture evidence.

The remaining source action is **pending**, not denied or executed: correct the post-launch cleanup boundary in the same two files and obtain passing independent reviews. The candidate must not be adopted as an accepted source patch until that happens.
