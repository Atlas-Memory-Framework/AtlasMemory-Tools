# Plain technical English: installation and validation

The `plain-technical-english` skill preserves the user's writing rule verbatim and extends the existing Human Readability Review. Agents must use the reader test for new or materially changed Markdown and user-facing technical reports. The checker verifies review records; agents and human reviewers judge meaning.

## Source and installation

- Canonical source: `skills/plain-technical-english/` in AtlasMemory-Tools.
- Installed local skill: `/home/atlas/.codex/skills/plain-technical-english/SKILL.md`.
- Isolated branch: `codex/plain-technical-english-20261016`, based on `b3bba9aa1e679e93b6d730349e8da19e4ac2eb83`.
- Generated Codex copies are registered in `manifests/atlas-tools.v1.json` and produced by the existing harness installer. They retain canonical source paths and checksums.
- Workflow instructions now invoke the rubric in `plan`, `review`, `planning-reviews`, `grill-me`, `critical-ideation`, and the local planning runtime's human-readability reviewer persona. Existing schemas and approval boundaries remain in place.

The source changes belong to the tooling repository. They do not establish that Atlas implements result retention or unattended execution.

## What is enforced

The agent reads the skill and judges whether a reader can explain the answer, actor, action, conditions, reason, and uncertainty. That semantic review is an instruction in the planning and reporting workflow. No hook intercepts every Markdown write or chat message.

When invoked, `check_review.py` verifies every rubric criterion is addressed, a reviewer and reader summary are present, evidence excerpts match their source lines, and the review hash matches the exact document bytes. A reviewer-recorded failure returns exit 1; a pending, malformed, missing, or stale record returns exit 2. Exit 0 confirms a current, complete record with no recorded failures. It does not prove the reviewer's judgment is correct or approve a plan or deployment.

The checker reads the document and review record without changing either. It has no word-count score, reading-age threshold, jargon ban, provider call, or database call. Writing reviews preserve exact quotes, code, commands, identifiers, schemas, logs, and evidence; technical corrections follow their own review process.

## Validation evidence

An independent reviewer received five raw drafts without expected results and judged them before inspecting fixture expectations or the implementation. It accepted the explained technical retry behavior, the explicit untested condition, and the protected-content report. It rejected the short vague report and the report whose changing terms hid storage and ownership. All five judgments matched the fixture expectations. The reviewer found no material correctness or workflow integration issues.

The actual reader summaries, findings, bounded corrections, and two filled review records are retained in [the evaluation record](../evals/plain-technical-english/20261016-review.json). Replaying the clear record returns exit 0; replaying the unclear record returns exit 1. The tests distinguish those judgments from a mechanical classifier: a formally valid but wrong judgment can pass the record checker.

All 13 focused checker tests passed. The full `verify_repo.py` command passed with 121 root tests, 307 pytest tests, and 945 runtime tests, plus static checks and generated Codex/Gemini/Claude adapter verification. After the retained-evidence replay test was added, a final root-suite rerun passed all 122 tests. Skill validation, installed-home verification, and whitespace checks also passed. The independent reviewer inspected the final evidence and documentation additions and found no material issues.

Validation commands:

```sh
python3 -m unittest discover -s tests -p test_plain_technical_english.py -v
python3 -m unittest discover -s tests -p test_manifest_and_harness.py -q
python3 -m unittest discover -s tests -p test_local_plan_agent_runtime.py -q
python3 -m unittest discover -s tests -p test_plan_validator.py -q
python3 scripts/verify_repo.py
```

Use a Python environment with the repository's test dependencies for the full repository command. The system Python lacked `pytest`; the existing `/home/atlas/code/atlas/.venv/bin/python` has the dependencies. This work installed no packages.

## Instructions for other work lanes

Before delivering new or materially changed Atlas Markdown, questions, updates, or reports, read `/home/atlas/.codex/skills/plain-technical-english/SKILL.md` and apply its reader test. State the result first; identify the actor, action, conditions, reason, and uncertainty where relevant. Explain necessary terms and retain important reasoning. Correct material ambiguity using verified context; do not invent facts or shorten away the explanation.

For planning, use the existing `HumanReadabilityReview` and preserve its schema. Reviewers return findings; the owning agent applies accepted edits. For substantial saved deliverables, retain a review record when useful and run `python3 /home/atlas/.codex/skills/plain-technical-english/scripts/check_review.py check <document.md> <review.json>`. Short chat updates use the reader test directly. After a material edit, review the new text again. Do not bulk-rewrite historical Markdown.
