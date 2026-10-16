# Local supervisor source contract

This document records the source-level pins contract used by the finite local supervisor. It describes declarations only. Decoding pins does not inspect paths, Git state, inputs, queue contents, credentials, or grant execution authority; those observations belong to the later input guard.

## Pins v1

`_decode_cycle_pins(raw: bytes) -> dict` accepts exactly one strict UTF-8 JSON object. The top level has exactly `schema_version`, `kind`, `queue_path`, `runtime`, `execution_checkouts`, `inputs`, `admitted_item_ids`, `item_closure`, and `template_source`. Version is integer `1` (a Boolean is invalid); kind is `atlas-local-supervisor-pins`. Unknown or missing fields, duplicate JSON object keys, nonfinite numbers, invalid UTF-8, trailing JSON values, and non-object roots raise `ValueError`. The result is a fresh copy with no coercion or normalization.

The nested shapes are exact:

| Object | Fields |
| --- | --- |
| `runtime` | `checkout_path`, `head` |
| execution checkout | `checkout_path`, `head`, `entry_changes` |
| entry change | `path`, `index_sha256`, `worktree_sha256`, `index_state`, `worktree_state` |
| input | `kind`, `path`, `sha256` |
| closure item | `item_id`, `operation_id`, `execution_checkout`, `depends_on`, `immutable_sha256` |
| `template_source` | `mode`, `path`, `candidates` |

Full Git IDs are 40 or 64 lowercase hexadecimal characters. SHA-256 digests are 64 lowercase hexadecimal characters. Absolute paths begin with `/` and cannot be `/` itself or end in `/`. Relative entry paths cannot begin with `/` or `~`. Both forms reject NUL, backslash, glob characters (`*`, `?`, `[` and `]`), colon, empty components, `.` and `..`; relative paths also reject `.git` and descendants. These are lexical checks only; no resolution or symlink test occurs.

Execution checkouts are nonempty and sorted by unique `checkout_path`; the runtime checkout may also be an execution checkout. Each `entry_changes` array is sorted by unique relative path. Entry states use `unchanged|added|modified|deleted|untracked` for the index and `unchanged|modified|deleted|untracked` for the worktree. An unchanged/added/modified index state has an index digest; deleted/untracked has null. Unchanged/modified/untracked worktree state has a worktree digest; deleted has null. An untracked worktree requires an untracked index; an untracked index requires an untracked worktree. A deleted index permits only deleted or untracked worktree state. Changed present entry files must have a matching absolute `entry_file` input under that checkout, and its input digest must equal the declared worktree digest. The decoder checks these declared relationships and does not infer actual HEAD or file state.

Inputs are nonempty and sorted by unique absolute path; digests are valid and unique. Kinds are `plan`, `spec`, `role_command_config`, `team_template`, `registry`, `agent_instruction`, and `entry_file`. Exactly one `role_command_config` input is required. Admitted item IDs are nonempty, nonblank, sorted, and unique. Closure records are nonempty and sorted by unique item ID; operation IDs are unique, dependency arrays are sorted and unique, and every digest/path has the stated syntax. Every admitted ID must be present, every dependency must resolve, and recursive reachability from admitted IDs must equal the complete closure. Cycles and irrelevant extra closure records are refused. Every closure execution checkout must be listed.

`template_source.mode` is `directory` or `file`; candidates are a nonempty sorted unique list of absolute paths. File mode has exactly `[path]` and that is the sole `team_template` input. Directory mode candidates must be immediate children of `path`, end in `.json`, and each must be a declared `team_template` input; every template input must appear in candidates. B1 does not assert directory membership. The later input guard checks the complete candidate set before reading any template bytes and rechecks it at each checkpoint.

`_decode_cycle_pins` performs no file, Git, provider, worker, store, process, network, clock, or credential operations and has no production call site. B4 owns path resolution, actual checkout/input observations, selected-item correspondence, and scope enforcement.

## Receipt v1

`_decode_cycle_receipt(raw: bytes) -> list[dict]` accepts a nonempty UTF-8 JSONL byte sequence. Every line contains exactly one object and ends with LF; blank lines, CRLF, an absent final LF, malformed UTF-8, duplicate JSON keys, nonfinite constants, missing/extra fields, and incorrect types raise `ValueError`. Returned event dictionaries are deep copies. The exact event fields are `schema_version`, `kind`, `queue_path`, `queue_key`, `cycle_id`, `seq`, `event`, `elapsed_seconds`, `prior_event_acknowledged`, `initialization_ack`, `pins_sha256`, `admitted_fingerprints`, `limits`, `counters`, `operation_id`, `source_id`, `claim_key`, `invocation_id`, `effects`, `result_sha256`, `stored_result_sha256`, `controller_reason`, `terminal_outcome`, and `unresolved`.

Each event has schema version `1`, kind `atlas-local-supervisor-event`, and an event from `opened`, `step_started`, `claim_intent`, `claimed`, `claim_not_acquired`, `launch_intent`, `worker_returned`, `result_intent`, `result_acknowledged`, `claim_settled`, `terminal`, or `closed`. Queue paths and stop-file paths use the pins decoder's lexical absolute-path rules. `queue_key` is SHA-256 of the UTF-8 queue path; `cycle_id` is 32 lowercase hex characters; SHA-256 values are 64 lowercase hex. Optional operation/source/invocation IDs are nonblank strings or null. Initialization acknowledgment is exactly `acknowledged`.

`limits` has exactly `max_steps`, `max_claims`, `max_roles`, `role_max`, `cycle_seconds`, `worker_timeout_seconds`, `worker_termination_grace_seconds`, and `stop_file`. The first three integers are positive; `role_max` is 1 through 100. Cycle and worker timeout are finite and positive; termination grace is finite and nonnegative. `counters` has exactly `steps`, `claims_reserved`, `roles_reserved`, and `observed_completed_roles`, all exact nonnegative integers. Counters cannot exceed their configured budgets and observed roles cannot exceed reserved roles. Elapsed time is finite and nonnegative.

`effects` has exactly `claim`, `launch`, and `result`; each has exactly Boolean `attempted` and `ack` from `not_attempted`, `pending`, `acknowledged`, or `unknown`. `not_attempted` requires false, `acknowledged` and `unknown` require true, and `pending` requires false because it records pre-call intent. Hash results and claim keys are lowercase SHA-256 or null. Controller reason and terminal outcome use the exact receipt schema enums; `unresolved` is Boolean.

The first event has sequence zero and null prior acknowledgment. Each later sequence increments by one and its prior acknowledgment equals the preceding sequence. Queue identity, cycle ID, initialization acknowledgment, pins digest, admitted fingerprints, and limits remain identical. Elapsed time and every counter are monotone. These are data-integrity checks only: the decoder does not validate event transition order, infer whether an effect occurred, or decide whether acknowledgment, closure, or restart is safe. It performs no file, Git, clock, provider, worker, store, process, network, or credential operation and has no production call site; those lifecycle decisions belong to B3.

## Durable journal lifecycle

`_CycleJournal(queue_path, pins, pins_raw_sha256, limits, *, cycle_id, acknowledged_closures)` retains validated copies of the decoded pins and limits. Construction performs no filesystem operation. `pins_raw_sha256` binds the original pins-file bytes supplied by the caller; the journal never substitutes a digest of reserialized pins. The queue path must equal `pins.queue_path`.

`acquire_and_open(open_patch)` initializes state and acknowledges the opened event before returning. The receipt path is `<queue parent>/.atlas-supervisor/<sha256(UTF-8 queue path)>/<cycle_id>.jsonl`; the fixed lock is `controller.lock` in that directory. The queue identity is its canonical path, allowing the existing provider to replace its inode. Every ancestor is opened individually with no-follow directory operations. Starting from the accepted durable queue-parent anchor, each state directory is created or checked, then synced with its parent, including existing directories. Queue, lock and receipt files must be singly linked regular files; symlinks, nonregular files, ambiguous paths, unsupported locks and sync failures refuse. The journal holds a nonblocking exclusive OS lock. It never unlinks or replaces the lock.

The journal inspects the queue for active claims and unresolved process state and checks every prior receipt while holding the lock. Every already-held closure key for this queue must have its corresponding receipt present, even when no jobs directory marks the missing cycle. Keys for other queues do not require files in this queue’s state directory. A prior receipt must have canonical bytes, valid schema and transitions, matching filename/queue identity, and a settled closed event whose exact line digest is present in the caller's still-held closure map. The exact current cycle’s preinitialized `<cycle_id>.jobs` directory may exist before its new receipt; an older jobs directory without its matching receipt refuses. It then creates the new receipt exclusively. No failed initialization is retried. No provider claim or worker launch belongs to initialization.

`append(patch)` accepts exactly thirteen adapter-owned fields: `event`, `elapsed_seconds`, `counters`, `operation_id`, `source_id`, `claim_key`, `invocation_id`, `effects`, `result_sha256`, `stored_result_sha256`, `controller_reason`, `terminal_outcome`, and `unresolved`. The journal adds exactly eleven fields: `schema_version`, `kind`, `queue_path`, `queue_key`, `cycle_id`, `seq`, `prior_event_acknowledged`, `initialization_ack`, `pins_sha256`, `admitted_fingerprints`, and `limits`. Missing, extra or overlapping ownership, changed held identities/digests, invented observations, inconsistent reservations and illegal transitions refuse before writing.

| Acknowledged event | Permitted next event |
| --- | --- |
| opened, claim_not_acquired, claim_settled | step_started or terminal |
| step_started | claim_intent or terminal |
| claim_intent | claimed, claim_not_acquired or unresolved terminal |
| claimed | launch_intent, no-launch result_intent or unresolved terminal |
| launch_intent | worker_returned, no-launch result_intent or unresolved terminal |
| worker_returned | result_intent or unresolved terminal |
| result_intent | result_acknowledged or unresolved terminal |
| result_acknowledged | claim_settled or unresolved terminal |
| terminal | closed, only with settled effects and no uncertainty |

Reservation checks use the unchanged A1 integer admission rules and the previous acknowledged counters: a new step requires remaining step, claim and role capacity; a claim requires remaining claim and role capacity; a launch reserves exactly `min(role_max, max_roles - roles_reserved)`. Thus a last admitted step can still claim, a last admitted claim can still launch, and a final partial role allowance is retained. A terminal patch with one spent step before guard refusal must also have had that integer capacity. Receipt elapsed is observed after reservation; the journal does not reconstruct earlier cancellation or deadline observations from a later timestamp.

The direct `launch_intent` to `result_intent` edge is the existing pre-worker cancellation/factory-failure exception. It preserves the reserved role allowance, requires launch attempted=false/ack=not_attempted and no invocation identity, and records the adapter's explicit blocked no-launch result. The journal does not inspect or invent original result contents. Accepted provider/worker interfaces and A3 assessments remain responsible for those contents. A no-launch settlement cannot add completed roles.

Each append writes one canonical JSON line, flushes it and syncs the receipt. Exclusive receipt creation also syncs the containing directory before acknowledging opened. Only a successful return acknowledges the event; the next sequence's prior acknowledgment refers to that success. A short write, write/flush/sync failure or invalid append poisons the journal. It performs no repair write or retry and retains the previous acknowledged event separately from any readable tail bytes.

`close(final_patch)` accepts a settled terminal patch once, appends and syncs terminal, then appends and syncs closed with the identical adapter fields except event. Only after both acknowledgments does it return `(queue_key, cycle_id, sha256(exact_closed_line_including_LF))` and place that digest in `acknowledged_closures[(queue_key, cycle_id)]`. Failure issues no witness. The journal does not change final elapsed, counters, assessment or accepted progress. `release()` closes owned descriptors and releases its lock without appending repairs, deleting receipts, requeueing work or signaling a PID.

A later cycle in the same process may use its still-held closure map. A new process starts with an empty map and refuses even a well-formed closed receipt: readable bytes cannot prove that the previous process observed the last sync return. Truncated, malformed, unclosed or mismatched history also refuses. Restart recovery remains a separate owner-reviewed action with no implementation here. This journal stays private and has no production caller; local synthetic filesystem tests establish source behavior, not live admission, inference, queue-store crash durability or hostile-writer isolation.
