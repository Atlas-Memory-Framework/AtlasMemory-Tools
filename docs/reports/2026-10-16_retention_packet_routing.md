# Exact C3/P2 retention source routing

The sizing helper now assigns `gpt-6.1-sol/high` to implementation and validation for the two complete reviewed retention contexts below. This is a source model assignment. It grants no authority to launch a worker, call a provider, access credentials, or affect a database.

The change is based on accepted Tools commit `484d9c960ddb3bda84f94a572122da49052d3601`, including same-boot supervisor recovery. It changes only `atlas_local_sizing.py`, its focused test file, and this report. The existing scheduler, worker lifecycle, supervisor mappings, runtime pins, and consumer source remain unchanged.

## What qualifies

`REVIEWED_RETENTION_PACKETS_V1` is a separate immutable mapping. It binds each package to the SHA-256 of its complete canonical JSON context: package ID, all three file paths, every acceptance statement, interface, policy, both role purposes, unresolved questions, and complexity flags. Object key order is immaterial; array order and string bytes remain binding.

| Exact package | Complete context SHA-256 | Reviewed source commit |
| --- | --- | --- |
| `DU-04/C3-preparation` | `5079dd4621bbfa766dc5db0501ce602bdaa5935ebc0696ff86b74575a3e43b61` | `0f8e6b2b7202de2b8dac41aa85d82be27d39ed2a` |
| `DU-04/P2-historical-verifier` | `816801592012e154ca1f9209cf917abbfa94fb3da47f8cd7b9977cfdd4b1b301` | `539a94f9b4889d3e4820be4e10ef4fd92c7ea14a` |

Both contexts retain `cross_component_protocol`. The roles remain `implementation: implementation` and `test-runner: validation`, each with explicit `goal_gate: false` when selected by a caller. A caller may select either role or both; the helper validates the entire context first. Matching `id` aliases are supported. Conflicting aliases, absent or changed gates, unknown roles, empty selections, and duplicate selections are refused.

Successful results include `reviewed_retention_assignment`, the complete context hash, retained flags, reviewed source commit, review evidence, full packet counts, and `authority: source-model-assignment-only`. They do not use the supervisor admission identity. Policy ID `local-luna-unit-v1` and version `1` remain unchanged.

## Refusal boundaries

The helper refuses unknown `DU-04/` package IDs before legacy fallback. Known IDs with missing, extra, or changed metadata receive no coding assignment. Full packet limits still apply before role selection: at most four files, three acceptance statements, one changed interface, and no unresolved questions. Oversized packets require splitting; open questions require decomposition.

The exact contexts contain only ordinary JSON objects, arrays, and strings. The retention branch refuses other domains, including tuple/list substitutions, object subclasses, nonfinite values, cycles, and non-string object keys. This prevents a Python value that merely serializes like the reviewed JSON from inheriting its assignment.

P2U, P3, and later authority, attempt, and public-writer packets have no entry in this mapping. Later `security_or_authority` classifications remain required. Adding that flag to either accepted context also prevents qualification. Ordinary unflagged work outside the retention family keeps `gpt-6-luna/medium`; ordinary flagged work continues to require decomposition. All accepted supervisor pins and outputs are preserved.

## Evidence and validation

The frozen input is `/home/atlas/Documents/Codex/2026-10-14/task-10/du04-writer-evidence/routing-prerequisite.json`, SHA-256 `de2fa649dd0b153099a023de6983c39dacb9c1a0bbbb6808b409c811257e4a4a`. Its prior result for both contexts was `decomposition_required` with no assignments.

The C3 and P2 source reviews recorded `PASS_SOURCE_ONLY`. Their evidence hashes are pinned in the new mapping. Independent API/plan and intended-goal reviews of this bounded routing proposal passed before final acceptance; their records are in the evidence directory below. The current DU04 plan retains separate qualification for each later packet, consistent with this change.

The focused command passes **41 tests**, including all **28 original tests** and **13 added retention tests**:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 templates/local-automation-runtime/tests/test_local_sizing.py
git diff --check
```

The added tests cover both exact contexts, all nonempty role subsets and their orderings, task assignments and aliases, every top-level and contract field, individual file/criterion/interface/flag mutations, full packet limits, role and gate refusals, unknown and later packets, sensitivity classifications, malformed domains, key ordering, and isolation of returned evidence from immutable pins.

A separate pure-function comparison confirms **244 qualification outputs** and **20 supervisor task routes** are identical to the accepted base. Every original source statement is unchanged except one early retention branch; the original test prefix is byte-identical. The exact two new contexts each qualify with three files, three criteria, one interface, two coding roles, one retained flag, and zero open questions.

Source and test SHA-256 values at validation:

- `atlas_local_sizing.py`: `b9bfa6c5f28192f5ba643aa7c88d7dcc44bbe924e58f997cb1d43554a5326d6f`
- `tests/test_local_sizing.py`: `0df50654011ea079b17aeb35511da9e7d4ad927ac59d70eea2c03674fdc7d3d5`

Local evidence directory: `/home/atlas/Documents/Codex/2026-10-16/task-3/retention-routing/`. It contains the frozen prerequisite, proposal, independent reviews, baseline manifest, focused test log, preservation comparison, and complete qualification results. Reproduce the comparison with `PYTHONDONTWRITEBYTECODE=1 python3 ../retention-routing/validate-routing.py` from this isolated checkout.

## Remaining qualification

This change does not establish live retention provenance or database authority. P2 remains a historical mechanical verifier; its caller-owned timestamp serialization and cross-TimeZone cold-readback limitation still require the separate P2U amendment before P3. Later packet mappings require their own complete contexts and reviews. No runtime launch, model/provider request, network call, credential access, security-policy change, or database operation was performed. No operational pin was changed and nothing was pushed, merged, or deployed.
