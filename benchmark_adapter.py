"""Adapter for the public pre-optimization review benchmark.

Only ``tasks.json`` and ``details.full.json`` are read here.  Private labels
remain outside the compiler input and are reserved for an external grader.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .text_normalization import semantic_key

BLOCK_TO_DOMAIN = {"products": "product", "services": "service", "talent": "talent"}


def _cluster_id(domain: str, source_group_id: str) -> str:
    digest = hashlib.sha256(source_group_id.encode("utf-8")).hexdigest()
    return f"{domain}-cluster-{int(digest[:8], 16) % 6:02d}"


def _candidate_facts(detail: dict[str, Any]) -> dict[str, Any]:
    presentation = detail.get("presentation", {}) if isinstance(detail, dict) else {}
    return copy.deepcopy(presentation)


def load_review_tasks(data_dir: Path, domains: Iterable[str], tasks_per_domain: int | None = 1000) -> list[dict[str, Any]]:
    payload = json.loads((data_dir / "tasks.json").read_text(encoding="utf-8"))
    details_payload = json.loads((data_dir / "details.full.json").read_text(encoding="utf-8"))
    details = details_payload.get("tasks", {})
    wanted = set(domains)
    normalized: list[dict[str, Any]] = []
    for raw in payload.get("tasks", []):
        domain = BLOCK_TO_DOMAIN.get(str(raw.get("block")))
        if domain not in wanted:
            continue
        task = copy.deepcopy(raw)
        task_id = str(task["task_id"])
        provenance = task.get("provenance", {})
        source_group_id = str(
            provenance.get("onet_soc_code") if domain == "talent"
            else provenance.get("source_task_id") if domain == "service"
            else task_id
        )
        candidates = []
        detail_map = details.get(task_id, {})
        for candidate in task.get("candidates", []):
            row = copy.deepcopy(candidate)
            candidate_id = str(row["candidate_id"])
            row["provider_id"] = f"{task_id}:{candidate_id}"
            row["source_ref"] = f"{task_id}:{candidate_id}"
            detail = detail_map.get(candidate_id, {}) if isinstance(detail_map, dict) else {}
            row["product"] = _candidate_facts(detail)
            row["evidence_summary"] = row["product"] or row.get("presentation", {})
            candidates.append(row)
        normalized.append({
            "task_id": task_id,
            "domain": domain,
            "block": raw.get("block"),
            "partition": raw.get("partition"),
            "query": raw.get("task_text", ""),
            "task_text": raw.get("task_text", ""),
            "query_semantic_key": semantic_key(raw.get("task_text", "")),
            # Keep every repeated O*NET occupation inside one cluster. Product
            # source items and service seed tasks are unique, so task/source ID
            # is their provider-disjoint grouping key.
            "cluster_id": _cluster_id(domain, source_group_id),
            "candidates": candidates,
            "source_benchmark": payload.get("benchmark_id"),
        })
    normalized.sort(key=lambda row: (row["domain"], row["task_id"]))
    if tasks_per_domain is None:
        return normalized
    counts = {domain: 0 for domain in wanted}
    result = []
    for row in normalized:
        if counts[row["domain"]] >= tasks_per_domain:
            continue
        result.append(row)
        counts[row["domain"]] += 1
    return result
