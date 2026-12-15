from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

import server


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("correct_candidate_id", "correct_entity_id", "private_provenance", "label_quality", "focal_candidate_id")


class QuietHandler(server.Handler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return


class AuditHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


def get_json(base: str, path: str):
    host, port = base.removeprefix("http://").split(":", 1)
    connection = getattr(_CLIENT, "connection", None)
    if connection is None or getattr(_CLIENT, "base", None) != base:
        connection = HTTPConnection(host, int(port), timeout=30)
        _CLIENT.connection = connection
        _CLIENT.base = base
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        assert response.status == 200, path
        raw = response.read()
    except OSError:
        connection.close()
        connection = HTTPConnection(host, int(port), timeout=30)
        _CLIENT.connection = connection
        connection.request("GET", path)
        response = connection.getresponse()
        assert response.status == 200, path
        raw = response.read()
    payload = json.loads(raw)
    serialized = raw.decode("utf-8")
    assert not any(key in serialized for key in FORBIDDEN), path
    return payload, len(raw)


_CLIENT = threading.local()


def main() -> None:
    task_doc = json.loads((ROOT / "tasks.json").read_text(encoding="utf-8"))
    detail_doc = json.loads((ROOT / "details.full.json").read_text(encoding="utf-8"))
    tasks = task_doc["tasks"]
    detail_store = detail_doc["tasks"]
    QuietHandler.app = server.Lite(
        tasks,
        screen_tasks=tasks,
        detail_store=detail_store,
        stage_isolated_disclosure=True,
    )
    QuietHandler.app.benchmark_id = task_doc["benchmark_id"]
    httpd = AuditHTTPServer(("127.0.0.1", 0), QuietHandler)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        health, _ = get_json(base, "/api/health")
        assert health["task_count"] == 3000 and health["private_labels_loaded"] is False
        listed, _ = get_json(base, "/api/tasks")
        assert len(listed) == 3000

        task_paths = [f"/api/tasks/{task['task_id']}" for task in tasks]
        candidate_paths = [
            f"/api/tasks/{task['task_id']}/candidates/{candidate['candidate_id']}"
            for task in tasks
            for candidate in task["candidates"]
        ]
        assert len(task_paths) == 3000 and len(candidate_paths) == 12000

        def audit_task(path: str):
            payload, size = get_json(base, path)
            assert len(payload["candidates"]) == 4
            return size

        def audit_candidate(path: str):
            payload, size = get_json(base, path)
            assert payload.get("candidate_id")
            assert payload.get("presentation")
            assert "action_options" not in payload
            return size

        with ThreadPoolExecutor(max_workers=8) as pool:
            task_sizes = list(pool.map(audit_task, task_paths))
            candidate_sizes = list(pool.map(audit_candidate, candidate_paths))

        def execute_task(task):
            task_id = task["task_id"]
            candidate_id = task["candidates"][0]["candidate_id"]
            action = detail_store[task_id][candidate_id]["action_options"]
            entity_ids = action.get("option_ids") or action.get("candidate_ids")
            assert entity_ids
            choice = {"candidate_id": candidate_id, "option_id": entity_ids[0]}
            session = QuietHandler.app.create(task_id, "execution")
            session_id = session["session_id"]
            QuietHandler.app.search(session_id, task["task_text"])
            QuietHandler.app.browse_candidate(session_id, candidate_id)
            if QuietHandler.app._is_direct(task["block"], task["candidates"][0]):
                result = QuietHandler.app.add_event(session_id, "execution", choice)
            else:
                prepared = QuietHandler.app.prepare_transaction(session_id, choice)
                assert prepared["requires_confirmation"] is True
                result = QuietHandler.app.confirm_transaction(session_id, {"draft_id": prepared["draft_id"]})
            transaction = result["event"]["simulated_transaction"]
            history = QuietHandler.app.transaction_history(session_id)
            assert len(history["transactions"]) == 1
            if task["block"] in {"products", "services"}:
                assert transaction["payment_status"] == "not_charged_simulation"
            else:
                assert transaction["contacted"] is False
                assert transaction["offer_sent"] is False
                assert transaction["hired"] is False
            return transaction["type"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            executions = list(pool.map(execute_task, tasks))

        print(json.dumps({
            "status": "PASS",
            "tasks_listed": len(listed),
            "task_views_checked": len(task_sizes),
            "candidate_detail_endpoints_checked": len(candidate_sizes),
            "candidate_detail_bytes": sum(candidate_sizes),
            "task_execution_flows_checked": len(executions),
            "execution_record_types": {kind: executions.count(kind) for kind in sorted(set(executions))},
            "private_answer_keys_exposed": False,
            "private_labels_loaded": health["private_labels_loaded"],
            "server_bind_scope": "127.0.0.1",
        }, ensure_ascii=False))
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()
