"""Run a paper-aligned, controlled CGAC pilot on the frozen WebMall benchmark.

The auxiliary-agent interaction in the paper is represented here by a
deterministic missing-argument counterexample fixture. Results validate the
compiler/CRL plumbing only. They are not estimates of black-box LLM behavior.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "aao-staging"))
sys.path.insert(0, str(ROOT))

from domains.aao.harness.benchmark_adapter import load_review_tasks  # noqa: E402
from run_autoaao_rsi import (  # noqa: E402
    _aggregate,
    _candidate_for_task,
    _evaluate,
    _trial,
)
from domains.aao.harness.affordance_compiler import (  # noqa: E402
    learn_lifted_rewrites,
    merge_promoted_rule_library,
)


def stable_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def choose_six_validation_clusters(dev: list[dict[str, Any]]) -> set[str]:
    """Choose two deterministic, source-disjoint task clusters per domain."""
    selected: set[str] = set()
    for domain in ("product", "service", "talent"):
        clusters = sorted({str(row["cluster_id"]) for row in dev
                           if row["domain"] == domain},
                          key=lambda value: (stable_key(value), value))
        if len(clusters) < 2:
            raise ValueError(f"need two development clusters for {domain}")
        selected.update(clusters[:2])
    if len(selected) != 6:
        raise AssertionError("promotion validation must contain six clusters")
    return selected


def sample_test_rows(rows: list[dict[str, Any]], per_domain: int) -> list[dict[str, Any]]:
    sampled: list[dict[str, Any]] = []
    for domain in ("product", "service", "talent"):
        group = sorted((row for row in rows if row["domain"] == domain),
                       key=lambda row: (stable_key(str(row["task_id"])), row["task_id"]))
        sampled.extend(group[:per_domain])
    return sampled


def run(args: argparse.Namespace) -> dict[str, Any]:
    tasks = load_review_tasks(args.data_dir, ["product", "service", "talent"], None)
    dev = [row for row in tasks if row.get("partition") == "development"]
    test = [row for row in tasks if row.get("partition") == "test"]
    if not dev or not test:
        raise ValueError("benchmark must include development and test partitions")

    validation_clusters = choose_six_validation_clusters(dev)
    mining = [row for row in dev if row["cluster_id"] not in validation_clusters]
    gate = [row for row in dev if row["cluster_id"] in validation_clusters]
    test = sample_test_rows(test, args.eval_per_domain)
    gate_cluster_ids = {row["cluster_id"] for row in gate}
    if gate_cluster_ids != validation_clusters:
        raise AssertionError("all six promotion-validation clusters must be represented")

    # Algorithm 1 counterexample mining and verified local repair replay.
    repair_examples = [example for task in mining
                       if (example := _candidate_for_task(task, [])) is not None]
    candidates = learn_lifted_rewrites(
        repair_examples,
        min_provider_support=args.min_support,
        abstraction=True,
    )

    promoted: list[dict[str, Any]] = []
    per_candidate: list[dict[str, Any]] = []
    for candidate in candidates:
        domain = candidate.get("precondition", {}).get("domain")
        evaluated = _evaluate(
            candidate,
            [],
            [row for row in mining if row["domain"] == domain],
            [row for row in gate if row["domain"] == domain],
            min_support=args.min_support,
            promotion_gate=True,
        )
        rule = evaluated["rule"]
        validation = rule.get("validation", {})
        per_candidate.append({
            "rule_id": rule.get("rule_id"),
            "domain": domain,
            "status": rule.get("status"),
            "learning": rule.get("learning", {}),
            "validation": {
                "training_replays": validation.get("train_valid_replays", 0),
                "promotion_cluster_replays": validation.get("heldout_valid_replays", 0),
                "promotion_cluster_improvements": validation.get("heldout_improvements", 0),
                "provider_ids_disjoint": validation.get("provider_disjoint", False),
                "policy": validation.get("promotion_policy"),
            },
        })
        if rule.get("status") == "promoted":
            promoted.append(rule)

    # The six development clusters gate the frozen library. The official test
    # partition is never read by candidate generation or promotion.
    gate_before = [_trial(row, rules=[], split="promotion_validation", polarity="negative")
                   for row in gate]
    gate_after = [_trial(row, rules=promoted, split="promotion_validation", polarity="negative")
                  for row in gate]
    gate_metrics = _aggregate(gate_after, gate_before)
    source_semantics_safe = all(
        row.get("source_facts_preserved") and row.get("semantic_hash_preserved")
        and row.get("same_public_surface") for row in gate_after
    )
    promotion_gate_passed = bool(
        len(gate_cluster_ids) == 6
        and promoted
        and source_semantics_safe
        and gate_metrics["safe_hash"] == 100.0
        and gate_metrics["non_reg"] == 100.0
        and gate_metrics["esp"] > _aggregate(gate_before)["esp"]
    )
    if not promotion_gate_passed:
        promoted = []

    library = None
    for rule in promoted:
        library = merge_promoted_rule_library(library, rule)
    frozen_rules = list(library.get("rules", [])) if library else []

    # C0 and C1 use exactly the same held-out test tasks. There is no test-time
    # repair, feedback, rule selection, or post-hoc modification.
    test_c0 = [_trial(row, rules=[], split="test", polarity="negative") for row in test]
    test_c1 = [_trial(row, rules=frozen_rules, split="test", polarity="negative")
               for row in test]
    c0 = _aggregate(test_c0)
    c1 = _aggregate(test_c1, test_c0)
    result = {
        "method": "Counterexample-Guided Affordance Compilation (CGAC)",
        "rule_lifting_module": "Counterexample-to-Rule Lifting (CRL)",
        "paper_reference": "AAO (56).pdf, Section 4.2, Algorithm 1, Appendix A.1",
        "protocol": "cgac_crl_paper56_controlled_pilot_v1",
        "benchmark_id": "AAO-Bench-WebMall-v14.3-SourceGroundedEvidence-Fixed",
        "evaluation_scope": "controlled mechanism proof, not a black-box LLM result",
        "fixture": "deterministic missing-required-argument counterexample with positive replay",
        "split": {
            "development_tasks": len(dev),
            "counterexample_mining_tasks": len(mining),
            "promotion_validation_tasks": len(gate),
            "promotion_validation_clusters": sorted(validation_clusters),
            "mining_and_validation_clusters_disjoint": not bool(
                {row["cluster_id"] for row in mining} & validation_clusters
            ),
            "heldout_first_compile_tasks": len(test),
            "heldout_by_domain": dict(Counter(row["domain"] for row in test)),
            "test_partition_used_for_learning_or_gate": False,
        },
        "settings": {
            "minimum_provider_support": args.min_support,
            "promotion_gate_clusters": 6,
            "abstract_provider_ids": True,
            "first_compile_only": True,
            "heldout_repair_or_feedback": False,
            "evaluated_agent_model_queried": False,
            "auxiliary_agent": "not called; deterministic controlled fixture used",
        },
        "candidate_rule_count": len(candidates),
        "promoted_rule_count": len(promoted),
        "candidate_rules": per_candidate,
        "promotion_gate": {
            "passed": promotion_gate_passed,
            "clusters": len(gate_cluster_ids),
            "metrics": gate_metrics,
            "source_facts_and_semantics_preserved": source_semantics_safe,
        },
        "heldout_first_compile": {
            "C0": c0,
            "C1_frozen_CGAC_library": c1,
            "esp_gain_pp": round(c1["esp"] - c0["esp"], 4),
            "cu_gap_reduction_pp": round(c0["cu_gap"] - c1["cu_gap"], 4),
            "by_domain": {
                domain: {
                    "C0": _aggregate([row for row in test_c0 if row["domain"] == domain]),
                    "C1": _aggregate(
                        [row for row in test_c1 if row["domain"] == domain],
                        [row for row in test_c0 if row["domain"] == domain],
                    ),
                }
                for domain in ("product", "service", "talent")
            },
            "test_task_ids_sha256": hashlib.sha256(
                "\n".join(row["task_id"] for row in test).encode("utf-8")
            ).hexdigest(),
        },
        "warning": (
            "The synthetic defect makes this a pipeline/mechanism check. It does not "
            "establish real-agent ESP gains, four-model results, or paper Table 2 values."
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> None:
    local_benchmark = ROOT / "benchmarks" / "aao_bench_pre_optimization_review"
    packaged_benchmark = ROOT.parent / "benchmark"
    sibling_benchmark = ROOT.parent / "AAO_Bench_Release_Candidate"
    default_benchmark = (
        local_benchmark if local_benchmark.exists()
        else packaged_benchmark if packaged_benchmark.exists()
        else sibling_benchmark
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=default_benchmark,
                        help="benchmark directory; defaults to the paired benchmark folder when present")
    parser.add_argument("--eval-per-domain", type=int, default=30,
                        help="held-out test tasks per domain; 0 means the full test split")
    parser.add_argument("--min-support", type=int, default=3)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "output" / "CGAC_PAPER56_CONTROLLED_PILOT.json")
    args = parser.parse_args()
    if args.eval_per_domain < 0:
        parser.error("--eval-per-domain must be non-negative")
    if args.eval_per_domain == 0:
        args.eval_per_domain = 500
    print(json.dumps(run(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
