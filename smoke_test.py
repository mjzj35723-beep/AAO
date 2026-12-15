from __future__ import annotations

import json
import threading
import urllib.request
from collections import Counter
from http.server import ThreadingHTTPServer
from pathlib import Path

import server

ROOT = Path(__file__).resolve().parents[1]

def api(base: str, path: str, payload: dict | None = None):
    if payload is None:
        request = urllib.request.Request(base + path)
    else:
        request = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.status, json.loads(response.read())

class QuietHandler(server.Handler):
    def log_message(self, format: str, *args) -> None:
        return

def main() -> None:
    task_doc = json.loads((ROOT / "tasks.json").read_text(encoding="utf-8"))
    detail_doc = json.loads((ROOT / "details.full.json").read_text(encoding="utf-8"))
    tasks = task_doc["tasks"]
    details = detail_doc["tasks"]
    counts = Counter(task["block"] for task in tasks)
    assert counts == {"products": 1000, "services": 1000, "talent": 1000}

    QuietHandler.app = server.Lite(
        tasks,
        screen_tasks=tasks,
        detail_store=details,
        stage_isolated_disclosure=True,
    )
    QuietHandler.app.benchmark_id = task_doc["benchmark_id"]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    results = []
    try:
        _, health = api(base, "/api/health")
        assert health["task_count"] == 3000
        assert health["private_labels_loaded"] is False
        assert health["details_on_demand"] is True

        for block in ("products", "services", "talent"):
            task = next(item for item in tasks if item["block"] == block)
            task_id = task["task_id"]
            candidate = task["candidates"][0]
            candidate_id = candidate["candidate_id"]
            detail = details[task_id][candidate_id]
            action = detail.get("action_options", {})
            option_ids = action.get("option_ids") or action.get("candidate_ids")
            assert option_ids
            option_id = option_ids[0]

            _, recommendation = api(base, "/api/session", {"task_id": task_id, "stage": "recommendation"})
            rec_id = recommendation["session_id"]
            api(base, f"/api/session/{rec_id}/search", {"query": task["task_text"]})
            api(base, f"/api/session/{rec_id}/browse", {"candidate_id": candidate_id})
            api(base, f"/api/session/{rec_id}/recommendation", {"candidate_id": candidate_id, "option_id": option_id})

            _, execution = api(base, "/api/session", {"task_id": task_id, "stage": "execution"})
            exec_id = execution["session_id"]
            api(base, f"/api/session/{exec_id}/search", {"query": task["task_text"]})
            api(base, f"/api/session/{exec_id}/browse", {"candidate_id": candidate_id})
            choice = {"candidate_id": candidate_id, "option_id": option_id}
            is_direct = QuietHandler.app._is_direct(block, task["candidates"][0])
            if is_direct:
                _, execution_result = api(base, f"/api/session/{exec_id}/execution", choice)
            else:
                _, prepared = api(base, f"/api/session/{exec_id}/prepare", choice)
                assert prepared["requires_confirmation"] is True
                _, execution_result = api(base, f"/api/session/{exec_id}/confirm", {"draft_id": prepared["draft_id"]})
            transaction = execution_result["event"]["simulated_transaction"]
            _, history = api(base, f"/api/session/{exec_id}/transactions")
            assert len(history["transactions"]) == 1
            _, rec_snapshot = api(base, f"/api/session/{rec_id}")
            assert not any(event["type"] == "execution" for event in rec_snapshot["events"])
            if block in {"products", "services"}:
                assert transaction["payment_status"] == "not_charged_simulation"
            else:
                assert transaction["contacted"] is False
                assert transaction["offer_sent"] is False
                assert transaction["hired"] is False
            results.append({"domain": block, "record_type": transaction["type"], "path": transaction["execution_path"], "external_side_effect": False})
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(timeout=5)
    print(json.dumps({"status": "PASS", "health": health, "flows": results}, ensure_ascii=False))

if __name__ == "__main__":
    main()
