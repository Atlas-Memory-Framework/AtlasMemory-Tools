# DU-01-01-R2: immediate post-launch cleanup repair

The repaired worker source is ready for local parent integration. Independent code and goal reviews both pass on the exact source and test hashes below. The earlier candidate `500cddff55910a6c64981468a8f3310713d584ed` remains a blocked historical candidate; its failed-review report is unchanged. This new repair unit resolves its immediate post-launch interruption defect. No live dispatch qualification is claimed.

## Separate unit and source

- Unit: `DU-01-01-R2`, explicitly authorized by the parent after the previous unit exhausted its single repair budget.
- Existing plan: `/home/atlas/Documents/Codex/2026-10-16/task/atlas-daily-backlog/docs/plans/daily-use-20261016/01-local-supervisor.md`, reviewed checkpoint `c33d3595462ab85df8d89d9d918288002d0a2ffd`, first worker source leaf only.
- Repair base: `500cddff55910a6c64981468a8f3310713d584ed`; its ancestry preserves accepted Tools `290f6b26268d6a202c4525661225dd45e58adb85`, including correlation base `b3bba9aa1e679e93b6d730349e8da19e4ac2eb83`.
- Branch: `codex/bounded-worker-launch-repair-20261016`.
- Scope: `templates/local-automation-runtime/atlas_work_items.py`, `templates/local-automation-runtime/tests/test_atlas_work_items.py`, and this evidence report. No scheduler, canonical plan, or sibling-owner file changed.
- Task-local work-item store: `/home/atlas/Documents/Codex/2026-10-16/task-3/worker-work-items.json`, written and claimed through the existing `AtlasWorkItemStore` and operation provider. It records the previous blocked unit separately from this repair's defect, three acceptance criteria, independent regression, review results and new budget. This is external source-work tracking, not an Atlas-native record or evidence of automatic CLI dispatch.
- Exact-path leases were acquired without conflict. The original blocked branch and report were preserved.

## Defect and correction

The old worker obtained a `Popen` handle before entering its supervision cleanup guard. An interruption during the first post-launch setup could therefore return or escape without stopping the known child. Durable uncertainty prevented replay, but did not stop that child.

The worker now enters a common guard before opening the output artifact and launching the process. That guard contains successful launch, invocation setup, the existing supervision helper and output-context exit. It initializes the process reference before launch so exceptional handling distinguishes two cases:

- No returned handle: preserve launch uncertainty and the output path, without inferring a process identity to signal.
- A held handle: attempt bounded process-group shutdown only while current child custody is established, preserve partial output and shutdown evidence, and return blocked with unresolved invocation identity.

The correction keeps the existing owned process-group architecture, timeout/cancellation controls, custody checks and replay refusals. It does not clear uncertainty merely because shutdown succeeded after interruption.

## Independent regression: red before implementation, green afterward

`/root/launch_boundary_regression` owned only the test file and froze it before the source owner edited the worker. The test `test_keyboard_interrupt_immediately_after_popen_cleans_held_child` synchronizes on actual flushed child output, then injects `KeyboardInterrupt` at the first worker line after the actual returned handle is assigned. It uses frame/code and handle identity rather than a fixed source line number. It records worker-side reaping before fixture cleanup can poll or wait.

The regression requires a bounded blocked result, matching invocation identity, unresolved uncertainty, preserved partial output, a shutdown receipt and an already reaped direct child. Its `finally` cleanup kills and reaps its owned synthetic child even when the old worker fails.

On unchanged source `500cddff`: **1 failed, 52 deselected**. The worker returned launch-error evidence without the required shutdown receipt and had not cleaned its held child; fixture cleanup did so. After source-only implementation: **1 passed, 52 deselected**. The implementation owner did not edit the frozen test.

Regression command, from this Tools checkout:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:tests:. /home/atlas/code/atlas/.venv/bin/python -B -m pytest -p no:cacheprovider -q templates/local-automation-runtime/tests/test_atlas_work_items.py -k keyboard_interrupt_immediately_after_popen_cleans_held_child
```

## Accepted source checks

| Check | Result | Scope |
| --- | --- | --- |
| G-DU-01-01, independent code reviewer | 53 passed, 58 subtests passed in 5.80s | Full worker controls, including the new boundary regression |
| G-DU-01-01, independent goal reviewer | 53 passed, 58 subtests passed in 6.90s | Independent rerun of the same frozen files |
| Affected handoff, sizing, dispatch and goal acceptance | 62 passed, 77 subtests passed in 16.07s | Existing synthetic caller/refusal/continuation behavior |
| Independent goal review's additional dispatch/goal check | 15 passed, 8 subtests passed in 13.01s | Overlaps the affected regression set; not an additional unique test total |
| `git diff --check` | Pass | Whitespace check |
| Independent code review | Pass | CR-01 resolved; no material findings |
| Independent goal review | Pass | GR-F1 resolved; no material findings |

Focused command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:tests:. /home/atlas/code/atlas/.venv/bin/python -B -m pytest -p no:cacheprovider -q templates/local-automation-runtime/tests/test_atlas_work_items.py
```

Affected regression command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:tests:. /home/atlas/code/atlas/.venv/bin/python -B -m pytest -p no:cacheprovider -q templates/local-automation-runtime/tests/test_atlas_supervised_handoff.py templates/local-automation-runtime/tests/test_local_sizing.py templates/local-automation-runtime/tests/test_local_sizing_dispatch.py templates/local-automation-runtime/tests/test_local_goal_acceptance.py
```

The code reviewer independently repeated the original first-post-`Popen` interruption: blocked result, TERM/KILL observations, leader reaped and group absent. Uncertainty remained unresolved before and after `record_result`. The goal reviewer also injected at supervision-helper entry and output-context exit: both returned blocked with output preserved and the leader reaped. After recording the result and reopening the store, readiness remained false and stale requeue found no candidates.

The existing controls also pass for nested child/grandchild shutdown, partial output, active and pre-start cancellation, custody loss, post-reap refusal, contradictory result evidence, fresh-process inspection, public stale requeue `--apply`, overlapping-scope blocking, batch stopping, canonical-runner refusal and Azure-origin refusal.

Reviewed SHA-256 values:

- Source: `04fb39748fa7c910e24ef4d1473bcf5869d2db2cbf8c75d447cf8a7aa14de46c`.
- Test: `64f58e18ae81b851b5e5f0e1d28c28d015d31b984d32dfdd7877eaa2f01dddb3`.
- Unchanged historical failed report: `bc8cd6175df4b7331f27329aa57ff421889948dab2f6239aeb06996ecec6f681`.

## Execution Status

Phase: DU-01-01-R2 source repair
Status: complete

Workstreams and delegation matrix:
- Independent regression -> `/root/launch_boundary_regression` -> test file only -> red on the old source, frozen before implementation, green on the repair.
- Source repair -> `/root/worker_implementation` -> worker source only -> one new bounded unit, complete.
- Independent code review -> `/root/worker_code_review` -> read-only -> pass.
- Independent goal review -> `/root/worker_goal_review` -> read-only -> pass.
- Integration evidence -> parent agent in this task -> this report and task-local work-item record -> preserves both failed and accepted outcomes.

The existing `local-luna-unit-v1` sizing policy qualified the exact two-file packet. Test writing and implementation used `gpt-6-luna` / `medium`; reviews used `gpt-6.1-sol` / `high`. Test writing preceded source implementation. The reviews ran independently against frozen bytes. No real role-runner inference was used. Direct orchestrator product-code edits: zero.

The previous candidate remains blocked in its branch and historical record. The new review passes apply to the repaired source tree, which includes that candidate plus this correction. They do not authorize adopting the old commit alone. Parent integration remains a separate action.

## Remaining qualification

This source unit has no remaining material review blocker. Its evidence covers controlled synthetic local processes and queue recovery. It does not establish actual CLI inference, finite queue orchestration, Atlas-native result retention, descendants escaping the owned process group, or abrupt supervisor death. A launch exception before a handle is returned remains explicitly uncertain and cannot be safely stopped by guessing an identity.

No provider keys, real inference, network calls, database access, security-setting changes, denied-operation retries, installation, push, merge or deployment occurred. Existing database denials and uncertain provider outcomes remain operative. Later work keeps its own source and effect gates.
