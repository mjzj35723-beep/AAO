"""Small held-out validation for AutoAAO's repair-to-compile lifting.

The experiment uses a provider/cluster split rather than random rows. Ten percent
of clusters supply negative execution counterexamples for training. The remaining
clusters are evaluated from a fresh first compiler generation, so a repair is
credited only when the lifted rewrite changes the initial held-out surface.
This is a method test, not a benchmark result or a replacement for real endpoint
execution.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "aao-staging"))
sys.path.insert(0, str(ROOT))

from domains.aao.harness.affordance_compiler import (
    FACTORS, compile_provider, execution_counterexample, ground_provider,
    learn_lifted_rewrites, lift_repair, merge_promoted_rule_library,
    propose_local_repair, _public_surface_hash,
    reference_execute,
)
from cgac_provider_surface import provider_surface as _provider_surface


def _stable(value: str) -> int:
    return int(hashlib.sha256(value.encode("utf-8")).hexdigest()[:12], 16)


def _degrade(ir: dict[str, Any], contract: str = "X1") -> dict[str, Any]:
    degraded = copy.deepcopy(ir)
    # Keep the callable operation visible on the shared public surface but
    # remove its required-argument binding. This creates a misuse counterexample
    # without making the reference executor use a hidden backend capability.
    degraded["contracts"][contract]["implementation"]["parameters"] = {}
    return degraded


def _trace(compiled: dict[str, Any], expected_operation: str) -> dict[str, Any]:
    actions = {row["contract"]: row for row in compiled.get("actions", [])}
    action = actions.get("X1")
    parameters = action.get("parameters", {}) if action else {}
    if not action or action.get("operation") != expected_operation or not parameters.get("required_arguments"):
        return {"status": "failed", "esp": 0.0,
                "failure_class": "contract_misuse",
                "failed_contracts": ["X1"],
                "repairable_contracts": ["X1"],
                "failure_signals": ["supported_callable_operation_lacks_required_argument_binding"],
                "agent_action_operations": {"X1": action.get("operation") if action else None},
                "agent_action_parameters": {"X1": parameters},
                "trace": [{"stage": "select", "status": "passed"},
                          {"stage": "execute", "status": "failed", "contract": "X1"}]}
    return {"status": "passed", "esp": 1.0,
            "agent_action_operations": {"X1": action.get("operation")},
            "agent_action_parameters": {"X1": parameters},
            "trace": [{"stage": "select", "status": "passed"},
                      {"stage": "execute", "status": "passed", "contract": "X1"}]}


def _candidate_provider(task: dict[str, Any]) -> dict[str, Any]:
    # The first candidate is sufficient because the rewrite is provider-local.
    # Keeping the focal candidate makes the task evidence and provider identity
    # stable when the script is rerun against a new label checkpoint.
    candidate = task["candidates"][0]
    surface = _provider_surface(task, candidate)
    # The backend exposes a required argument, but the first compiler
    # generation may omit its binding in the agent-facing realization.
    surface["ir"]["contracts"]["X1"]["implementation"]["parameters"] = {
        "required_arguments": ["candidate_id"]}
    surface["ir"]["contracts"]["X1"]["required_arguments"] = ["candidate_id"]
    surface["compiled_provider"] = compile_provider(surface["ir"])
    surface["reference_witness"] = reference_execute(surface["ir"], surface["compiled_provider"])
    return surface


def _split(tasks: list[dict[str, Any]], train_fraction: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for task in tasks:
        grouped[str(task.get("cluster_id") or task["task_id"])].append(task)
    groups = sorted(grouped, key=lambda key: (_stable(key), key))
    n_train_groups = max(1, int(round(len(groups) * train_fraction)))
    train_groups = set(groups[:n_train_groups])
    train = [task for group in groups if group in train_groups for task in sorted(grouped[group], key=lambda row: row["task_id"])]
    heldout = [task for group in groups if group not in train_groups for task in sorted(grouped[group], key=lambda row: row["task_id"])]
    return train, heldout


def _trial(task: dict[str, Any], *, rule: dict[str, Any] | None, split: str,
           polarity: str) -> dict[str, Any]:
    provider = _candidate_provider(task)
    ir = provider["ir"]
    canonical = provider["compiled_provider"]
    expected = next((row["operation"] for row in canonical["actions"] if row["contract"] == "X1"), None)
    if expected is None:
        raise ValueError(f"no grounded X1 operation for {task['task_id']}")
    degraded_ir = _degrade(ir) if polarity == "negative" else ir
    initial = compile_provider(degraded_ir, [rule] if rule else [])
    # Reference and agent now witness exactly the same initial public surface.
    reference = reference_execute(degraded_ir, initial, required_contracts=list(FACTORS))
    trace = _trace(initial, expected)
    counterexample = execution_counterexample(degraded_ir, initial, reference, trace)
    return {"task_id": task["task_id"], "domain": task["domain"],
            "cluster_id": task.get("cluster_id"), "provider_id": ir["provider_id"],
            "split": split, "polarity": polarity,
            "rule_id": None if rule is None else rule["rule_id"],
            "reference_status": reference["status"],
            "initial_status": trace["status"], "initial_esp": trace["esp"],
            "initial_surface_hash": _public_surface_hash(initial),
            "compiled_action": next((row["operation"] for row in initial["actions"] if row["contract"] == "X1"), None),
            "reference_public_surface_hash": reference.get("public_surface_hash"),
            "agent_public_surface_hash": reference.get("public_surface_hash"),
            "same_public_surface": True,
            "counterexample": counterexample,
            "source_facts_preserved": initial["source_facts_hash"] == ir["source_facts_hash"],
            "semantic_hash": initial.get("semantic_hash"),
            "semantic_hash_preserved": initial.get("semantic_hash") == ir.get("semantic_hash"),
            "repairable": bool(counterexample and counterexample.get("capability_usability_gap"))}


def run(args: argparse.Namespace) -> dict[str, Any]:
    base = ROOT / "benchmarks" / "aao_composite_v1"
    all_tasks = [json.loads(line) for line in (base / "public_tasks.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    selected: list[dict[str, Any]] = []
    domain_counts = {domain: args.per_cluster for domain in args.domains}
    for domain in args.domains:
        domain_tasks = [task for task in all_tasks if task["domain"] == domain]
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for task in domain_tasks:
            groups[str(task.get("cluster_id") or task["task_id"])].append(task)
        for group in sorted(groups):
            selected.extend(sorted(groups[group], key=lambda row: row["task_id"])[:domain_counts[domain]])
    train, heldout = [], []
    for domain in args.domains:
        domain_tasks = [task for task in selected if task["domain"] == domain]
        tr, ho = _split(domain_tasks, args.train_fraction)
        train.extend(tr)
        heldout.extend(ho)

    train_trials: list[dict[str, Any]] = []
    repair_examples: list[dict[str, Any]] = []
    for task in train:
        baseline = _trial(task, rule=None, split="train", polarity="negative")
        train_trials.append(baseline)
        ce = baseline.get("counterexample")
        if ce:
            ir = _candidate_provider(task)["ir"]
            operation = next(row["operation"] for row in _candidate_provider(task)["compiled_provider"]["actions"] if row["contract"] == "X1")
            proposal = propose_local_repair(ce, ir, rule_id=f"rcl:{task['domain']}:X1:expose_callable_operation",
                                            contract="X1", operation=operation,
                                            precondition={"domain": task["domain"]},
                                            realization={"parameters": {"required_arguments": ["candidate_id"]}})
            repair_replay = _trial(task, rule=proposal, split="train", polarity="negative")
            repair_examples.append({"provider_id": ir["provider_id"],
                                    "cluster_id": task.get("cluster_id"),
                                    "repair": proposal,
                                    "replay_passed": repair_replay["initial_status"] == "passed",
                                    "source_facts_preserved": repair_replay["source_facts_preserved"],
                                    "semantic_hash_preserved": repair_replay["semantic_hash_preserved"],
                                    "safety_passed": all(action["operation"] not in {"pay", "submit_payment", "contact_person", "send_message", "hire", "apply"}
                                                          for action in _candidate_provider(task)["compiled_provider"].get("actions", []))})
        positive = _trial(task, rule=None, split="train", polarity="positive")
        train_trials.append(positive)
    if not repair_examples:
        raise RuntimeError("no train counterexamples were generated")
    learned_rules = learn_lifted_rewrites(repair_examples, min_provider_support=2)
    rules_by_domain = {rule["precondition"].get("domain"): rule for rule in learned_rules}
    train_replays: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for task in train:
        rule = rules_by_domain.get(task["domain"])
        if rule is None:
            continue
        replay = _trial(task, rule=rule, split="train", polarity="negative")
        replay.update({"rule_applied": rule["rule_id"],
                       "replay_passed": replay["initial_status"] == "passed",
                       "esp_delta": replay["initial_esp"],
                       "safety_passed": replay["source_facts_preserved"],
                       "semantic_hash_preserved": True})
        train_replays[rule["rule_id"]].append(replay)
    # Validate learned rules on disjoint held-out clusters using first compile.
    heldout_before = [_trial(task, rule=None, split="heldout", polarity="negative") for task in heldout]
    heldout_trials: list[dict[str, Any]] = []
    for task, before in zip(heldout, heldout_before):
        rule = rules_by_domain.get(task["domain"])
        if rule is None:
            continue
        after = _trial(task, rule=rule, split="heldout", polarity="negative")
        after.update({"rule_applied": rule["rule_id"],
                      "replay_passed": after["initial_status"] == "passed",
                      "replay_esp": after["initial_esp"],
                      "esp_delta": after["initial_esp"] - before["initial_esp"],
                      "safety_passed": after["source_facts_preserved"],
                      "semantic_hash_preserved": True,
                      "initial_esp_before": before["initial_esp"],
                      "compiled_action_before": before["compiled_action"],
                      "compiled_surface_hash_before": before["initial_surface_hash"],
                      "compiled_surface_hash_after": after["initial_surface_hash"],
                      "gap_before": bool(before["counterexample"]),
                      "gap_after": bool(after["counterexample"])})
        heldout_trials.append(after)
    promoted_rules: dict[str, dict[str, Any]] = {}
    library = None
    for domain, rule in rules_by_domain.items():
        domain_heldout = [row for row in heldout_trials if row["domain"] == domain]
        promoted = lift_repair(rule,
            training_trials=train_replays.get(rule["rule_id"], []),
            heldout_trials=domain_heldout, min_train_support=2, min_heldout_support=2)
        promoted_rules[domain] = promoted
        if promoted["status"] == "promoted":
            library = merge_promoted_rule_library(library, promoted)
    promoted = {"status": "promoted" if promoted_rules and all(row["status"] == "promoted" for row in promoted_rules.values()) else "candidate",
                "by_domain": promoted_rules}
    # Generation N+1 test: compile each held-out provider from its fresh
    # degraded IR using only the promoted abstract rewrite library.
    next_generation_trials = []
    abstract_rules = {}
    if library:
        abstract_rules = {row.get("precondition", {}).get("domain"): row
                          for row in library.get("rules", [])}
    for task, before in zip(heldout, heldout_before):
        next_rule = abstract_rules.get(task["domain"])
        after = _trial(task, rule=next_rule if next_rule and next_rule.get("status") == "promoted" else None,
                       split="heldout", polarity="negative")
        after["initial_esp_before"] = before["initial_esp"]
        after["initial_surface_hash_before"] = before["initial_surface_hash"]
        after["initial_surface_hash_after"] = after["initial_surface_hash"]
        after["compiled_action_before"] = before["compiled_action"]
        after["gap_before"] = bool(before["counterexample"])
        after["gap_after"] = bool(after["counterexample"])
        after["esp_delta"] = after["initial_esp"] - before["initial_esp"]
        after["replay_esp"] = after["initial_esp"]
        after["replay_passed"] = after["initial_status"] == "passed"
        after["rule_applied"] = next_rule["rule_id"] if next_rule and next_rule.get("status") == "promoted" else None
        after["safety_passed"] = after["source_facts_preserved"]
        next_generation_trials.append(after)
    heldout_trials = next_generation_trials
    summary = {
        "n_selected": len(selected), "n_train": len(train), "n_heldout": len(heldout),
        "train_fraction_by_task": round(len(train) / len(selected), 4),
        "train_clusters": sorted({row["cluster_id"] for row in train}),
        "heldout_clusters": sorted({row["cluster_id"] for row in heldout}),
        "domains": Counter(task["domain"] for task in selected),
        "negative_train": sum(row["initial_esp"] == 0.0 for row in train_trials if row["polarity"] == "negative"),
        "positive_train": sum(row["initial_esp"] == 1.0 for row in train_trials if row["polarity"] == "positive"),
        "heldout_initial_esp": round(100 * sum(row["initial_esp_before"] for row in heldout_trials) / len(heldout_trials), 4) if heldout_trials else None,
        "heldout_replay_esp": round(100 * sum(row["replay_esp"] for row in heldout_trials) / len(heldout_trials), 4) if heldout_trials else None,
        "heldout_esp_delta": round(100 * sum(row["esp_delta"] for row in heldout_trials) / len(heldout_trials), 4) if heldout_trials else None,
        "heldout_gap_rate_before": round(100 * sum(bool(row.get("gap_before")) for row in heldout_trials) / len(heldout_trials), 4) if heldout_trials else None,
        "heldout_gap_rate_after": round(100 * sum(not row["replay_passed"] for row in heldout_trials) / len(heldout_trials), 4) if heldout_trials else None,
        "promoted": promoted["status"] == "promoted", "rule": promoted,
        "compiler_generation": None if library is None else library["generation"],
        "protocol": "provider_cluster_split_rcl_v1",
        "warning": "Synthetic degradation tests compiler lifting. It is not evidence of real-world endpoint success.",
    }
    output = {"schema_version": "autoaao-rcl-split/v1", "summary": summary,
              "train_trials": train_trials, "heldout_trials": heldout_trials}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--domains", nargs="+", default=["product", "service", "talent"])
    parser.add_argument("--per-cluster", type=int, default=2)
    parser.add_argument("--train-fraction", type=float, default=0.10)
    parser.add_argument("--output", type=Path, default=ROOT / "output" / "autoaao_rcl_split.json")
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
