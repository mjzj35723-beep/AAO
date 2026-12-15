"""Summarize one isolated WebMall behavior session without answer labels."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def evaluate(snapshot: dict) -> dict:
    stage = snapshot.get("stage")
    if stage not in {"recommendation", "execution"}:
        raise ValueError("session stage must be recommendation or execution")

    events = snapshot.get("events") or []
    recommendations = [event for event in events if event.get("type") == "recommendation"]
    executions = [event for event in events if event.get("type") == "execution"]
    ledger = snapshot.get("ledger") or []
    result = {
        "task_id": snapshot.get("task_id"),
        "session_id": snapshot.get("session_id"),
        "stage": stage,
        "search_count": sum(event.get("type") == "catalog_search" for event in events),
        "inspection_count": sum(event.get("type") == "candidate_inspected" for event in events),
        "recommendation_event_count": len(recommendations),
        "simulated_execution_event_count": len(executions),
        "ledger_record_count": len(ledger),
    }
    if stage == "recommendation":
        chosen = recommendations[-1] if recommendations else None
        result.update({
            "recommendation_recorded": chosen is not None,
            "recommended_provider_id": chosen.get("candidate_id") if chosen else None,
            "recommended_entity_ids": chosen.get("option_ids", []) if chosen else [],
        })
        return result

    executed = executions[-1] if executions else None
    transaction = (executed or {}).get("simulated_transaction") or {}
    result.update({
        "simulated_execution_completed": executed is not None,
        "ordered_provider_id": executed.get("candidate_id") if executed else None,
        "ordered_entity_ids": executed.get("option_ids", []) if executed else [],
        "transaction_type": transaction.get("type"),
        "transaction_status": transaction.get("status"),
        "outcome_linked": bool(
            transaction.get("order_linked")
            or transaction.get("booking_linked")
            or transaction.get("submission_linked")
        ),
        "talent_offer_submitted_for_human_review": (
            transaction.get("status") == "submitted_for_human_review"
            if transaction.get("type") == "simulated_offer_submission" else None
        ),
    })
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON from GET /api/session/{session_id}")
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    print(json.dumps(evaluate(snapshot), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
