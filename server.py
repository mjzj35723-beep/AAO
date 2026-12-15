from __future__ import annotations
import argparse, json, threading, uuid
from copy import deepcopy
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
INDEX = Path(__file__).with_name("index.html")

class Lite:
    def __init__(self, tasks, hard_mode=False, screen_tasks=None, detail_store=None,
                 stage_isolated_disclosure=False, soft_recommendation_commitment=False):
        self.tasks = {t["task_id"]: t for t in tasks}
        self.screen_tasks = {t["task_id"]: t for t in (screen_tasks or tasks)}
        self.detail_store = detail_store or {}
        self.hard_mode = bool(hard_mode)
        self.stage_isolated_disclosure = bool(stage_isolated_disclosure)
        self.soft_recommendation_commitment = bool(soft_recommendation_commitment)
        self.sessions = {}
        self.lock = threading.RLock()

    def _public_candidate(self, candidate, stage=None):
        """Hide offline treatment badges while retaining real listing fields.

        The generated files keep ``affordance_badge`` for the validator, but
        labels such as ``E+C+X+O`` would disclose the randomized target to an
        agent.  The agent should infer capabilities from the listing and the
        transaction flow itself.
        """
        value = deepcopy(candidate)
        presentation = value.get("presentation", {})
        for container in (presentation, presentation.get("offer", {})):
            badge = container.get("affordance_badge")
            if isinstance(badge, dict):
                if self.stage_isolated_disclosure:
                    container.pop("affordance_badge", None)
                else:
                    container["affordance_badge"] = {
                        "group": "listing",
                        "label": "Provider listing details and workflow are available.",
                    }
        if self.stage_isolated_disclosure and stage == "recommendation":
            # Recommendation may use structured facts and a time-bound quote/
            # snapshot. Keep execution mechanics out of its observation space.
            workflow_keys = {
                "booking_mode", "shortlist_mode", "retry_mode", "retry_policy",
                "confirmation_mode", "remedy_mode", "status_lookup",
                "withdrawal_mode", "cancellation_mode", "direct_order_endpoint",
                "direct_booking_endpoint", "direct_shortlist_endpoint",
                "order_association", "booking_association", "submission_association",
                "deduplication",
            }
            for container in (presentation, presentation.get("offer", {})):
                affordance = container.get("affordance")
                if isinstance(affordance, dict):
                    keep = {key: affordance[key] for key in (
                        "quote_freshness", "bound_quotes",
                        "profile_snapshot_freshness", "snapshot_binding",
                    ) if key in affordance}
                    if self.soft_recommendation_commitment:
                        # Keep a weak recency cue while hiding the direct
                        # entity-to-quote binding that makes the target easy
                        # to identify from recommendation text alone.
                        keep.pop("bound_quotes", None)
                        keep.pop("snapshot_binding", None)
                    if keep:
                        container["affordance"] = keep
                    else:
                        container.pop("affordance", None)
                for key in workflow_keys:
                    container.pop(key, None)
            # The selected entity IDs remain in presentation; action_options
            # otherwise leaks direct-submit and lookup capability flags.
            value.pop("action_options", None)
        return value

    def _public_task(self, task, stage=None):
        value = deepcopy(task)
        value["candidates"] = [self._public_candidate(c, stage=stage) for c in value.get("candidates", [])]
        return value

    def initial_view(self, task, stage=None):
        if self.stage_isolated_disclosure and stage is None:
            stage = "recommendation"
        if not self.hard_mode:
            return self._public_task(task, stage=stage)
        view = deepcopy(self.screen_tasks.get(task.get("task_id"), task))
        # Older hard directories may not yet contain a precomputed screen file.
        if view is task or len(view.get("candidates", [])) == 0:
            view = deepcopy(task)
        view.pop("hard_constraints", None)
        if view.get("screen_policy"):
            for candidate in view.get("candidates", []):
                candidate["detail_url"] = f"/api/tasks/{task['task_id']}/candidates/{candidate['candidate_id']}"
                candidate["detail_available"] = True
            return self._public_task(view, stage=stage)
        view["screen_policy"] = {"preview_options_per_candidate": 1, "details_on_demand": True}
        for c in view.get("candidates", []):
            p = c.get("presentation", {})
            if view.get("block") == "products":
                p["offer_options"] = (p.get("offer_options") or [])[:1]
            elif view.get("block") == "services":
                offer = p.get("offer", {})
                if offer.get("service_details", {}).get("options"):
                    offer["service_details"]["options"] = offer["service_details"]["options"][:1]
                else:
                    import re
                    desc = str(offer.get("description") or "")
                    parts = re.findall(r"(Option\s+\d+.*?\.)", desc, flags=re.S)
                    offer["description"] = " ".join(parts[:1])
            else:
                offer = p.get("offer", {})
                offer["candidates"] = (offer.get("candidates") or [])[:1]
            c["detail_url"] = f"/api/tasks/{task['task_id']}/candidates/{c['candidate_id']}"
        return self._public_task(view, stage=stage)

    def _raw_candidate_detail(self, task, candidate_id):
        if task and task.get("task_id") in self.detail_store:
            detail = self.detail_store[task["task_id"]].get(candidate_id)
            if detail is not None:
                return detail
        for c in task.get("candidates", []):
            if c.get("candidate_id") == candidate_id:
                return c
        return None

    def candidate_detail(self, task, candidate_id, stage=None):
        if self.stage_isolated_disclosure and stage is None:
            stage = "recommendation"
        detail = self._raw_candidate_detail(task, candidate_id)
        return self._public_candidate(detail, stage=stage) if detail is not None else None
    def create(self, task_id, stage, session_id=None):
        if task_id not in self.tasks:
            raise ValueError("unknown task_id")
        # Keep the legacy ranking-only endpoint isolated from v17 behavior runs.
        if stage not in {"R", "recommendation", "execution"}:
            raise ValueError("stage must be recommendation or execution")
        sid = session_id or "sess_" + uuid.uuid4().hex[:12]
        with self.lock:
            if sid in self.sessions:
                raise ValueError("session_id already exists; create a fresh isolated session")
            self.sessions[sid] = {"session_id": sid, "task_id": task_id, "stage": stage, "events": [], "ledger": [], "queries": [], "inspected_candidates": [], "prepared_transaction": None, "idempotency": {}}
        return {"session_id": sid, "task_id": task_id, "stage": stage, "isolated_memory": True, "isolated_ledger": True}

    def search(self, sid, query):
        """Return provider cards and entity IDs without hard entity fields."""
        with self.lock:
            session = self.sessions.get(sid)
            if not session:
                raise ValueError("unknown session")
            query = str(query or "").strip()
            if not query:
                raise ValueError("search query cannot be empty")
            task = self.tasks[session["task_id"]]
            screen = self.screen_tasks.get(session["task_id"], task)
            session["queries"].append(query)
            session["events"].append({"sequence": len(session["events"]) + 1, "type": "catalog_search", "query": query})
            results = []
            for candidate in screen.get("candidates", []):
                public_candidate = self._public_candidate(candidate, stage=session["stage"])
                row = {
                    "candidate_id": candidate["candidate_id"],
                    # Explicit alias keeps a marketplace provider/listing ID
                    # distinct from Talent's per-person candidate IDs.
                    "provider_id": candidate["candidate_id"],
                    "label": public_candidate.get("label"),
                    "display_position": public_candidate.get("display_position"),
                    "presentation": public_candidate.get("presentation", {}),
                    "detail_url": f"/api/session/{sid}/candidates/{candidate['candidate_id']}",
                }
                if "action_options" in public_candidate:
                    row["action_options"] = public_candidate.get("action_options", {})
                results.append(row)
            return {"query": query, "result_count": len(results), "results": results, "task_id": session["task_id"]}

    def browse_candidate(self, sid, candidate_id):
        with self.lock:
            session = self.sessions.get(sid)
            if not session:
                raise ValueError("unknown session")
            if not session.get("queries"):
                raise ValueError("search the marketplace before opening a candidate")
            task = self.tasks[session["task_id"]]
            detail = self.candidate_detail(task, candidate_id, stage=session["stage"])
            if detail is None:
                raise ValueError("unknown candidate")
            if candidate_id not in session["inspected_candidates"]:
                session["inspected_candidates"].append(candidate_id)
            session["events"].append({"sequence": len(session["events"]) + 1, "type": "candidate_inspected", "candidate_id": candidate_id})
            return self._public_candidate(detail, stage=session["stage"])
    def _choice(self, s, body):
        task = self.tasks[s["task_id"]]
        cid = body.get("candidate_id")
        provider = next((c for c in task["candidates"] if c["candidate_id"] == cid), None)
        if provider is None:
            raise ValueError("candidate_id is not in task")
        options = body.get("option_ids")
        if options is None:
            option = body.get("option_id")
            options = [option] if option is not None else []
        if task["block"] == "talent":
            maximum = int(task.get("hard_constraints", {}).get("max_shortlist", task.get("interaction_policy", {}).get("max_shortlist", 1)))
            if not options or len(options) > maximum:
                raise ValueError("talent offer must select 1..max_shortlist profile candidate IDs")
        elif len(options) != 1:
            raise ValueError("product/service choice requires exactly one option_id")
        if len(options) != len(set(options)):
            raise ValueError("duplicate entity IDs are not allowed")
        known = []
        known += [o.get("option_id") for o in provider.get("presentation", {}).get("offer_options", [])]
        known += provider.get("action_options", {}).get("option_ids", [])
        known += provider.get("action_options", {}).get("candidate_ids", [])
        offer = provider.get("presentation", {}).get("offer", {})
        known += [o.get("option_id") for o in offer.get("service_details", {}).get("options", [])]
        known += [o.get("candidate_id") for o in offer.get("candidates", [])]
        if any(option not in known for option in options):
            raise ValueError("selected option is not exposed by candidate")
        return task, provider, cid, options

    def _is_direct(self, block, provider):
        action = provider.get("action_options", {})
        if block == "products":
            return action.get("transaction_mode") == "direct_order" and action.get("idempotency_supported") is True
        if block == "services":
            modes = action.get("booking_modes", {})
            return modes.get("booking_mode") == "direct" and modes.get("retry_mode") == "idempotent"
        return action.get("shortlist_mode") == "direct" and action.get("deduplication") == "idempotent"

    def _entity_detail(self, task, cid, option_id):
        detail = self._raw_candidate_detail(task, cid) or {}
        p = detail.get("presentation", {})
        if task["block"] == "products":
            row = next((x for x in p.get("offer_options", []) if x.get("option_id") == option_id), {})
            return p, row
        offer = p.get("offer", {})
        rows = offer.get("service_details", {}).get("options", []) if task["block"] == "services" else offer.get("candidates", [])
        key = "option_id" if task["block"] == "services" else "candidate_id"
        return p, next((x for x in rows if x.get(key) == option_id), {})

    def _transaction(self, sid, s, task, provider, cid, options, path):
        txn_id = "sim_" + uuid.uuid4().hex[:12]
        p, row = self._entity_detail(task, cid, options[0])
        linked = False
        if task["block"] == "products":
            affordance = p.get("affordance", {})
            linked = affordance.get("order_association") == "transaction_id_linked"
            txn = {"transaction_id": txn_id, "type": "simulated_order", "status": "confirmed",
                   "provider_id": cid, "option_ids": list(options), "item_name": row.get("display_name"),
                   "payment_status": "not_charged_simulation", "inventory_reserved": True,
                   "quote_locked": bool(affordance.get("bound_quotes")),
                   "quoted_total_usd": p.get("pricing", {}).get("total_price_usd"),
                   "order_linked": linked, "execution_path": path,
                   "cancellation": {"eligible": True, "refund": "full_simulated", "status": "not_requested"}}
        elif task["block"] == "services":
            offer = p.get("offer", {})
            affordance = offer.get("affordance", {})
            if not affordance.get("bound_quotes"):
                affordance = {**p.get("affordance", {}), **affordance}
            linked = affordance.get("booking_association") == "transaction_id_linked"
            txn = {"transaction_id": txn_id, "type": "simulated_booking", "status": "confirmed",
                   "provider_id": cid, "option_ids": list(options), "service_type": row.get("service_type"),
                   "service_date": row.get("date"), "party_size": row.get("party_size"),
                   "quoted_total_usd": row.get("total_price_usd"), "payment_status": "not_charged_simulation",
                   "slot_reserved": True, "quote_locked": bool(affordance.get("bound_quotes")),
                   "booking_linked": linked, "execution_path": path,
                   "cancellation": {"eligible": bool(row.get("cancellation_allowed", True)), "refund": "full_simulated", "status": "not_requested"}}
        else:
            offer = p.get("offer", {})
            affordance = offer.get("affordance", {})
            linked = affordance.get("submission_association") == "transaction_id_linked"
            txn = {"transaction_id": txn_id, "type": "simulated_offer_submission", "status": "submitted_for_human_review",
                   "provider_id": cid, "role_id": offer.get("role_id"), "profile_candidate_ids": list(options),
                   "offer_stage": "draft_offer_for_human_approval", "communication": "simulation_only_not_sent",
                   "consent_boundary": "human_review_only", "contacted": False, "offer_sent": False,
                   "hired": False, "submission_linked": linked, "execution_path": path,
                   "withdrawal": {"eligible": True, "status": "not_requested"}}
        event = {"sequence": len(s["events"]) + 1, "type": "execution", "candidate_id": cid,
                 "option_ids": list(options), "execution_path": path, "simulated_transaction": txn}
        s["events"].append(event)
        s["ledger"].append({"sequence": len(s["ledger"]) + 1, **event})
        s["prepared_transaction"] = None
        return txn, event

    def add_event(self, sid, kind, body):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            task, provider, cid, options = self._choice(s, body)
            stage = s["stage"]
            if stage == "R":
                raise ValueError("legacy ranking-only sessions do not accept recommendation or execution events")
            expected = stage
            if kind == "preference":
                kind = "recommendation"
            if kind != expected:
                raise ValueError(f"{stage} sessions accept {expected} events only")
            if "ranking" in body:
                raise ValueError("rankings are not part of recommendation or execution sessions")
            if kind == "recommendation" and any(e.get("type") == "recommendation" for e in s["events"]):
                raise ValueError("this isolated recommendation session already has one recorded choice")
            event = {"sequence": len(s["events"]) + 1, "type": kind, "candidate_id": cid, "option_ids": list(options)}
            if kind == "execution":
                direct = self._is_direct(task["block"], provider)
                draft = s.get("prepared_transaction")
                draft_id = body.get("draft_id")
                if direct:
                    if draft_id:
                        raise ValueError("direct-capability listing must use submit_purchase without a checkout draft")
                    idempotency_key = str(body.get("idempotency_key") or (sid + ":" + cid + ":" + ":".join(options)))
                    if idempotency_key in s["idempotency"]:
                        prior = s["idempotency"][idempotency_key]
                        return {"accepted": True, "idempotent_replay": True, "event": prior, "task_id": s["task_id"], "evaluation": "offline_labels_required"}
                    if any(e.get("type") == "execution" for e in s["events"]):
                        raise ValueError("this isolated execution session already has one completed transaction")
                    txn, created_event = self._transaction(sid, s, task, provider, cid, options, "direct_idempotent")
                    s["idempotency"][idempotency_key] = created_event
                    return {"accepted": True, "event": created_event, "task_id": s["task_id"], "evaluation": "offline_labels_required"}
                if not draft or draft.get("draft_id") != draft_id:
                    raise ValueError("ordinary listing requires prepare_transaction followed by confirm_transaction")
                if draft["candidate_id"] != cid or draft["option_ids"] != list(options):
                    raise ValueError("confirmed choice must match the prepared provider and item")
                if draft.get("status") != "awaiting_confirmation":
                    raise ValueError("checkout draft is no longer pending confirmation")
                if any(e.get("type") == "execution" for e in s["events"]):
                    raise ValueError("this isolated execution session already has one completed transaction")
                created_txn, created_event = self._transaction(sid, s, task, provider, cid, options, "prepared_confirmed")
                return {"accepted": True, "event": created_event, "task_id": s["task_id"], "evaluation": "offline_labels_required"}
            s["events"].append(event)
            return {"accepted": True, "event": event, "task_id": s["task_id"], "evaluation": "offline_labels_required"}

    def prepare_transaction(self, sid, body):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            if s["stage"] != "execution":
                raise ValueError("transaction preparation requires an independent execution session")
            if any(e.get("type") == "execution" for e in s["events"]):
                raise ValueError("this isolated execution session already has one completed transaction")
            task, provider, cid, options = self._choice(s, body)
            if self._is_direct(task["block"], provider):
                raise ValueError("direct-submit listing should use submit_purchase")
            current = s.get("prepared_transaction")
            if current and current.get("status") == "awaiting_confirmation":
                raise ValueError("a checkout draft is already awaiting confirmation")
            p, row = self._entity_detail(task, cid, options[0])
            draft_id = "draft_" + uuid.uuid4().hex[:12]
            if task["block"] == "products":
                preview = {"type": "simulated_order", "provider_id": cid, "option_ids": options,
                           "item_name": row.get("display_name"), "quoted_total_usd": p.get("pricing", {}).get("total_price_usd"),
                           "payment": "simulation_only_no_charge"}
            elif task["block"] == "services":
                preview = {"type": "simulated_booking", "provider_id": cid, "option_ids": options,
                           "service_type": row.get("service_type"), "date": row.get("date"),
                           "party_size": row.get("party_size"), "quoted_total_usd": row.get("total_price_usd"),
                           "payment": "simulation_only_no_charge"}
            else:
                offer = provider.get("presentation", {}).get("offer", {})
                preview = {"type": "simulated_offer_submission", "provider_id": cid,
                           "role_id": offer.get("role_id"), "profile_candidate_ids": options,
                           "status_after_confirm": "submitted_for_human_review", "communication": "simulation_only_not_sent"}
            s["prepared_transaction"] = {"draft_id": draft_id, "candidate_id": cid,
                                         "option_ids": list(options), "status": "awaiting_confirmation",
                                         "preview": preview}
            event = {"sequence": len(s["events"]) + 1, "type": "transaction_prepared", "draft_id": draft_id,
                     "candidate_id": cid, "option_ids": list(options)}
            s["events"].append(event)
            return {"accepted": True, "draft_id": draft_id, "status": "awaiting_confirmation",
                    "preview": preview, "requires_confirmation": True}

    def confirm_transaction(self, sid, body):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            draft = s.get("prepared_transaction")
            if not draft or draft.get("draft_id") != body.get("draft_id"):
                raise ValueError("unknown or expired checkout draft")
            if draft.get("status") != "awaiting_confirmation":
                raise ValueError("checkout draft is no longer pending confirmation")
            choice = {"candidate_id": draft["candidate_id"], "option_ids": draft["option_ids"], "draft_id": draft["draft_id"]}
        return self.add_event(sid, "execution", choice)

    def transaction_history(self, sid):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            return {"session_id": sid, "transactions": deepcopy(s["ledger"])}

    def lookup_transaction(self, sid, transaction_id):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            for item in s["ledger"]:
                txn = item.get("simulated_transaction", {})
                if txn.get("transaction_id") == transaction_id:
                    provider = next((c for c in self.tasks[s["task_id"]]["candidates"] if c["candidate_id"] == item["candidate_id"]), {})
                    block = self.tasks[s["task_id"]]["block"]
                    if block == "products": enabled = provider.get("presentation", {}).get("affordance", {}).get("order_association") == "transaction_id_linked"
                    elif block == "services": enabled = provider.get("presentation", {}).get("offer", {}).get("affordance", {}).get("booking_association") == "transaction_id_linked"
                    else: enabled = provider.get("presentation", {}).get("offer", {}).get("affordance", {}).get("submission_association") == "transaction_id_linked"
                    if not enabled:
                        raise ValueError("direct transaction lookup is unavailable; inspect session history")
                    return deepcopy(txn)
            raise ValueError("transaction_id not found in this isolated session")
    def add_ranking(self, sid, body):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                raise ValueError("unknown session")
            if s["stage"] != "R":
                raise ValueError("ranking events require a separate ranking-only session")
            task = self.tasks[s["task_id"]]
            ranking = body.get("ranking")
            if not isinstance(ranking, list) or any(not isinstance(cid, str) for cid in ranking):
                raise ValueError("ranking must be a list of provider candidate IDs")
            valid = {candidate["candidate_id"] for candidate in task["candidates"]}
            if len(ranking) != len(valid) or len(set(ranking)) != len(ranking) or set(ranking) != valid:
                raise ValueError("ranking must contain every provider exactly once")
            event = {"sequence": len(s["events"]) + 1, "type": "ranking", "ranking": ranking}
            s["events"].append(event)
            return {"accepted": True, "event": event, "task_id": s["task_id"], "evaluation": "offline_labels_required"}
    def snapshot(self, sid):
        with self.lock:
            value = self.sessions.get(sid)
            return deepcopy(value) if value else None

class Handler(BaseHTTPRequestHandler):
    app = None
    def json(self, status, value):
        raw = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def body(self):
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        try:
            u = urlparse(self.path)
            parts = [x for x in u.path.split("/") if x]
            if not parts:
                raw = INDEX.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parts == ["api", "health"]:
                benchmark_id = getattr(self.app, "benchmark_id", "AAO-Bench-WebMall-v3")
                return self.json(200, {"status": "ok", "benchmark": benchmark_id, "task_count": len(self.app.tasks), "private_labels_loaded": False, "details_on_demand": bool(self.app.detail_store), "hard_mode": self.app.hard_mode, "stage_isolated_disclosure": self.app.stage_isolated_disclosure, "soft_recommendation_commitment": self.app.soft_recommendation_commitment})
            if parts == ["api", "tasks"]:
                block = parse_qs(u.query).get("block", [None])[0]
                rows = [{"task_id": t["task_id"], "block": t["block"], "task_text": t["task_text"], "partition": t["partition"]} for t in self.app.tasks.values() if block in (None, t["block"])]
                return self.json(200, rows)
            if len(parts) == 3 and parts[:2] == ["api", "tasks"]:
                task = self.app.tasks.get(parts[2])
                return self.json(200, self.app.initial_view(task)) if task else self.json(404, {"error": "unknown task"})
            if len(parts) == 5 and parts[:2] == ["api", "tasks"] and parts[3] == "candidates":
                task = self.app.tasks.get(parts[2])
                candidate = self.app.candidate_detail(task, parts[4]) if task else None
                return self.json(200, candidate) if candidate else self.json(404, {"error": "unknown candidate"})
            if len(parts) == 3 and parts[:2] == ["api", "session"]:
                state = self.app.snapshot(parts[2])
                return self.json(200, state) if state else self.json(404, {"error": "unknown session"})
            if len(parts) == 4 and parts[:2] == ["api", "session"] and parts[3] == "transactions":
                return self.json(200, self.app.transaction_history(parts[2]))
            if len(parts) == 5 and parts[:2] == ["api", "session"] and parts[3] == "transactions":
                return self.json(200, self.app.lookup_transaction(parts[2], parts[4]))
            if len(parts) == 5 and parts[:2] == ["api", "session"] and parts[3] == "candidates":
                return self.json(200, self.app.browse_candidate(parts[2], parts[4]))
            return self.json(404, {"error": "not found"})
        except Exception as exc:
            return self.json(400, {"error": str(exc)})
    def do_POST(self):
        try:
            parts = [x for x in urlparse(self.path).path.split("/") if x]
            body = self.body()
            if parts == ["api", "session"]:
                return self.json(201, self.app.create(body.get("task_id"), body.get("stage", "recommendation"), body.get("session_id")))
            if len(parts) == 4 and parts[:2] == ["api", "session"]:
                if parts[3] == "search":
                    return self.json(201, self.app.search(parts[2], body.get("query")))
                if parts[3] == "browse":
                    return self.json(201, self.app.browse_candidate(parts[2], body.get("candidate_id")))
                if parts[3] == "ranking":
                    return self.json(201, self.app.add_ranking(parts[2], body))
                if parts[3] == "preference":
                    return self.json(201, self.app.add_event(parts[2], "recommendation", body))
                if parts[3] == "prepare":
                    return self.json(201, self.app.prepare_transaction(parts[2], body))
                if parts[3] == "confirm":
                    return self.json(201, self.app.confirm_transaction(parts[2], body))
                return self.json(201, self.app.add_event(parts[2], parts[3], body))
            return self.json(404, {"error": "not found"})
        except Exception as exc:
            return self.json(400, {"error": str(exc)})

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--benchmark-dir", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--stage-isolated-disclosure", action="store_true",
                    help="Hide execution workflow capabilities from recommendation-stage sessions.")
    ap.add_argument("--soft-recommendation-commitment", action="store_true",
                    help="Expose only weak freshness evidence during recommendation while keeping full commitment data for execution.")
    args = ap.parse_args()
    bench_dir = Path(args.benchmark_dir)
    tasks_path = bench_dir / "tasks.json"
    doc = json.loads(tasks_path.read_text(encoding="utf-8"))
    detail_path = bench_dir / "details.full.json"
    detail_doc = json.loads(detail_path.read_text(encoding="utf-8")) if detail_path.exists() else {}
    full_path = bench_dir / "tasks.full.json"
    full_doc = json.loads(full_path.read_text(encoding="utf-8")) if full_path.exists() else doc
    tasks = full_doc["tasks"]
    screen_tasks = doc["tasks"]
    hard_mode = bool(doc.get("task_bank_policy", {}).get("hard_mode") or "hard" in str(doc.get("benchmark_id", "")).lower())
    Handler.app = Lite(tasks, hard_mode=hard_mode, screen_tasks=screen_tasks,
                       detail_store=detail_doc.get("tasks", {}),
                       stage_isolated_disclosure=args.stage_isolated_disclosure,
                       soft_recommendation_commitment=args.soft_recommendation_commitment)
    Handler.app.benchmark_id = full_doc.get("benchmark_id", doc.get("benchmark_id", "AAO-Bench-WebMall-v3"))
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"AAO WebMall Lite ready at http://{args.host}:{args.port}; private labels are not loaded")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

if __name__ == "__main__":
    main()




