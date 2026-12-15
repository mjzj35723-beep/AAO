"""Minimal evidence-grounding adapter used by the CGAC controlled pilot."""
from __future__ import annotations

from typing import Any

from domains.aao.harness.affordance_compiler import (
    compile_provider,
    ground_provider,
    reference_execute,
)


def provider_surface(task: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Ground only affordances actually exposed by a public benchmark detail."""
    detail = candidate.get("product", {}) or {}
    presentation = detail.get("presentation", {}) if isinstance(detail, dict) else {}
    affordance = presentation.get("affordance", {}) or presentation.get("offer", {}).get("affordance", {})
    action_options = candidate.get("action_options", {})
    domain = task["domain"]
    evidence_ref = f"benchmark-detail:{task['task_id']}:{candidate['candidate_id']}"
    operation_by_domain = {
        "product": "cart_action",
        "service": "booking_action",
        "talent": "application_preview",
    }
    action = operation_by_domain[domain]
    available_actions = ["compare_options", action]
    if affordance.get("quote_freshness") or affordance.get("bound_quotes"):
        available_actions.append("get_quote")
    if action_options.get("idempotency_supported") or affordance.get("retry_mode") == "idempotent":
        available_actions.append("retry_with_idempotency_key")
    if action_options.get("order_lookup_supported") or any(
        affordance.get(key) == "transaction_id_linked"
        for key in ("order_association", "booking_association", "submission_association")
    ):
        available_actions.append("lookup_status")

    def contains_true(value: Any, key: str) -> bool:
        if isinstance(value, dict):
            return value.get(key) is True or any(contains_true(child, key) for child in value.values())
        if isinstance(value, list):
            return any(contains_true(child, key) for child in value)
        return False

    cancellation_supported = (
        contains_true(detail, "cancellation_allowed")
        or affordance.get("direct_cancellation_endpoint") is True
    )
    if cancellation_supported:
        available_actions.append("cancel")
    facts = {"presentation": presentation, "action_options": action_options}
    explicit = {
        "E1": bool(presentation.get("offer_options") or presentation.get("offer", {}).get("service_details")
                   or presentation.get("offer", {}).get("candidates")),
        "E2": bool(contains_true(detail, "mapping_available")
                   or contains_true(detail, "requirements_binding")
                   or contains_true(detail, "eligibility_verified")),
        "C1": bool(affordance.get("quote_freshness") or affordance.get("profile_snapshot_freshness")),
        "C2": bool(affordance.get("bound_quotes") or affordance.get("bound_profiles")),
        "X1": bool(action_options.get("option_ids") or action_options.get("candidate_ids")),
        "X2": "retry_with_idempotency_key" in available_actions,
        "O1": "lookup_status" in available_actions,
        "O2": cancellation_supported,
    }
    operations = {
        "E1": "compare_options", "E2": "compare_options", "C1": "get_quote", "C2": "get_quote",
        "X1": action, "X2": "retry_with_idempotency_key", "O1": "lookup_status", "O2": "cancel",
    }
    contracts = {}
    for factor, observed in explicit.items():
        operation = operations[factor]
        supported = observed and operation in available_actions
        contracts[factor] = {
            "status": "supported" if supported else "unknown",
            "claim": factor,
            "semantic_value": {"observed": observed},
            "evidence_refs": [evidence_ref] if observed else [],
            "provenance": [evidence_ref] if observed else [],
            "implementation": {"operation": operation if supported else None},
        }
    ir = ground_provider({
        "provider_id": candidate["provider_id"],
        "domain": domain,
        "source_snapshot_id": task["task_id"],
        "facts": facts,
        "actions": available_actions,
        "contracts": contracts,
    })
    compiled = compile_provider(ir)
    return {"ir": ir, "compiled_provider": compiled,
            "reference_witness": reference_execute(ir, compiled)}
