"""Typed affordance cards used by AutoAAO.

The card is deliberately small and evidence-first. A missing value is represented
as ``unknown`` and is never silently converted into a negative fact.
"""
from __future__ import annotations

from typing import Any

from .contracts import envelope

GROUPS = ("G", "E", "C", "X", "O")
FIELD_GROUPS = {
    "entity_identity": "G", "comparison_facts": "G", "task_summary": "G", "evidence_citations": "G",
    "sku": "E", "service_option": "E", "candidate_id": "E", "availability": "E",
    "constraint_mapping": "E", "direct_action": "E",
    "current_quote": "C", "option_bound_price": "C", "validity_window": "C",
    "eligibility": "C", "cancellation_terms": "C",
    "cart_action": "X", "booking_action": "X", "application_preview": "X",
    "idempotency": "X", "retry_safe_transition": "X", "duplicate_prevention": "X",
    "transaction_id": "O", "status_lookup": "O", "receipt_linkage": "O",
    "cancellation_recovery": "O", "recovery_path": "O",
}
STATUSES = {"observed", "unknown"}


def make_field(value: Any = None, *, provenance: list[str] | None = None,
               confidence: float | None = None, evidence_refs: list[str] | None = None,
               status: str | None = None) -> dict[str, Any]:
    if status is None:
        status = "unknown" if value is None else "observed"
    if status not in STATUSES:
        raise ValueError(f"invalid affordance status: {status}")
    if status == "unknown":
        value = None
    if confidence is not None and not 0 <= float(confidence) <= 1:
        raise ValueError("confidence must be in [0, 1]")
    return {"value": value, "status": status,
            "provenance": list(provenance or []),
            "confidence": None if confidence is None else float(confidence),
            "evidence_refs": list(evidence_refs or [])}


def build_card(task_id: str, category: str, fields: dict[str, Any], *,
               source_snapshot_id: str | None = None) -> dict[str, Any]:
    normalized: dict[str, dict[str, Any]] = {}
    for name, raw in fields.items():
        group = FIELD_GROUPS.get(name)
        if not group:
            raise ValueError(f"unknown affordance field: {name}")
        normalized[name] = raw if isinstance(raw, dict) and "status" in raw else make_field(raw)
    card = {"schema_version": "aao-affordance/v1", "task_id": task_id,
            "category": category, "source_snapshot_id": source_snapshot_id,
            "groups": {group: {} for group in GROUPS}, "fields": normalized}
    for name, value in normalized.items():
        card["groups"][FIELD_GROUPS[name]][name] = value
    validate(card)
    return card


def validate(card: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(card, dict) or card.get("schema_version") != "aao-affordance/v1":
        raise ValueError("missing or incompatible affordance schema")
    if not isinstance(card.get("fields"), dict):
        raise ValueError("affordance fields must be an object")
    for name, value in card["fields"].items():
        if name not in FIELD_GROUPS:
            raise ValueError(f"unknown affordance field: {name}")
        if not isinstance(value, dict) or value.get("status") not in STATUSES:
            raise ValueError(f"invalid affordance field: {name}")
        for key in ("provenance", "evidence_refs"):
            if not isinstance(value.get(key, []), list) or not all(isinstance(x, str) for x in value[key]):
                raise ValueError(f"{name}.{key} must be a list of strings")
        if value["status"] == "unknown" and value.get("value") is not None:
            raise ValueError(f"unknown field {name} cannot carry a value")
    return card


def known(card: dict[str, Any], field_name: str) -> bool:
    value = validate(card).get("fields", {}).get(field_name)
    return bool(value and value.get("status") == "observed" and value.get("value") is not None)


def evidence_refs(card: dict[str, Any], field_names: list[str] | None = None) -> list[str]:
    validate(card)
    names = field_names or list(card["fields"])
    refs: list[str] = []
    for name in names:
        field = card["fields"].get(name, {})
        refs.extend(field.get("evidence_refs", []))
        refs.extend(field.get("provenance", []))
    return list(dict.fromkeys(refs))


def summarize(card: dict[str, Any]) -> dict[str, Any]:
    validate(card)
    fields = card["fields"]
    return {"task_id": card.get("task_id"), "category": card.get("category"),
            "known_fields": sorted(name for name in fields if known(card, name)),
            "unknown_fields": sorted(name for name in fields if not known(card, name)),
            "group_coverage": {group: sum(known(card, n) for n, g in FIELD_GROUPS.items() if g == group)
                               for group in GROUPS}}


def card_envelope(card: dict[str, Any]) -> dict[str, Any]:
    validate(card)
    return envelope("ok", {"card": card, "summary": summarize(card)}, evidence_refs(card))
