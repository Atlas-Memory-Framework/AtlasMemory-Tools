"""Deterministic, opt-in local work sizing and fixed role routing.

File scope uses a conservative path rule: paths need an extension, except the
conventional extensionless files and explicitly maintained extensionless paths
listed below. The helper does not inspect a checkout to guess whether a path
names a file.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any


POLICY_ID = "local-luna-unit-v1"
POLICY_VERSION = 1
CONTRACT_FIELDS = {
    "policy_id",
    "role_purposes",
    "changed_interfaces",
    "unresolved_questions",
    "complexity_flags",
}
PURPOSES = {"implementation", "validation", "decomposition", "review", "goal-review"}
COMPLEXITY_FLAGS = {
    "security_or_authority",
    "migration",
    "new_dependency_or_service",
    "cross_component_protocol",
}
EXTENSIONLESS_FILES = {"Makefile", "LICENSE", "Dockerfile"}
MAINTAINED_EXTENSIONLESS_PATHS = {
    "templates/local-automation-runtime/atlas-agent-orchestrator",
}
FIXED_PURPOSES = {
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
    "goal-review": "goal-review",
}


def _strings(value: Any, field: str, reasons: list[str]) -> list[str] | None:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        reasons.append(f"{field} must be a list of strings")
        return None
    values = [item.strip() for item in value]
    if any(not item for item in values):
        reasons.append(f"{field} cannot contain blank strings")
    if len(set(values)) != len(values):
        reasons.append(f"{field} cannot contain duplicates")
    return values


def _file_path(value: str) -> bool:
    if value != value.strip() or not value or "\\" in value or value.startswith(("/", "~")):
        return False
    if any(char in value for char in "*?[]{}") or ":" in value:
        return False
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    file_path = PurePosixPath(value)
    return (
        bool(file_path.suffix)
        or file_path.name in EXTENSIONLESS_FILES
        or value in MAINTAINED_EXTENSIONLESS_PATHS
    )


def _role_records(roles: list[dict[str, Any]] | None, reasons: list[str]) -> list[dict[str, Any]]:
    if roles is None:
        return []
    if not isinstance(roles, list):
        reasons.append("roles must be a list of role objects")
        return []
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in roles:
        if not isinstance(role, dict):
            reasons.append("each role must be an object")
            continue
        role_id = role.get("role_id", role.get("id"))
        if not isinstance(role_id, str) or not role_id.strip():
            reasons.append("each role must have a nonblank role_id or id")
            continue
        role_id = role_id.strip()
        if role_id in seen:
            reasons.append(f"duplicate selected role: {role_id}")
            continue
        seen.add(role_id)
        gate = role.get("goal_gate", False)
        if not isinstance(gate, bool):
            reasons.append(f"role {role_id} goal_gate must be boolean")
        records.append({"role_id": role_id, "goal_gate": gate is True})
    return records


def qualify(context: dict[str, Any], roles: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Qualify an opt-in bounded coding packet and assign its fixed model routes."""
    reasons: list[str] = []
    contract = context.get("local_execution_v1") if isinstance(context, dict) else None
    if isinstance(context, dict) and "local_execution_v1" not in context:
        return {
            "status": "legacy", "policy_id": None, "policy_version": POLICY_VERSION,
            "reasons": [], "assignments": {},
            "observed_counts": _empty_counts(),
        }
    if not isinstance(contract, dict):
        return _blocked(["local_execution_v1 must be an object"], contract)

    unknown = sorted((str(key) for key in set(contract).difference(CONTRACT_FIELDS)))
    missing = sorted(CONTRACT_FIELDS.difference(contract))
    if unknown:
        reasons.append("unknown local_execution_v1 field(s): " + ", ".join(str(key) for key in unknown))
    if missing:
        reasons.append("missing local_execution_v1 field(s): " + ", ".join(missing))
    if contract.get("policy_id") != POLICY_ID or not isinstance(contract.get("policy_id"), str):
        reasons.append(f"unsupported policy_id; expected {POLICY_ID}")

    raw_purposes = contract.get("role_purposes")
    if not isinstance(raw_purposes, dict) or any(
        not isinstance(role_id, str) or not role_id.strip() or not isinstance(purpose, str)
        for role_id, purpose in raw_purposes.items()
    ):
        reasons.append("role_purposes must map nonblank role IDs to purpose strings")
        role_purposes: dict[str, str] = {}
    else:
        role_purposes = {role_id.strip(): purpose for role_id, purpose in raw_purposes.items()}
        if any(purpose not in PURPOSES for purpose in role_purposes.values()):
            reasons.append("role_purposes contains an unknown purpose")
    records = _role_records(roles, reasons)
    if roles is None:
        records = [{"role_id": role_id, "goal_gate": False} for role_id in role_purposes]
    if not records:
        reasons.append("at least one selected role is required")

    assignments: dict[str, dict[str, str]] = {}
    coding_count = 0
    for record in records:
        role_id = record["role_id"]
        purpose = role_purposes.get(role_id)
        if purpose is None:
            reasons.append(f"role {role_id} has no explicit purpose")
            continue
        if purpose not in PURPOSES:
            reasons.append(f"role {role_id} has unknown purpose")
            continue
        fixed = FIXED_PURPOSES.get(role_id)
        if record["goal_gate"]:
            if fixed and fixed != "goal-review":
                reasons.append(f"role {role_id} cannot be relabeled as a goal gate")
            fixed = "goal-review"
        if fixed and purpose != fixed:
            reasons.append(f"role {role_id} purpose must be {fixed}")
            continue
        if purpose in {"implementation", "validation"}:
            coding_count += 1
            model, reasoning = "gpt-6-luna", "medium"
            route_reason = "bounded coding or validation work uses the fixed local unit route"
        else:
            model, reasoning = "gpt-6.1-sol", "high"
            route_reason = (
                "decomposition must produce smaller packets without promoting coding"
                if purpose == "decomposition"
                else "review work uses the fixed reasoning route"
            )
        assignments[role_id] = {
            "purpose": purpose, "model": model, "reasoning": reasoning, "reason": route_reason,
        }

    scope = context.get("write_scope") if isinstance(context, dict) else None
    criteria = context.get("acceptance_criteria") if isinstance(context, dict) else None
    interfaces = _strings(contract.get("changed_interfaces"), "changed_interfaces", reasons)
    questions = _strings(contract.get("unresolved_questions"), "unresolved_questions", reasons)
    flags = _strings(contract.get("complexity_flags"), "complexity_flags", reasons)
    paths = _strings(scope, "write_scope", reasons) if scope is not None else None
    criteria_values = _strings(criteria, "acceptance_criteria", reasons) if criteria is not None else None
    if coding_count and scope is None:
        reasons.append("write_scope must explicitly name repository-relative files")
    if coding_count and criteria is None:
        reasons.append("acceptance_criteria must be explicit")
    if flags is not None and any(flag not in COMPLEXITY_FLAGS for flag in flags):
        reasons.append("complexity_flags contains an unknown flag")
    if coding_count:
        if paths is not None:
            invalid_paths = [path for path in paths if not _file_path(path)]
            if invalid_paths:
                reasons.append("write_scope entries must be explicit repository-relative file paths: " + ", ".join(invalid_paths))
            if len(paths) < 1:
                reasons.append("coding roles require at least one scoped file")
        if criteria_values is not None:
            substantive = [
                value for value in criteria_values
                if len(value) >= 12 and value.lower() not in {"done", "complete", "tbd", "n/a", "none"}
            ]
            if len(substantive) != len(criteria_values):
                reasons.append("acceptance_criteria must be substantive, nonblank statements")
            if len(criteria_values) < 1:
                reasons.append("coding roles require at least one acceptance criterion")

    counts = {
        "roles": len(records), "coding_or_validation_roles": coding_count,
        "write_scope_files": len(paths) if paths is not None else None,
        "acceptance_criteria": len(criteria_values) if criteria_values is not None else None,
        "changed_interfaces": len(interfaces) if interfaces is not None else None,
        "unresolved_questions": len(questions) if questions is not None else None,
        "complexity_flags": len(flags) if flags is not None else None,
    }
    if reasons:
        return {"status": "blocked", "policy_id": POLICY_ID if contract.get("policy_id") == POLICY_ID else None, "policy_version": POLICY_VERSION,
                "reasons": reasons, "assignments": {}, "observed_counts": counts}

    oversized = coding_count > 0 and bool(paths is not None and len(paths) > 4)
    oversized = oversized or coding_count > 0 and bool(criteria_values is not None and len(criteria_values) > 3)
    oversized = oversized or coding_count > 0 and bool(interfaces is not None and len(interfaces) > 1)
    needs_decomposition = coding_count > 0 and bool(questions or flags)
    if oversized:
        status = "split_required"
        reasons.append("bounded scope exceeds the local unit policy")
    elif needs_decomposition:
        status = "decomposition_required"
        reasons.append("resolve open questions or complexity before coding or validation")
    else:
        status = "qualified"
        if coding_count == 0 and any(purpose == "decomposition" for purpose in role_purposes.values()):
            reasons.append("decomposition-only assignments must produce smaller packets and stay at decomposition scope")
    permitted = assignments if status == "qualified" else {
        role_id: route for role_id, route in assignments.items() if route["purpose"] == "decomposition"
    } if status == "decomposition_required" else {}
    return {"status": status, "policy_id": POLICY_ID, "policy_version": POLICY_VERSION,
            "reasons": reasons, "assignments": permitted,
            "observed_counts": counts}


def _blocked(reasons: list[str], contract: Any) -> dict[str, Any]:
    policy = contract.get("policy_id") if isinstance(contract, dict) else None
    return {"status": "blocked", "policy_id": POLICY_ID if policy == POLICY_ID else None,
            "policy_version": POLICY_VERSION, "reasons": reasons, "assignments": {},
            "observed_counts": _empty_counts()}


def _empty_counts() -> dict[str, int | None]:
    return {
        "roles": 0, "coding_or_validation_roles": 0, "write_scope_files": None,
        "acceptance_criteria": None, "changed_interfaces": None,
        "unresolved_questions": None, "complexity_flags": None,
    }


def assignment_for_task(task: dict[str, Any]) -> dict[str, str]:
    """Return one role's fixed route from its work-item context or raise."""
    if not isinstance(task, dict):
        raise ValueError("role task must be an object")
    role_id = task.get("role_id", task.get("id"))
    context = task.get("work_item_context", task)
    if not isinstance(role_id, str) or not isinstance(context, dict):
        raise ValueError("role task must include a role_id and work_item_context object")
    whole_packet = qualify(context)
    whole_route = whole_packet.get("assignments", {}).get(role_id)
    if whole_packet.get("status") not in {"qualified", "decomposition_required"} or whole_route is None:
        detail = "; ".join(whole_packet.get("reasons") or []) or whole_packet.get("status", "unqualified")
        raise ValueError(f"role {role_id} has no qualified local assignment: {detail}")
    result = qualify(context, roles=[task])
    assignment = result.get("assignments", {}).get(role_id)
    if result.get("status") != "qualified" or assignment is None:
        detail = "; ".join(result.get("reasons") or []) or result.get("status", "unqualified")
        raise ValueError(f"role {role_id} has no qualified local assignment: {detail}")
    return dict(assignment)
