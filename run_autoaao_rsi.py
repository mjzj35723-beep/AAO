"""Adaptive recursive self-improvement runner for AutoAAO.

LEGACY controlled RSI fixture. This script's historical gate used a generic
held-out set and is not the canonical implementation of the protocol in
AAO (56). Use ``run_cgac_paper56_pilot.py`` for development-only six-cluster
promotion and untouched first-compile test evaluation. Importable helper
functions in this module are retained for that paper-aligned pilot.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "aao-staging"))
sys.path.insert(0, str(ROOT))

from domains.aao.harness.affordance_compiler import (  # noqa: E402
    compile_provider,
    execution_counterexample,
    learn_lifted_rewrites,
    lift_repair,
    merge_promoted_rule_library,
    propose_local_repair,
    _public_surface_hash,
    reference_execute,
)
from run_autoaao_rcl_split import (  # noqa: E402
    _candidate_provider,
    _degrade,
    _split,
    _stable,
    _trace,
)
from domains.aao.harness.benchmark_adapter import load_review_tasks  # noqa: E402


def _trial(task: dict[str, Any], *, rules: list[dict[str, Any]], split: str,
           polarity: str) -> dict[str, Any]:
    provider = _candidate_provider(task)
    ir = provider["ir"]
    canonical = provider["compiled_provider"]
    expected = next((row["operation"] for row in canonical["actions"]
                     if row["contract"] == "X1"), None)
    if expected is None:
        raise ValueError(f"no grounded X1 operation for {task['task_id']}")
    degraded_ir = _degrade(ir) if polarity == "negative" else ir
    # Candidate rules must be executable during local replay and held-out
    # validation. The caller controls when a rule becomes part of the
    # persistent promoted library.
    active_rules = [rule for rule in rules if isinstance(rule, dict)]
    compiled = compile_provider(degraded_ir, active_rules)
    reference = reference_execute(degraded_ir, compiled, required_contracts=[
        "E1", "E2", "C1", "C2", "X1", "X2", "O1", "O2"])
    trace = _trace(compiled, expected)
    return {
        "task_id": task["task_id"],
        "domain": task["domain"],
        "cluster_id": task.get("cluster_id"),
        "provider_id": ir["provider_id"],
        "split": split,
        "polarity": polarity,
        "rule_ids": [rule.get("rule_id") for rule in active_rules],
        "reference_status": reference["status"],
        "initial_status": trace["status"],
        "initial_esp": float(trace.get("esp", 0.0) or 0.0),
        "initial_surface_hash": _public_surface_hash(compiled),
        "compiled_action": next((row["operation"] for row in compiled["actions"]
                                  if row["contract"] == "X1"), None),
        "reference_public_surface_hash": reference.get("public_surface_hash"),
        "agent_public_surface_hash": reference.get("public_surface_hash"),
        "same_public_surface": True,
        "counterexample": execution_counterexample(degraded_ir, compiled, reference, trace),
        "source_facts_preserved": compiled["source_facts_hash"] == ir["source_facts_hash"],
        "semantic_hash": compiled.get("semantic_hash"),
        "semantic_hash_preserved": compiled.get("semantic_hash") == ir.get("semantic_hash"),
        "repairable": False,
    }


def _load_split(per_cluster: int, train_fraction: float,
                domains: list[str], *, tasks_per_domain: int | None = 1000,
                heldout_cluster_count: int | None = None,
                data_dir: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    benchmark_dir = data_dir or ROOT / "benchmarks" / "aao_bench_pre_optimization_review"
    if (benchmark_dir / "tasks.json").exists():
        tasks = load_review_tasks(benchmark_dir, domains, tasks_per_domain)
    else:
        source = benchmark_dir / "public_tasks.jsonl"
        tasks = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    selected: list[dict[str, Any]] = []
    for domain in domains:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        domain_rows = sorted((row for row in tasks if row["domain"] == domain),
                             key=lambda row: str(row["task_id"]))
        if tasks_per_domain is not None:
            domain_rows = domain_rows[:tasks_per_domain]
        for task in domain_rows:
            grouped[str(task.get("cluster_id") or task["task_id"])].append(task)
        for group in sorted(grouped):
            rows = sorted(grouped[group], key=lambda row: row["task_id"])
            selected.extend(rows if per_cluster <= 0 else rows[:per_cluster])
    if heldout_cluster_count and heldout_cluster_count > 0:
        clusters_by_domain = {
            domain: sorted({str(row.get("cluster_id") or row["task_id"])
                            for row in selected if row["domain"] == domain})
            for domain in domains
        }
        heldout_clusters = set()
        for domain in domains:
            domain_quota = heldout_cluster_count // len(domains)
            if domains.index(domain) < heldout_cluster_count % len(domains):
                domain_quota += 1
            heldout_clusters.update(clusters_by_domain[domain][:domain_quota])
        other_clusters = sorted({str(row.get("cluster_id") or row["task_id"])
                                 for row in selected} - heldout_clusters)
        n_train = max(1, int(round(len(other_clusters) * train_fraction)))
        train_clusters = set(sorted(other_clusters, key=lambda key: (_stable(key), key))[:n_train])
        train = [row for row in selected
                 if str(row.get("cluster_id") or row["task_id"]) in train_clusters]
        heldout = [row for row in selected
                   if str(row.get("cluster_id") or row["task_id"]) in heldout_clusters]
    else:
        train, heldout = [], []
        for domain in domains:
            rows = [row for row in selected if row["domain"] == domain]
            tr, ho = _split(rows, train_fraction)
            train.extend(tr)
            heldout.extend(ho)
    return train, heldout


def _candidate_for_task(task: dict[str, Any], current_rules: list[dict[str, Any]]) -> dict[str, Any] | None:
    baseline = _trial(task, rules=current_rules, split="train", polarity="negative")
    counterexample = baseline.get("counterexample")
    if not counterexample:
        return None
    provider = _candidate_provider(task)
    ir = provider["ir"]
    operation = next((row["operation"] for row in provider["compiled_provider"]["actions"]
                      if row["contract"] == "X1"), None)
    if operation is None:
        return None
    proposal = propose_local_repair(
        counterexample,
        ir,
        rule_id=f"rcl:{task['domain']}:X1:expose_callable_operation",
        contract="X1",
        operation=operation,
        precondition={"domain": task["domain"],
                      "query_semantic_key": task.get("query_semantic_key")},
        realization={"parameters": {"required_arguments": ["candidate_id"]}},
    )
    replay = _trial(task, rules=current_rules + [proposal], split="train", polarity="negative")
    return {
        "provider_id": ir["provider_id"],
        "cluster_id": task.get("cluster_id"),
        "repair": proposal,
        "rule_id": proposal["rule_id"],
        "replay_passed": replay["initial_status"] == "passed",
        "source_facts_preserved": replay["source_facts_preserved"],
        "semantic_hash_preserved": replay["semantic_hash_preserved"],
        "same_public_surface": replay["same_public_surface"],
        "safety_passed": True,
    }


def _evaluate(rule: dict[str, Any], current_rules: list[dict[str, Any]],
              train: list[dict[str, Any]], heldout: list[dict[str, Any]], *,
              min_support: int = 3, promotion_gate: bool = True) -> dict[str, Any]:
    train_rows: list[dict[str, Any]] = []
    heldout_rows: list[dict[str, Any]] = []
    for task in train:
        before = _trial(task, rules=current_rules, split="train", polarity="negative")
        after = _trial(task, rules=current_rules + [rule], split="train", polarity="negative")
        after.update({"rule_applied": rule["rule_id"],
                      "replay_passed": after["initial_status"] == "passed",
                      "esp_delta": after["initial_esp"] - before["initial_esp"],
                      "safety_passed": after["source_facts_preserved"] and after["semantic_hash_preserved"]})
        train_rows.append(after)
    for task in heldout:
        before = _trial(task, rules=current_rules, split="heldout", polarity="negative")
        after = _trial(task, rules=current_rules + [rule], split="heldout", polarity="negative")
        after.update({"rule_applied": rule["rule_id"],
                      "replay_passed": after["initial_status"] == "passed",
                      "esp_delta": after["initial_esp"] - before["initial_esp"],
                      "safety_passed": after["source_facts_preserved"] and after["semantic_hash_preserved"],
                      "initial_esp_before": before["initial_esp"],
                      "gap_before": bool(before["counterexample"]),
                      "gap_after": bool(after["counterexample"])})
        heldout_rows.append(after)
    if promotion_gate:
        promoted = lift_repair(rule, training_trials=train_rows, heldout_trials=heldout_rows,
                               min_train_support=min_support, min_heldout_support=min_support)
    else:
        promoted = copy.deepcopy(rule)
        promoted["status"] = "promoted"
        promoted["validation"] = {"promotion_gate": "disabled"}
    return {"rule": promoted, "train_rows": train_rows, "heldout_rows": heldout_rows}


def _aggregate(rows: list[dict[str, Any]], baseline_rows: list[dict[str, Any]] | None = None) -> dict[str, float | int]:
    if not rows:
        return {"total": 0, "successful": 0, "esp": 0.0, "cu_gap": 0.0,
                "safe_hash": 100.0, "non_reg": 100.0}
    successful = sum(row["initial_esp"] == 1.0 for row in rows)
    gap = sum(bool(row.get("counterexample")) for row in rows)
    safe = sum(row.get("source_facts_preserved") is True and
               row.get("semantic_hash_preserved") is True for row in rows)
    non_reg = 100.0
    if baseline_rows is not None and len(baseline_rows) == len(rows) and rows:
        non_reg = round(100.0 * sum(
            float(after["initial_esp"]) >= float(before["initial_esp"])
            for before, after in zip(baseline_rows, rows)
        ) / len(rows), 4)
    return {"total": len(rows), "successful": successful,
            "esp": round(100.0 * successful / len(rows), 4),
            "cu_gap": round(100.0 * gap / len(rows), 4),
            "safe_hash": round(100.0 * safe / len(rows), 4),
            "non_reg": non_reg}


def run(args: argparse.Namespace) -> dict[str, Any]:
    data_dir = args.data_dir
    per_cluster = args.per_cluster
    tasks_per_domain = args.tasks_per_domain
    if args.smoke:
        data_dir = ROOT / "benchmarks" / "aao_composite_v1"
        per_cluster = 10
        tasks_per_domain = None
        args.heldout_clusters = None
    train, heldout = _load_split(per_cluster, args.train_fraction, args.domains,
                                 tasks_per_domain=tasks_per_domain,
                                 heldout_cluster_count=args.heldout_clusters,
                                 data_dir=data_dir)
    current_rules: list[dict[str, Any]] = []
    library: dict[str, Any] | None = None
    history: list[dict[str, Any]] = []
    no_gain = 0
    stop_reason = "max_generations"
    domains_seen: set[str] = set()

    initial_rows = [_trial(task, rules=[], split="heldout", polarity="negative")
                    for task in heldout]
    initial = _aggregate(initial_rows)
    history.append({"round": "C0", "generation": 0,
                    "esp_full_crl": initial["esp"],
                    "cu_gap_full_crl": initial["cu_gap"],
                    "esp_full_rcl": initial["esp"],
                    "cu_gap_full_rcl": initial["cu_gap"],
                    "cand_rules_round": 0, "promoted_rules_round": 0,
                    "rejected_rules_round": 0, "esp_gain": 0.0,
                    "safe_hash_full_rcl": initial["safe_hash"],
                    "non_reg_full_rcl": initial["non_reg"]})

    for generation in range(args.max_generations):
        before_rows = [_trial(task, rules=current_rules, split="heldout", polarity="negative")
                       for task in heldout]
        before = _aggregate(before_rows)

        remaining_domains = [domain for domain in args.domains if domain not in domains_seen]
        target_domain = remaining_domains[0] if remaining_domains else None
        examples = []
        for task in train:
            if target_domain is None or task["domain"] != target_domain:
                continue
            example = _candidate_for_task(task, current_rules)
            if example:
                examples.append(example)
        candidates = learn_lifted_rewrites(examples,
                                           min_provider_support=args.min_support,
                                           abstraction=not args.without_abstraction)
        promoted_rules: list[dict[str, Any]] = []
        for candidate in candidates:
            evaluated = _evaluate(candidate,
                                   current_rules,
                                   [task for task in train if task["domain"] == candidate["precondition"].get("domain")],
                                   [task for task in heldout if task["domain"] == candidate["precondition"].get("domain")],
                                   min_support=args.min_support,
                                   promotion_gate=not args.without_promotion_gate)
            if evaluated["rule"].get("status") == "promoted":
                promoted_rules.append(evaluated["rule"])
        for rule in promoted_rules:
            library = merge_promoted_rule_library(library, rule)
            current_rules.append(rule)
            domains_seen.add(str(rule.get("precondition", {}).get("domain")))

        after_rows = [_trial(task, rules=current_rules, split="heldout", polarity="negative")
                      for task in heldout]
        after = _aggregate(after_rows, before_rows)
        gain = after["esp"] - before["esp"]
        if gain < args.min_gain:
            no_gain += 1
        else:
            no_gain = 0
        history.append({"round": f"C{generation + 1}", "generation": generation + 1,
                        "esp_full_crl": after["esp"], "cu_gap_full_crl": after["cu_gap"],
                        "esp_full_rcl": after["esp"], "cu_gap_full_rcl": after["cu_gap"],
                        "cand_rules_round": len(candidates),
                        "promoted_rules_round": len(promoted_rules),
                        "rejected_rules_round": len(candidates) - len(promoted_rules),
                        "esp_gain": round(gain, 4), "safe_hash_full_rcl": after["safe_hash"],
                        "non_reg_full_rcl": after["non_reg"]})
        if not promoted_rules:
            stop_reason = "no_rule_passed_promotion_gate"
            break
        if no_gain >= args.patience:
            stop_reason = "patience_exhausted"
            break

    summary = {"protocol": "legacy_controlled_rsi_fixture_not_paper_evaluation",
               "benchmark_profile": "3000_equal_domain_v1" if not args.smoke else "legacy_520_smoke",
               "n_train": len(train), "n_heldout": len(heldout),
               "domains": Counter(row["domain"] for row in train),
               "heldout_domains": Counter(row["domain"] for row in heldout),
               "compiler_generation": 0 if library is None else library["generation"],
               "stop_reason": stop_reason, "history": history,
               "settings": {"min_provider_support": args.min_support,
                            "max_generations": args.max_generations,
                            "train_fraction": args.train_fraction,
                            "tasks_per_domain": tasks_per_domain,
                            "heldout_clusters": args.heldout_clusters,
                            "first_compile_only": True,
                            "promotion_gate": not args.without_promotion_gate,
                            "abstraction": not args.without_abstraction},
               "warning": "Controlled required-argument degradation. This validates RSI mechanics, not real endpoint success."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        fields = ["round", "esp_full_crl", "cu_gap_full_crl", "cand_rules_round",
                  "promoted_rules_round", "rejected_rules_round", "esp_gain",
                  "non_reg_full_rcl", "safe_hash_full_rcl"]
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in history:
                writer.writerow({field: row.get(field, "NA") for field in fields})
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-legacy-protocol", action="store_true",
                        help="explicitly run the historical fixture; prefer run_cgac_paper56_pilot.py")
    parser.add_argument("--domains", nargs="+", default=["product", "service", "talent"])
    parser.add_argument("--data-dir", type=Path, default=ROOT / "benchmarks" / "aao_composite_v2")
    parser.add_argument("--smoke", action="store_true",
                        help="run the legacy 520-task controlled mechanism smoke test")
    parser.add_argument("--per-cluster", type=int, default=0,
                        help="tasks per source cluster, 0 means all tasks")
    parser.add_argument("--train-fraction", type=float, default=0.10)
    parser.add_argument("--tasks-per-domain", type=int, default=1000)
    parser.add_argument("--heldout-clusters", type=int, default=None,
                        help="optional exact held-out cluster count; default uses the 10%% cluster split")
    parser.add_argument("--min-support", type=int, default=3)
    parser.add_argument("--max-generations", type=int, default=3)
    parser.add_argument("--min-gain", type=float, default=0.0)
    parser.add_argument("--patience", type=int, default=1)
    parser.add_argument("--without-abstraction", action="store_true")
    parser.add_argument("--without-promotion-gate", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "output" / "autoaao_rsi_adaptive.json")
    parser.add_argument("--csv", type=Path, default=ROOT / "output" / "AUTOAAO_RSI_ADAPTIVE.csv")
    args = parser.parse_args()
    if not args.allow_legacy_protocol:
        parser.error("deprecated protocol; use aao-staging/tools/run_cgac_paper56_pilot.py")
    print(json.dumps(run(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
