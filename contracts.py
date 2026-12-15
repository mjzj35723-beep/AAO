"""Frozen JSON contracts shared by the editable AAO harness modules."""
from __future__ import annotations

from typing import Any

CONTRACT_VERSION = "aao-harness/v1"
STATUSES = {"ok", "partial", "blocked", "error", "not_observed"}


def envelope(status: str, payload: dict[str, Any], evidence_refs: list[str] | None = None) -> dict:
    if status not in STATUSES:
        raise ValueError(f"invalid status: {status}")
    return {"contract_version": CONTRACT_VERSION, "status": status,
            "evidence_refs": list(evidence_refs or []), "payload": payload}


def validate(value: Any, required: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or value.get("contract_version") != CONTRACT_VERSION:
        raise ValueError("missing or incompatible contract_version")
    if value.get("status") not in STATUSES:
        raise ValueError("missing or invalid status")
    refs = value.get("evidence_refs")
    if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
        raise ValueError("evidence_refs must be a list of strings")
    payload = value.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    missing = (required or set()) - payload.keys()
    if missing:
        raise ValueError("missing payload fields: " + ", ".join(sorted(missing)))
    return value
