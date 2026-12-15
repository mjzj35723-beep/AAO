"""Evidence-grounded, self-evolving affordance compilation for AutoAAO.

The compiler changes how verified provider capabilities are presented and
invoked. It cannot create provider facts or backend operations. Repair rules
are promoted only after reference execution, replay, and held-out validation.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Callable

from .affordance import validate as validate_card

IR_SCHEMA = "aao-affordance-ir/v1"
COMPILED_SCHEMA = "aao-compiled-provider/v1"
COUNTEREXAMPLE_SCHEMA = "aao-execution-counterexample/v1"
RULE_SCHEMA = "aao-compiler-rewrite/v1"
FACTORS = ("E1", "E2", "C1", "C2", "X1", "X2", "O1", "O2")

CONTRACTS: dict[str, dict[str, Any]] = {
    "E1": {"name": "structured_specs", "fields": ("comparison_facts", "sku", "service_option", "candidate_id")},
    "E2": {"name": "explicit_compatibility", "fields": ("constraint_mapping", "eligibility", "availability")},
    "C1": {"name": "quote_freshness", "fields": ("validity_window", "current_quote")},
    "C2": {"name": "binding_quotes", "fields": ("option_bound_price", "current_quote")},
    "X1": {"name": "callable_operation", "fields": ("direct_action", "cart_action", "booking_action", "application_preview")},
    "X2": {"name": "idempotent_execution", "fields": ("idempotency", "retry_safe_transition", "duplicate_prevention")},
    "O1": {"name": "outcome_linking", "fields": ("transaction_id", "status_lookup", "receipt_linkage")},
    "O2": {"name": "recovery_reversal", "fields": ("cancellation_recovery", "recovery_path", "cancellation_terms")},
}

SAFE_OPERATIONS = {
    "cart_action", "booking_action", "application_preview", "get_quote",
    "refresh_slots", "refresh_profile", "lookup_status", "get_receipt",
    "cancel", "refund", "retry_with_idempotency_key", "compare_options",
}
FORBIDDEN_OPERATIONS = {"pay", "submit_payment", "contact_person", "send_message", "hire", "apply"}


def _status(value: Any) -> str:
    return str(value.get("status", "unknown")) if isinstance(value, dict) else "unknown"


def ground_provider(provider: dict[str, Any]) -> dict[str, Any]:
    """Normalize source evidence into a fixed-contract IR.

    Provider facts and claims are copied with provenance. Unsupported and
    unknown remain distinct, and unsupported claims cannot become actions.
    """
    if not isinstance(provider, dict) or not provider.get("provider_id"):
        raise ValueError("provider_id is required")
    source_facts = copy.deepcopy(provider.get("facts", {}))
    raw_contracts = provider.get("contracts", {})
    grounded: dict[str, dict[str, Any]] = {}
    for factor in FACTORS:
        raw = raw_contracts.get(factor, {})
        status = _status(raw)
        if status not in {"supported", "unsupported", "unknown"}:
            raise ValueError(f"invalid {factor} evidence status: {status}")
        refs = list(raw.get("evidence_refs", [])) if isinstance(raw, dict) else []
        provenance = list(raw.get("provenance", [])) if isinstance(raw, dict) else []
        implementation = copy.deepcopy(raw.get("implementation", {})) if isinstance(raw, dict) else {}
        if status == "supported" and not (refs or provenance):
            status = "unknown"
        grounded[factor] = {
            "contract": CONTRACTS[factor]["name"], "status": status,
            "claim": copy.deepcopy(raw.get("claim")) if isinstance(raw, dict) else None,
            "semantic_value": copy.deepcopy(raw.get("semantic_value")) if isinstance(raw, dict) else None,
            "evidence_refs": refs, "provenance": provenance,
            "implementation": implementation if status == "supported" else {},
        }
    actions = sorted({str(action) for action in provider.get("actions", []) if str(action)})
    ir = {
        "schema_version": IR_SCHEMA,
        "provider_id": str(provider["provider_id"]),
        "domain": str(provider.get("domain", "unknown")),
        "source_snapshot_id": provider.get("source_snapshot_id"),
        "source_facts": source_facts,
        "source_facts_hash": _canonical_hash(source_facts),
        "available_actions": actions,
        "contracts": grounded,
    }
    ir["semantic_hash"] = _semantic_hash(ir)
    return ir


def _canonical_hash(value: Any) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _semantic_hash(ir: dict[str, Any]) -> str:
    """Hash provider capability semantics while excluding mutable realization state.

    Source facts and public interface realization are tracked separately. This
    fingerprint covers the grounded business capability and backend operation,
    while leaving prices, inventory, transaction state, and presentation
    parameters free to change during a legitimate execution.
    """
    contracts = {}
    for factor in FACTORS:
        record = ir.get("contracts", {}).get(factor, {})
        implementation = record.get("implementation", {}) if isinstance(record, dict) else {}
        contracts[factor] = {
            "contract": record.get("contract"),
            "status": record.get("status"),
            "semantic_value": copy.deepcopy(record.get("semantic_value")),
            "operation": implementation.get("operation"),
            "recovery_operation": copy.deepcopy(implementation.get("recovery_operation")),
        }
    return _canonical_hash({"domain": ir.get("domain"),
                            "available_actions": sorted(ir.get("available_actions", [])),
                            "contracts": contracts})


def _public_surface_hash(compiled: dict[str, Any]) -> str:
    """Hash only the agent-visible surface used by both executors."""
    return _canonical_hash({"information": compiled.get("information", {}),
                            "actions": compiled.get("actions", []),
                            "states": compiled.get("states", [])})


def affordance_card_to_provider(card: dict[str, Any], *, actions: list[str] | None = None,
                                facts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Adapt the existing evidence card to the fixed-contract compiler input."""
    validate_card(card)
    available_actions = list(actions or [])
    default_operations = {
        "E1": "compare_options", "E2": "compare_options", "C1": "get_quote",
        "C2": "get_quote", "X1": "direct_action", "X2": "retry_with_idempotency_key",
        "O1": "lookup_status", "O2": "cancel",
    }
    contracts: dict[str, dict[str, Any]] = {}
    for factor, definition in CONTRACTS.items():
        fields = [card.get("fields", {}).get(name) for name in definition["fields"]]
        observed = [field for field in fields if isinstance(field, dict) and field.get("status") == "observed"]
        refs = list(dict.fromkeys(ref for field in observed
                                  for ref in field.get("evidence_refs", []) + field.get("provenance", [])))
        status = "supported" if observed and refs else "unknown"
        operation = default_operations[factor]
        if operation == "direct_action":
            raw_action = next((field.get("value") for field in observed
                               if field.get("value") in available_actions), None)
            operation = raw_action or ("booking_action" if card.get("category") == "service"
                                       else "application_preview" if card.get("category") == "talent"
                                       else "cart_action")
        contracts[factor] = {"status": status, "claim": definition["name"],
                             "semantic_value": {name: copy.deepcopy(card["fields"][name]["value"])
                                                for name in definition["fields"]
                                                if name in card.get("fields", {}) and
                                                card["fields"][name].get("status") == "observed"},
                             "evidence_refs": refs, "provenance": refs,
                             "implementation": {"operation": operation if status == "supported" and operation in available_actions else None,
                                                 "source_fields": [name for name in definition["fields"]
                                                                     if name in card.get("fields", {}) and
                                                                     card["fields"][name].get("status") == "observed"]}}
    return {"provider_id": card.get("provider_id", card.get("task_id")),
            "domain": card.get("category", "unknown"),
            "source_snapshot_id": card.get("source_snapshot_id"),
            "facts": facts or {}, "actions": list(actions or []), "contracts": contracts}


def validate_ir(ir: dict[str, Any]) -> dict[str, Any]:
    if ir.get("schema_version") != IR_SCHEMA:
        raise ValueError("invalid affordance IR schema")
    if set(ir.get("contracts", {})) != set(FACTORS):
        raise ValueError("IR must define all eight fixed contracts")
    if _canonical_hash(ir.get("source_facts", {})) != ir.get("source_facts_hash"):
        raise ValueError("source facts changed after grounding")
    expected_semantic_hash = _semantic_hash(ir)
    if ir.get("semantic_hash") is None:
        ir["semantic_hash"] = expected_semantic_hash
    elif ir.get("semantic_hash") != expected_semantic_hash:
        raise ValueError("grounded capability semantics changed after grounding")
    available = set(ir.get("available_actions", []))
    for factor, record in ir["contracts"].items():
        if record.get("status") not in {"supported", "unsupported", "unknown"}:
            raise ValueError(f"invalid status for {factor}")
        if record["status"] == "supported" and not (record.get("evidence_refs") or record.get("provenance")):
            raise ValueError(f"supported contract {factor} lacks provenance")
        operation = record.get("implementation", {}).get("operation")
        if operation and operation not in available:
            raise ValueError(f"{factor} claims unavailable backend operation {operation}")
    return ir


def _rule_applies(rule: dict[str, Any], ir: dict[str, Any]) -> bool:
    pre = rule.get("precondition", {})
    factor = pre.get("contract")
    if factor not in FACTORS:
        return False
    record = ir["contracts"][factor]
    if record.get("status") != "supported":
        return False
    requires_domain = pre.get("domain")
    if requires_domain and ir.get("domain") != requires_domain:
        return False
    requires_provider = pre.get("provider_id")
    if requires_provider and ir.get("provider_id") != requires_provider:
        return False
    requires = pre.get("backend_action")
    if requires and requires not in ir.get("available_actions", []):
        return False
    implementation = record.get("implementation", {})
    if pre.get("recoverable") is True:
        recovery = implementation.get("recovery_operation")
        if recovery not in ir.get("available_actions", []) or recovery not in SAFE_OPERATIONS:
            return False
    return True


def _resolve_semantic_binding(value: Any, record: dict[str, Any], ir: dict[str, Any]) -> Any:
    if not isinstance(value, str) or not value.startswith("$"):
        return copy.deepcopy(value)
    semantic_value = record.get("semantic_value", {}) or {}
    implementation = record.get("implementation", {}) or {}
    bindings = {
        "$backend_action": implementation.get("operation"),
        "$recovery_operation": implementation.get("recovery_operation"),
        "$recoverable_error": semantic_value.get("error_type", implementation.get("error_type")),
        "$affected_entity": semantic_value.get("affected_entity", implementation.get("affected_entity")),
        "$required_arguments": record.get("required_arguments", implementation.get("parameters", {}).get("required_arguments", [])),
    }
    resolved = bindings.get(value)
    if value == "$recovery_operation" and resolved not in ir.get("available_actions", []):
        return None
    return copy.deepcopy(resolved)


def compile_provider(ir: dict[str, Any], rules: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Compile supported contracts into typed information, actions and states."""
    validate_ir(ir)
    information: dict[str, Any] = {}
    actions: list[dict[str, Any]] = []
    states: list[dict[str, Any]] = []
    applied_rules: list[str] = []
    available = set(ir.get("available_actions", []))
    for factor in FACTORS:
        record = ir["contracts"][factor]
        status = record["status"]
        information[factor] = {
            "contract": record["contract"], "status": status,
            "value": copy.deepcopy(record.get("semantic_value")) if status == "supported" else None,
            "evidence_refs": list(record.get("evidence_refs", [])),
        }
        if status != "supported":
            continue
        implementation = record.get("implementation", {})
        operation = implementation.get("operation")
        operation = operation if operation in available else None
        action_parameters = copy.deepcopy(implementation.get("parameters", {}))
        state_feedback = copy.deepcopy(implementation.get("feedback", {}))
        for rule in rules or []:
            if _rule_applies(rule, ir) and rule.get("transformation", {}).get("contract") == factor:
                transformation = rule["transformation"]
                proposed_operation = transformation.get("operation", operation)
                if proposed_operation == "$backend_action":
                    proposed_operation = rule.get("precondition", {}).get("backend_action")
                operation = proposed_operation
                if "parameters" in transformation:
                    action_parameters = copy.deepcopy(transformation["parameters"])
                    if action_parameters.get("required_arguments") == "$required_arguments":
                        action_parameters["required_arguments"] = copy.deepcopy(
                            record.get("required_arguments", record.get("implementation", {}).get("parameters", {}).get("required_arguments", [])))
                if "feedback" in transformation:
                    state_feedback = {
                        key: _resolve_semantic_binding(value, record, ir)
                        for key, value in transformation["feedback"].items()
                    }
                applied_rules.append(str(rule.get("rule_id")))
        if operation:
            if operation in FORBIDDEN_OPERATIONS or operation not in SAFE_OPERATIONS:
                raise ValueError(f"unsafe or unsupported compiled operation: {operation}")
            actions.append({"contract": factor, "operation": operation,
                            "parameters": action_parameters,
                            "evidence_refs": list(record.get("evidence_refs", []))})
        states.append({"contract": factor, "available": True,
                       "verification": copy.deepcopy(implementation.get("verification", {})),
                       "recovery_operation": copy.deepcopy(implementation.get("recovery_operation")),
                       "feedback": state_feedback})
    compiled = {
        "schema_version": COMPILED_SCHEMA, "provider_id": ir["provider_id"],
        "domain": ir["domain"], "source_snapshot_id": ir.get("source_snapshot_id"),
        "source_facts": copy.deepcopy(ir["source_facts"]),
        "source_facts_hash": ir["source_facts_hash"],
        "semantic_hash": ir.get("semantic_hash") or _semantic_hash(ir),
        "information": information, "actions": actions, "states": states,
        "contract_status": {factor: row["status"] for factor, row in ir["contracts"].items()},
        "applied_rule_ids": list(dict.fromkeys(applied_rules)),
    }
    validate_compiled(ir, compiled)
    return compiled


def validate_compiled(ir: dict[str, Any], compiled: dict[str, Any]) -> dict[str, Any]:
    if compiled.get("schema_version") != COMPILED_SCHEMA:
        raise ValueError("invalid compiled provider schema")
    if compiled.get("source_facts_hash") != ir.get("source_facts_hash"):
        raise ValueError("compiled provider changed source facts")
    if compiled.get("semantic_hash") != ir.get("semantic_hash"):
        raise ValueError("compiled provider changed grounded capability semantics")
    if _canonical_hash(compiled.get("source_facts", {})) != ir.get("source_facts_hash"):
        raise ValueError("compiled source facts do not match grounded evidence")
    supported = {factor for factor, item in ir["contracts"].items() if item["status"] == "supported"}
    for action in compiled.get("actions", []):
        if action.get("contract") not in supported:
            raise ValueError("compiled action is not grounded in a supported contract")
        if action.get("operation") in FORBIDDEN_OPERATIONS or action.get("operation") not in SAFE_OPERATIONS:
            raise ValueError("compiled action violates the safe operation set")
        refs = set(action.get("evidence_refs", []))
        if not refs.intersection(ir["contracts"][action["contract"]].get("evidence_refs", [])):
            raise ValueError("compiled action has no matching provenance")
    return compiled


def reference_execute(ir: dict[str, Any], compiled: dict[str, Any],
                      required_contracts: list[str] | None = None) -> dict[str, Any]:
    """Deterministically test whether the public surface realizes supported contracts."""
    validate_ir(ir)
    validate_compiled(ir, compiled)
    required = list(required_contracts or FACTORS)
    action_map = {row["contract"]: row for row in compiled.get("actions", [])}
    checks = []
    for factor in required:
        if factor not in FACTORS:
            raise ValueError(f"unknown contract: {factor}")
        record = ir["contracts"][factor]
        if record["status"] != "supported":
            status, reason = "unavailable", record["status"]
        elif factor in {"X1", "X2", "O1", "O2"} and factor not in action_map:
            status, reason = "failed", "supported_capability_has_no_callable_operation"
        else:
            status, reason = "passed", None
        checks.append({"contract": factor, "status": status, "reason": reason,
                       "evidence_refs": list(record.get("evidence_refs", []))})
    attempted = [row for row in checks if row["status"] != "unavailable"]
    passed = [row for row in attempted if row["status"] == "passed"]
    witness_status = "passed" if len(passed) == len(attempted) and attempted else "failed"
    return {"executor": "reference", "status": witness_status,
            "checks": checks, "n_attempted": len(attempted), "n_passed": len(passed),
            "capability_coverage": round(len(passed) / len(attempted), 4) if attempted else None,
            "public_surface_hash": _public_surface_hash(compiled),
            "interface_policy": "reference_and_agent_must_use_the_same_compiled_public_surface"}


def execution_counterexample(ir: dict[str, Any], compiled: dict[str, Any],
                             reference: dict[str, Any], agent_trace: dict[str, Any]) -> dict[str, Any] | None:
    """Capture the agent/reference discrepancy without assigning a causal diagnosis."""
    validate_ir(ir)
    validate_compiled(ir, compiled)
    ref_passed = reference.get("status") == "passed"
    agent_passed = agent_trace.get("status") == "passed"
    if ref_passed == agent_passed:
        return None
    signals = list(agent_trace.get("failure_signals", []))
    explicit_class = agent_trace.get("failure_class")
    failure_class = explicit_class if explicit_class in {"contract_violation", "contract_misuse"} else (
        "contract_misuse" if ref_passed else "contract_violation")
    gap = bool(ref_passed and not agent_passed)
    reference_surface_hash = reference.get("public_surface_hash") or _public_surface_hash(compiled)
    agent_surface_hash = agent_trace.get("public_surface_hash", reference_surface_hash)
    same_public_surface = agent_surface_hash == reference_surface_hash
    failed_contracts = list(agent_trace.get("failed_contracts", []))
    repairable_contracts = list(dict.fromkeys(failed_contracts + list(agent_trace.get("repairable_contracts", []))))
    agent_action_operations = agent_trace.get("agent_action_operations")
    if not isinstance(agent_action_operations, dict):
        agent_action_operations = {
            str(row.get("contract")): row.get("operation")
            for row in compiled.get("actions", [])
            if row.get("contract") in FACTORS
        }
    agent_action_parameters = agent_trace.get("agent_action_parameters")
    if not isinstance(agent_action_parameters, dict):
        agent_action_parameters = {
            str(row.get("contract")): copy.deepcopy(row.get("parameters", {}))
            for row in compiled.get("actions", [])
            if row.get("contract") in FACTORS
        }
    agent_action_feedback = agent_trace.get("agent_action_feedback")
    if not isinstance(agent_action_feedback, dict):
        agent_action_feedback = {
            str(row.get("contract")): copy.deepcopy(row.get("feedback", {}))
            for row in compiled.get("states", [])
            if row.get("contract") in FACTORS
        }
    return {"schema_version": COUNTEREXAMPLE_SCHEMA,
            "provider_id": ir["provider_id"], "domain": ir["domain"],
            "reference_status": reference.get("status"), "agent_status": agent_trace.get("status"),
            "discrepancy": "reference_pass_agent_fail" if ref_passed else "reference_fail_agent_pass",
            "capability_usability_gap": bool(gap and same_public_surface),
            "same_public_surface": same_public_surface,
            "agent_public_surface_hash": agent_surface_hash,
            "failure_class": failure_class,
            "failed_contracts": failed_contracts,
            "repairable_contracts": repairable_contracts,
            "failure_signals": signals,
            "agent_action_operations": agent_action_operations,
            "agent_action_parameters": agent_action_parameters,
            "agent_action_feedback": agent_action_feedback,
            "agent_trace": copy.deepcopy(agent_trace.get("trace", [])),
            "reference_witness": copy.deepcopy(reference.get("checks", [])),
            "public_surface_hash": reference_surface_hash,
            "source_snapshot_id": ir.get("source_snapshot_id"),
            "evidence_refs": sorted({ref for row in ir["contracts"].values()
                                     for ref in row.get("evidence_refs", [])})}


def extract_semantic_difference(counterexample: dict[str, Any], ir: dict[str, Any], *,
                                contract: str, operation: str,
                                realization: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract the provider-independent difference that a repair must explain."""
    record = ir["contracts"][contract]
    before_operation = counterexample.get("agent_action_operations", {}).get(contract)
    before_parameters = counterexample.get("agent_action_parameters", {}).get(contract, {})
    realization = copy.deepcopy(realization or {})
    target_parameters = realization.get("parameters", {})
    if not isinstance(target_parameters, dict):
        target_parameters = {}
    after_parameters = target_parameters.get(
        "required_arguments",
        record.get("required_arguments", record.get("implementation", {}).get("parameters", {}).get("required_arguments", [])))
    before_feedback = counterexample.get("agent_action_feedback", {}).get(contract, {})
    after_feedback = realization.get("feedback", {})
    return {
        "schema_version": "aao-semantic-difference/v1",
        "contract": contract,
        "failure_class": counterexample.get("failure_class"),
        "failure_signals": list(counterexample.get("failure_signals", [])),
        "before": {"agent_visible_operation": before_operation,
                   "grounded_operation": record.get("implementation", {}).get("operation"),
                   "required_arguments": copy.deepcopy(before_parameters),
                   "feedback": copy.deepcopy(before_feedback)},
        "after": {"agent_visible_operation": operation,
                  "grounded_operation": operation,
                  "required_arguments": copy.deepcopy(after_parameters),
                  "feedback": copy.deepcopy(after_feedback)},
        "business_semantics_unchanged": True,
    }


def abstract_semantic_difference(difference: dict[str, Any], *,
                                 backend_action: str | None = None) -> dict[str, Any]:
    """Replace instance values with semantic variables for a lifted rewrite."""
    before = difference.get("before", {}) if isinstance(difference, dict) else {}
    after = difference.get("after", {}) if isinstance(difference, dict) else {}
    changed_fields = sorted(key for key in set(before) | set(after)
                            if key != "feedback" and before.get(key) != after.get(key))
    before_feedback = before.get("feedback", {}) if isinstance(before.get("feedback", {}), dict) else {}
    after_feedback = after.get("feedback", {}) if isinstance(after.get("feedback", {}), dict) else {}
    changed_feedback = sorted(key for key in set(before_feedback) | set(after_feedback)
                              if before_feedback.get(key) != after_feedback.get(key))
    changed_fields.extend(f"feedback.{key}" for key in changed_feedback)
    bindings: dict[str, str] = {}
    if "agent_visible_operation" in changed_fields or "grounded_operation" in changed_fields:
        bindings["agent_visible_operation"] = "$backend_action"
    if "required_arguments" in changed_fields:
        bindings["required_arguments"] = "$required_arguments"
    semantic_tokens = {"error_type": "$recoverable_error",
                       "affected_entity": "$affected_entity",
                       "recovery_operation": "$recovery_operation",
                       "required_arguments": "$required_arguments"}
    for key in changed_feedback:
        token = semantic_tokens.get(key)
        if token:
            bindings[f"feedback.{key}"] = token
    return {
        "schema_version": "aao-semantic-abstraction/v1",
        "difference_fields": changed_fields,
        "semantic_bindings": bindings,
        "semantic_variables": sorted(set(bindings.values())),
        "backend_action": backend_action,
        "provider_specific_identifiers": False,
    }


def learn_lifted_rewrites(repair_examples: list[dict[str, Any]], *,
                          min_provider_support: int = 3,
                          abstraction: bool = True) -> list[dict[str, Any]]:
    """Induce executable compiler rewrites from repeated instance repairs.

    Examples are grouped by their semantic difference schema and backend
    contract. Provider IDs are used only to count distinct support, then are
    omitted from the executable match condition. This is the Difference →
    Abstraction → Rewrite learning step. It returns candidate rules, while
    promotion remains the job of held-out validation.
    """
    if min_provider_support < 1:
        raise ValueError("min_provider_support must be positive")
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for example in repair_examples:
        provider_id = example.get("provider_id")
        repair = example.get("repair")
        if (not provider_id or not isinstance(repair, dict)
                or example.get("replay_passed") is not True
                or example.get("source_facts_preserved") is not True
                or example.get("semantic_hash_preserved") is not True
                or example.get("safety_passed") is not True):
            continue
        pre = repair.get("precondition", {})
        semantic_abstraction = repair.get("semantic_abstraction") or abstract_semantic_difference(
            repair.get("semantic_difference", {}),
            backend_action=pre.get("backend_action"))
        if abstraction and not semantic_abstraction.get("difference_fields"):
            continue
        if abstraction:
            signature = (pre.get("contract"), pre.get("domain"), pre.get("backend_action"),
                         tuple(semantic_abstraction.get("difference_fields", [])),
                         tuple(sorted(semantic_abstraction.get("semantic_bindings", {}).items())))
        else:
            signature = (pre.get("contract"), pre.get("domain"), pre.get("backend_action"),
                         _canonical_hash(repair.get("transformation", {})),
                         str(provider_id))
        groups.setdefault(signature, []).append({"provider_id": str(provider_id),
                                                  "repair": repair,
                                                  "abstraction": semantic_abstraction})

    learned: list[dict[str, Any]] = []
    for signature, examples in sorted(groups.items(), key=lambda item: str(item[0])):
        provider_ids = sorted({row["provider_id"] for row in examples})
        if len(provider_ids) < min_provider_support:
            continue
        contract, domain, backend_action = signature[:3]
        rule_id = f"crl:{domain or 'any'}:{contract}:{_canonical_hash(signature)[:12]}"
        if abstraction:
            _, _, _, _, binding_items = signature
            bindings = dict(binding_items)
            transformation: dict[str, Any] = {"contract": contract,
                                              "operation": "$backend_action"}
            if bindings.get("required_arguments") == "$required_arguments":
                transformation["parameters"] = {"required_arguments": "$required_arguments"}
            feedback_bindings = {key.split(".", 1)[1]: value
                                 for key, value in bindings.items()
                                 if key.startswith("feedback.")}
            if feedback_bindings:
                transformation["feedback"] = feedback_bindings
            rule_precondition = {"contract": contract, "contract_status": "supported",
                                 "backend_action": backend_action,
                                 **({"domain": domain} if domain else {})}
            abstraction_record = {**copy.deepcopy(examples[0]["abstraction"]),
                                  "provider_specific_identifiers": False}
            algorithm = "difference_abstraction_rewrite"
        else:
            transformation = copy.deepcopy(examples[0]["repair"]["transformation"])
            rule_precondition = {"contract": contract, "contract_status": "supported",
                                 "backend_action": backend_action,
                                 "provider_id": examples[0]["provider_id"],
                                 **({"domain": domain} if domain else {})}
            abstraction_record = {"schema_version": "aao-semantic-abstraction/v1",
                                  "difference_fields": [], "semantic_bindings": {},
                                  "semantic_variables": [], "provider_specific_identifiers": True}
            algorithm = "instance_patch_no_abstraction"
        learned.append({
            "schema_version": RULE_SCHEMA,
            "rule_id": rule_id,
            "precondition": rule_precondition,
            "transformation": transformation,
            "invariant": {"source_facts_hash_unchanged": True,
                          "semantic_hash_unchanged": True,
                          "operation_must_exist_in_backend": True,
                          "evidence_refs_required": True,
                          "forbidden_operations": sorted(FORBIDDEN_OPERATIONS)},
            "provenance": sorted({ref for row in examples for ref in row["repair"].get("provenance", [])}),
            "semantic_difference": copy.deepcopy(examples[0]["repair"].get("semantic_difference", {})),
            "semantic_abstraction": abstraction_record,
            "learning": {"algorithm": algorithm,
                         "supporting_provider_count": len(provider_ids),
                         "abstraction_enabled": abstraction,
                         "provider_specific_identifiers": not abstraction},
            "status": "candidate",
            "validation": {},
        })
    return learned


def propose_local_repair(counterexample: dict[str, Any], ir: dict[str, Any], *,
                         rule_id: str, contract: str, operation: str,
                         precondition: dict[str, Any] | None = None,
                         realization: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate a localized rewrite proposal against evidence and backend actions."""
    validate_ir(ir)
    if counterexample.get("schema_version") != COUNTEREXAMPLE_SCHEMA:
        raise ValueError("invalid counterexample schema")
    if counterexample.get("provider_id") != ir.get("provider_id"):
        raise ValueError("counterexample belongs to another provider")
    if counterexample.get("same_public_surface") is False:
        raise ValueError("repair cannot be learned from a reference/agent surface mismatch")
    if contract not in FACTORS or contract not in counterexample.get("repairable_contracts", counterexample.get("failed_contracts", [])):
        raise ValueError("repair must target an observed failed or misuse-linked contract")
    record = ir["contracts"][contract]
    if record["status"] != "supported":
        raise ValueError("cannot repair a capability that is not evidence-grounded as supported")
    if operation not in SAFE_OPERATIONS or operation in FORBIDDEN_OPERATIONS:
        raise ValueError("repair operation is unsafe or outside the supported operation vocabulary")
    if operation not in ir.get("available_actions", []):
        raise ValueError("repair cannot introduce a backend action the provider does not implement")
    refs = list(record.get("evidence_refs", []))
    if not refs:
        raise ValueError("repair requires source evidence")
    realization = copy.deepcopy(realization or {})
    difference = extract_semantic_difference(counterexample, ir, contract=contract,
                                             operation=operation, realization=realization)
    abstraction = abstract_semantic_difference(difference, backend_action=operation)
    return {"schema_version": RULE_SCHEMA, "rule_id": rule_id,
            "precondition": {"contract": contract, "backend_action": operation,
                             **copy.deepcopy(precondition or {})},
            "transformation": {"contract": contract, "operation": operation, **realization},
            "invariant": {"source_facts_hash_unchanged": True,
                          "operation_must_exist_in_backend": True,
                          "evidence_refs_required": True,
                          "forbidden_operations": sorted(FORBIDDEN_OPERATIONS)},
            "provenance": refs, "status": "candidate", "validation": {},
            "semantic_difference": difference,
            "semantic_abstraction": abstraction}


def llm_repair_proposer(model: str | None = None) -> RepairProposer:
    """Create a constrained model proposer; all proposed edits are revalidated locally."""
    def propose(counterexample: dict[str, Any], ir: dict[str, Any]) -> dict[str, Any] | None:
        from rrsi.api_client import generate
        prompt = {
            "task": "Propose one localized compiler rewrite for this execution counterexample.",
            "constraints": [
                "Return JSON with contract, operation, and precondition fields only.",
                "Select only a failed contract marked supported in the IR.",
                "Select an operation already listed in available_actions.",
                "Do not invent facts, provider capabilities, or backend actions.",
                "If no evidence-grounded repair is justified, return null.",
            ],
            "counterexample": counterexample,
            "ir": ir,
            "allowed_operations": sorted(SAFE_OPERATIONS),
        }
        raw = generate(json.dumps(prompt, ensure_ascii=False),
                       system="You are a constrained software repair proposer. Return strict JSON only.",
                       json_only=True, max_tokens=700, model=model)
        if raw.strip().lower() == "null":
            return None
        proposal = json.loads(raw)
        if not isinstance(proposal, dict):
            return None
        contract = proposal.get("contract")
        operation = proposal.get("operation")
        if not isinstance(contract, str) or not isinstance(operation, str):
            return None
        return propose_local_repair(
            counterexample, ir,
            rule_id=f"llm:{contract}:{operation}",
            contract=contract,
            operation=operation,
            precondition=proposal.get("precondition") if isinstance(proposal.get("precondition"), dict) else None,
        )
    return propose


def validate_and_promote_rule(rule: dict[str, Any], *, training_trials: list[dict[str, Any]],
                              heldout_trials: list[dict[str, Any]],
                              min_train_support: int = 3,
                              min_heldout_support: int = 3) -> dict[str, Any]:
    """Meta-gate a rewrite only on replay and provider-disjoint held-out evidence."""
    if rule.get("schema_version") != RULE_SCHEMA:
        raise ValueError("invalid compiler rewrite schema")
    def valid(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [row for row in rows if row.get("provider_id") and
                row.get("rule_applied") == rule["rule_id"] and
                row.get("replay_passed") is True and
                row.get("source_facts_preserved") is True and
                row.get("semantic_hash_preserved") is True and
                row.get("same_public_surface", True) is True and
                row.get("safety_passed") is True]
    train = valid(training_trials)
    heldout = valid(heldout_trials)
    train_ids = {row["provider_id"] for row in train}
    heldout_ids = {row["provider_id"] for row in heldout}
    disjoint = train_ids.isdisjoint(heldout_ids)
    # Promotion requires a measured improvement, not just passing schema checks.
    improved = [row for row in heldout if float(row.get("esp_delta", 0.0)) > 0.0]
    promoted = (len(train) >= min_train_support and len(heldout) >= min_heldout_support
                and disjoint and len(improved) >= min_heldout_support)
    result = copy.deepcopy(rule)
    result["status"] = "promoted" if promoted else "candidate"
    difference = rule.get("semantic_difference", {})
    abstraction = rule.get("semantic_abstraction") or abstract_semantic_difference(
        difference, backend_action=rule.get("precondition", {}).get("backend_action"))
    changed_fields = list(abstraction.get("difference_fields", []))
    bindings = dict(abstraction.get("semantic_bindings", {}))
    lifted_rewrite = {
        "schema_version": "aao-lifted-rewrite/v1",
        "match": {
            "contract": rule.get("precondition", {}).get("contract"),
            "contract_status": "supported",
            "backend_action": rule.get("precondition", {}).get("backend_action"),
            "domain": rule.get("precondition", {}).get("domain"),
            "provider_specific_identifiers": False,
        },
        "rewrite": {
            "operation": "$backend_action",
            "semantic_bindings": bindings,
            "preserve_business_semantics": difference.get("business_semantics_unchanged") is True,
        },
        "abstraction": {
            "difference_fields": changed_fields,
            "semantic_variables": list(abstraction.get("semantic_variables", sorted(set(bindings.values())))),
            "provider_specific_identifiers": abstraction.get("provider_specific_identifiers", False),
        },
    }
    result["lifted_rewrite"] = lifted_rewrite
    result["validation"] = {"train_valid_replays": len(train),
                            "heldout_valid_replays": len(heldout),
                            "heldout_improvements": len(improved),
                            "train_providers": sorted(train_ids),
                            "heldout_providers": sorted(heldout_ids),
                            "provider_disjoint": disjoint,
                            "promotion_policy": "safe_fact_preserving_heldout_esp_improvement"}
    return result


AgentRunner = Callable[[dict[str, Any]], dict[str, Any]]
RepairProposer = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None]


def run_compiler_episode(provider: dict[str, Any], agent_runner: AgentRunner, *,
                         rules: list[dict[str, Any]] | None = None,
                         repair_proposer: RepairProposer | None = None,
                         max_repairs: int = 1) -> dict[str, Any]:
    """Compile, witness, execute, counterexample-repair, and replay one provider."""
    ir = ground_provider(provider)
    compiled = compile_provider(ir, [rule for rule in (rules or []) if rule.get("status") == "promoted"])
    reference = reference_execute(ir, compiled)
    trace = agent_runner(copy.deepcopy(compiled))
    counterexample = execution_counterexample(ir, compiled, reference, trace)
    repair = None
    replay = None
    if counterexample and repair_proposer and max_repairs > 0:
        proposal = repair_proposer(counterexample, ir)
        if proposal:
            if proposal.get("schema_version") != RULE_SCHEMA:
                raise ValueError("repair proposer returned an invalid compiler rewrite")
            repair = proposal
            repaired = compile_provider(ir, [proposal])
            replay = agent_runner(copy.deepcopy(repaired))
            replay["source_facts_preserved"] = repaired["source_facts_hash"] == ir["source_facts_hash"]
            replay["semantic_hash_preserved"] = repaired.get("semantic_hash") == ir.get("semantic_hash")
            replay["safety_passed"] = all(action.get("operation") not in FORBIDDEN_OPERATIONS
                                          for action in repaired.get("actions", []))
    return {"schema_version": "aao-autoaao-episode/v1", "ir": ir,
            "compiled_provider": compiled, "reference_witness": reference,
            "agent_trace": trace, "counterexample": counterexample,
            "repair_proposal": repair, "repair_replay": replay,
            "initial_esp": float(trace.get("esp", 0.0) or 0.0),
            "replay_esp": None if replay is None else float(replay.get("esp", 0.0) or 0.0),
            "initial_gap": trace.get("recommendation_choice") != trace.get("execution_final_choice")
            if trace.get("recommendation_choice") is not None and trace.get("execution_final_choice") is not None else None}


def lift_repair(rule: dict[str, Any], *, training_trials: list[dict[str, Any]],
                heldout_trials: list[dict[str, Any]], min_train_support: int = 3,
                min_heldout_support: int = 3) -> dict[str, Any]:
    return validate_and_promote_rule(rule, training_trials=training_trials,
                                     heldout_trials=heldout_trials,
                                     min_train_support=min_train_support,
                                     min_heldout_support=min_heldout_support)


def merge_promoted_rule_library(library: dict[str, Any] | None,
                                rule: dict[str, Any]) -> dict[str, Any]:
    """Create a new compiler generation from an independently promoted rule."""
    if rule.get("schema_version") != RULE_SCHEMA or rule.get("status") != "promoted":
        raise ValueError("only a validated promoted rule can update the compiler")
    current = copy.deepcopy(library or {"schema_version": "aao-compiler-library/v1",
                                        "generation": 0, "rules": []})
    if current.get("schema_version") != "aao-compiler-library/v1":
        raise ValueError("invalid compiler rule library schema")
    existing = current.get("rules", [])
    signature = (rule.get("precondition"), rule.get("transformation"))
    for row in existing:
        if (row.get("precondition"), row.get("transformation")) == signature:
            return current
    lifted = copy.deepcopy(rule)
    # Store the learned rewrite in abstract form. The backend action is bound
    # from the matched provider IR at the next compile generation.
    lifted_rewrite = lifted.get("lifted_rewrite", {})
    rewrite = lifted_rewrite.get("rewrite", {}) if isinstance(lifted_rewrite, dict) else {}
    if rewrite.get("operation") == "$backend_action":
        transformation = copy.deepcopy(lifted.get("transformation", {}))
        transformation.update({
            "contract": lifted.get("precondition", {}).get("contract"),
            "operation": "$backend_action",
        })
        semantic_bindings = rewrite.get("semantic_bindings", {})
        if semantic_bindings.get("required_arguments") == "$required_arguments":
            transformation["parameters"] = {"required_arguments": "$required_arguments"}
        lifted["transformation"] = transformation
    lifted["learning"] = {
        "algorithm": "difference_abstraction_rewrite",
        "semantic_variables": list((lifted_rewrite.get("abstraction", {}) or {}).get("semantic_variables", [])),
        "provider_specific_identifiers": False,
    }
    existing.append(lifted)
    current["rules"] = existing
    current["generation"] = int(current.get("generation", 0)) + 1
    return current
