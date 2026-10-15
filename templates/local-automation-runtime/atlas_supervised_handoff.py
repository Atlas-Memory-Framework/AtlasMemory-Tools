"""Pure contract and classification helpers for supervised local role handoffs.

Persistence, artifact staging, checkout observation, and host dispatch belong to
an explicit supervisory wrapper. These functions only validate supplied data.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
import copy
from dataclasses import asdict, is_dataclass
from typing import Any

import atlas_local_sizing
import atlas_workflows


PROTOCOL_VERSION = 1
TERMINAL_RESULT_STATUSES = {"complete", "failed", "blocked", "incomplete"}
_HEX_REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BINDING_FIELDS = {
    "protocol_version", "handoff_id", "work_item_id", "operation_id", "supervisor_id",
    "claim_fingerprint", "run_id", "template_id", "rework_count", "context_hash",
    "contract_hash", "checkout", "revision", "generation", "prior_run_snapshot_hash",
    "role_id", "role_assignment", "packet_hash", "artifact_generation", "binding_hash",
}


class HandoffRefusal(ValueError):
    """Raised when supplied handoff or import data fails a frozen fence."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def canonical_json(value: Any) -> bytes:
    """Encode JSON-compatible protocol data deterministically."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HandoffRefusal("malformed", "handoff data must be finite JSON-compatible values") from exc


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _object_dict(value: Any, name: str) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if is_dataclass(value):
        return asdict(value)
    method = getattr(value, "to_dict", None)
    if callable(method):
        result = method()
        if isinstance(result, dict):
            return result
    raise HandoffRefusal("malformed", f"{name} must be an object or workflow model")


def _nonblank(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HandoffRefusal("malformed", f"{name} must be a nonblank string")
    return value.strip()


def _template_and_run(template: Any, run: Any) -> tuple[atlas_workflows.TeamTemplate, atlas_workflows.TeamRun]:
    try:
        template_value = template if isinstance(template, atlas_workflows.TeamTemplate) else atlas_workflows.TeamTemplate.from_dict(_object_dict(template, "template"))
        run_value = run if isinstance(run, atlas_workflows.TeamRun) else atlas_workflows.TeamRun.from_dict(_object_dict(run, "run"))
    except (KeyError, TypeError, ValueError) as exc:
        raise HandoffRefusal("malformed", f"invalid workflow template or run: {exc}") from exc
    errors = template_value.validate()
    if errors:
        raise HandoffRefusal("contract", "; ".join(errors))
    return template_value, run_value


def _context_sizing(context: dict[str, Any], template: atlas_workflows.TeamTemplate) -> tuple[dict[str, Any], dict[str, Any]]:
    records = [{"role_id": role.id, "goal_gate": role.goal_gate} for role in template.roles]
    qualification = atlas_local_sizing.qualify(context, roles=records)
    if qualification.get("status") != "qualified":
        reason = "; ".join(qualification.get("reasons") or []) or str(qualification.get("status"))
        raise HandoffRefusal("sizing", f"workflow does not have qualified local sizing: {reason}")
    contract_hash = sha256_json({
        "template": template.to_dict(),
        "context": context,
        "qualification": qualification,
    })
    return qualification, {"context_hash": sha256_json(context), "contract_hash": contract_hash}


def _eligible_role(template: atlas_workflows.TeamTemplate, run: atlas_workflows.TeamRun) -> atlas_workflows.TeamRole:
    if run.status != "running":
        raise HandoffRefusal("run_state", f"workflow run is not eligible for another role: {run.status}")
    roles_by_id = {role.id: role for role in template.roles}
    for role_id, result in run.role_results.items():
        if role_id not in roles_by_id:
            raise HandoffRefusal("contract", f"workflow run contains unknown role result: {role_id}")
        if not isinstance(result, atlas_workflows.TeamRunRoleResult) or result.role_id != role_id:
            raise HandoffRefusal("role_identity", f"workflow result identity does not match role key: {role_id}")
    # Re-run maintained normalization and dependency checks against a deep copy.
    # Stored `running` status and precomputed contract_issues are not authority:
    # validators must derive whether every attempted result still satisfies its
    # current role contract before anything downstream can become eligible.
    normalized_run = copy.deepcopy(run)
    try:
        atlas_workflows.apply_role_results(template=template, run=normalized_run, results=[])
    except (KeyError, TypeError, ValueError) as exc:
        raise HandoffRefusal("contract", f"workflow run results are malformed: {exc}") from exc
    if normalized_run.status != "running":
        raise HandoffRefusal("run_state", f"normalized workflow run is not eligible for another role: {normalized_run.status}")
    for role_id, result in normalized_run.role_results.items():
        role = roles_by_id[role_id]
        if not atlas_workflows.role_result_satisfies_outputs(role, result):
            raise HandoffRefusal("contract", f"attempted role result does not satisfy its workflow contract: {role_id}")
    ordered_ids = [role_id for phase in template.role_phases() for role_id in phase]
    for role_id in ordered_ids:
        role = roles_by_id[role_id]
        if role_id in run.role_results:
            continue
        if atlas_workflows.role_dependency_blockers(role, run, roles_by_id):
            continue
        return role
    raise HandoffRefusal("no_eligible_role", "workflow has no unattempted dependency-satisfied role")


def prepare_role_handoff(
    *,
    item: dict[str, Any],
    claim: dict[str, Any],
    supervisor_id: str,
    context: dict[str, Any],
    template: Any,
    run: Any,
    checkout: str,
    revision: str,
    generation: int,
    handoff_id: str,
    prior_run_snapshot_hash: str,
) -> dict[str, Any]:
    """Build one deterministic eligible packet and its immutable identity binding.

    The caller supplies independently observed revision/checkout and a fresh
    opaque handoff ID. This helper does not inspect files, execute commands, or
    mutate its inputs.
    """
    if not isinstance(item, dict) or not isinstance(claim, dict) or not isinstance(context, dict):
        raise HandoffRefusal("malformed", "item, claim, and context must be objects")
    source_id = item.get("id") or item.get("work_item_id") or item.get("source_id")
    source_id = _nonblank(source_id, "work item ID")
    owner = _nonblank(supervisor_id, "supervisor ID")
    lifecycle = item.get("lifecycle") if isinstance(item.get("lifecycle"), dict) else {}
    item_state = lifecycle.get("state") or item.get("state") or item.get("status")
    if not isinstance(item_state, str) or item_state.strip().lower() != "running":
        raise HandoffRefusal("item_state", "work item must already be active")
    if item.get("claim") != claim or claim.get("claimed_by") != owner:
        raise HandoffRefusal("claim_owner", "claim does not belong to this supervisor")
    if not isinstance(claim.get("claimed_at"), str) or not claim["claimed_at"].strip():
        raise HandoffRefusal("claim", "claim timestamp is missing")
    if isinstance(claim.get("pid"), bool) or not isinstance(claim.get("pid"), int):
        raise HandoffRefusal("claim", "claim process identity is malformed")
    checkout_value = _nonblank(checkout, "checkout identity")
    revision_value = _nonblank(revision, "repository revision")
    if not _HEX_REVISION.fullmatch(revision_value):
        raise HandoffRefusal("revision", "repository revision must be a full hexadecimal Git object ID")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise HandoffRefusal("generation", "generation must be a positive integer")
    handoff_value = _nonblank(handoff_id, "handoff ID")
    try:
        if str(uuid.UUID(handoff_value)) != handoff_value:
            raise ValueError("noncanonical UUID")
    except (ValueError, AttributeError) as exc:
        raise HandoffRefusal("handoff_id", "handoff ID must be a canonical UUID") from exc
    if not _SHA256.fullmatch(prior_run_snapshot_hash):
        raise HandoffRefusal("snapshot", "prior run snapshot hash must be lowercase SHA256")

    template_value, run_value = _template_and_run(template, run)
    if run_value.work_item_id != source_id:
        raise HandoffRefusal("run_identity", "workflow run belongs to a different work item")
    if run_value.template_id != template_value.id:
        raise HandoffRefusal("run_identity", "workflow run uses a different template")
    qualification, hashes = _context_sizing(context, template_value)
    role = _eligible_role(template_value, run_value)
    packets = atlas_workflows.role_task_packets(template_value, run_value, work_item_context=context)
    packet = next((value for value in packets if value.get("role_id") == role.id), None)
    if not isinstance(packet, dict):
        raise HandoffRefusal("packet", "selected role packet is unavailable")
    assignment = qualification.get("assignments", {}).get(role.id)
    try:
        fixed_assignment = atlas_local_sizing.assignment_for_task(packet)
    except (KeyError, TypeError, ValueError) as exc:
        raise HandoffRefusal("sizing", f"selected role has no fixed assignment: {exc}") from exc
    if assignment != fixed_assignment:
        raise HandoffRefusal("sizing", "selected role assignment differs from qualified template sizing")

    rework_count = lifecycle.get("rework_count", 0)
    if isinstance(rework_count, bool) or not isinstance(rework_count, int) or rework_count < 0:
        raise HandoffRefusal("rework", "work item rework count is malformed")
    binding = {
        "protocol_version": PROTOCOL_VERSION,
        "handoff_id": handoff_value,
        "work_item_id": source_id,
        "operation_id": item.get("operation_id") or f"atlas-work-item:{source_id}",
        "supervisor_id": owner,
        "claim_fingerprint": sha256_json(claim),
        "run_id": run_value.id,
        "template_id": template_value.id,
        "rework_count": rework_count,
        "context_hash": hashes["context_hash"],
        "contract_hash": hashes["contract_hash"],
        "checkout": checkout_value,
        "revision": revision_value,
        "generation": generation,
        "prior_run_snapshot_hash": prior_run_snapshot_hash,
        "role_id": role.id,
        "role_assignment": fixed_assignment,
        "packet_hash": sha256_json(packet),
        "artifact_generation": sha256_json({"source_id": source_id, "generation": generation,
                                             "handoff_id": handoff_value}),
    }
    binding["binding_hash"] = sha256_json(binding)
    return {"binding": binding, "packet": packet}


def _parse_terminal_role_result(result_bytes: bytes, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result_bytes, bytes):
        raise HandoffRefusal("malformed", "original role result must be supplied as bytes")
    try:
        root = json.loads(result_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HandoffRefusal("result_json", "original role result is not valid JSON") from exc
    if not isinstance(root, dict) or set(root) != {"role_results"}:
        raise HandoffRefusal("result_shape", "role result envelope must contain only role_results")
    records = root.get("role_results")
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise HandoffRefusal("result_shape", "exactly one role result is required")
    result = records[0]
    allowed = {"role_id", "status", "outputs", "evidence", "notes", "contract_issues", "goal_review"}
    if set(result).difference(allowed):
        raise HandoffRefusal("result_shape", "role result contains unsupported fields")
    if result.get("role_id") != binding.get("role_id"):
        raise HandoffRefusal("role", "role result does not match the reserved role")
    status = result.get("status")
    if not isinstance(status, str) or status not in TERMINAL_RESULT_STATUSES:
        raise HandoffRefusal("result_status", "role result must have one terminal attempt status")
    outputs = result.get("outputs", {})
    evidence = result.get("evidence", [])
    issues = result.get("contract_issues", [])
    notes = result.get("notes", "")
    if not isinstance(outputs, dict) or any(not isinstance(key, str) or not isinstance(value, str) for key, value in outputs.items()):
        raise HandoffRefusal("result_shape", "role outputs must map strings to strings")
    if not isinstance(evidence, list) or any(not isinstance(value, str) for value in evidence):
        raise HandoffRefusal("result_shape", "role evidence must be a list of strings")
    if not isinstance(issues, list) or any(not isinstance(value, str) for value in issues):
        raise HandoffRefusal("result_shape", "role contract issues must be a list of strings")
    if not isinstance(notes, str):
        raise HandoffRefusal("result_shape", "role notes must be a string")
    return result


def _validate_binding(binding: Any) -> dict[str, Any]:
    if not isinstance(binding, dict):
        raise HandoffRefusal("binding", "handoff binding must be an object")
    if set(binding) != _BINDING_FIELDS:
        raise HandoffRefusal("binding", "handoff binding has missing or unsupported fields")
    supplied_hash = binding.get("binding_hash")
    body = {key: value for key, value in binding.items() if key != "binding_hash"}
    if not isinstance(supplied_hash, str) or not _SHA256.fullmatch(supplied_hash) or sha256_json(body) != supplied_hash:
        raise HandoffRefusal("binding", "handoff binding hash is invalid")
    if body.get("protocol_version") != PROTOCOL_VERSION:
        raise HandoffRefusal("binding", "unsupported handoff protocol version")
    for key in ("claim_fingerprint", "context_hash", "contract_hash", "prior_run_snapshot_hash", "packet_hash"):
        if not isinstance(body.get(key), str) or not _SHA256.fullmatch(body[key]):
            raise HandoffRefusal("binding", f"handoff binding {key} is malformed")
    for key in ("handoff_id", "work_item_id", "operation_id", "supervisor_id", "run_id", "template_id", "checkout", "role_id", "artifact_generation"):
        _nonblank(body.get(key), f"handoff binding {key}")
    if not isinstance(body.get("revision"), str) or not _HEX_REVISION.fullmatch(body["revision"]):
        raise HandoffRefusal("binding", "handoff binding revision is malformed")
    for key in ("generation", "rework_count"):
        value = body.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < (1 if key == "generation" else 0):
            raise HandoffRefusal("binding", f"handoff binding {key} is malformed")
    assignment = body.get("role_assignment")
    if not isinstance(assignment, dict) or not isinstance(assignment.get("model"), str) or not isinstance(assignment.get("reasoning"), str):
        raise HandoffRefusal("binding", "handoff binding role assignment is malformed")
    return body


def classify_role_result_import(
    *,
    envelope: dict[str, Any],
    result_bytes: bytes,
    expected_binding: dict[str, Any],
    expected_packet: dict[str, Any],
    accepted_receipts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify one role-result import as accepted/duplicate or refuse it.

    The host receipt is a supervisor correlation record, not cryptographic
    worker authentication. No file or external state is read or modified.
    """
    if not isinstance(envelope, dict):
        raise HandoffRefusal("envelope", "import envelope must be an object")
    required = {"binding", "host_receipt", "result_sha256"}
    if set(envelope) != required:
        raise HandoffRefusal("envelope", "import envelope has missing or unsupported fields")
    binding_body = _validate_binding(envelope.get("binding"))
    expected_body = _validate_binding(expected_binding)
    handoff_id = binding_body.get("handoff_id")
    digest = hashlib.sha256(result_bytes).hexdigest() if isinstance(result_bytes, bytes) else None
    receipt = envelope.get("host_receipt")
    if not isinstance(receipt, dict):
        raise HandoffRefusal("host_receipt", "supervisor host receipt must be an object")
    receipt_fields = {"invocation_id", "transport", "checkout", "revision", "model", "reasoning"}
    if set(receipt) != receipt_fields:
        raise HandoffRefusal("host_receipt", "supervisor host receipt has missing or unsupported fields")
    receipts = accepted_receipts if isinstance(accepted_receipts, dict) else {}
    prior = receipts.get(handoff_id)
    if prior is not None:
        if not isinstance(prior, dict):
            raise HandoffRefusal("replay_conflict", "stored accepted receipt is malformed")
        same = (
            prior.get("binding") == envelope.get("binding")
            and prior.get("host_receipt") == receipt
            and prior.get("result_sha256") == digest
            and envelope.get("result_sha256") == digest
        )
        if same:
            return {"status": "duplicate", "handoff_id": handoff_id,
                    "receipt": prior.get("acknowledgement", prior)}
        raise HandoffRefusal("replay_conflict", "handoff ID already has a different accepted result")

    if binding_body != expected_body:
        raise HandoffRefusal("stale_binding", "import binding does not match the current reservation")
    if envelope.get("result_sha256") != digest or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise HandoffRefusal("result_hash", "original result bytes do not match the envelope hash")
    packet = expected_packet
    if not isinstance(packet, dict) or sha256_json(packet) != binding_body.get("packet_hash"):
        raise HandoffRefusal("packet", "current selected packet does not match the binding")
    if receipt.get("transport") != "supervised_in_app":
        raise HandoffRefusal("host_receipt", "host receipt transport must be supervised_in_app")
    _nonblank(receipt.get("invocation_id"), "host invocation ID")
    if receipt.get("checkout") != binding_body.get("checkout") or receipt.get("revision") != binding_body.get("revision"):
        raise HandoffRefusal("host_receipt", "host receipt checkout or revision does not match the binding")
    assignment = binding_body.get("role_assignment")
    if not isinstance(assignment, dict):
        raise HandoffRefusal("binding", "role assignment is missing from binding")
    for key in ("model", "reasoning"):
        if receipt.get(key) != assignment.get(key):
            raise HandoffRefusal("host_receipt", f"host receipt {key} does not match the fixed assignment")
    result = _parse_terminal_role_result(result_bytes, binding_body)
    return {"status": "accepted", "handoff_id": handoff_id,
            "binding": envelope["binding"], "host_receipt": receipt,
            "result_sha256": digest, "role_result": result}
