"""Persist contract, state, artifacts, verdicts, work orders, and trace."""
import hashlib
import json
import os
import time
import uuid


def _atomic_write(path, text):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def canonical_json(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def artifact_version(payload):
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]


class RunStore:
    def __init__(self, runs_dir, run_id):
        self.runs_dir = os.path.abspath(runs_dir)
        self.run_id = run_id
        self.run_dir = os.path.join(self.runs_dir, run_id)
        self.artifacts_dir = os.path.join(self.run_dir, "artifacts")
        self.verdicts_dir = os.path.join(self.run_dir, "verdicts")
        self.work_orders_dir = os.path.join(self.run_dir, "work_orders")

    def create(self, contract):
        os.makedirs(self.artifacts_dir, exist_ok=True)
        os.makedirs(self.verdicts_dir, exist_ok=True)
        os.makedirs(self.work_orders_dir, exist_ok=True)
        _atomic_write(os.path.join(self.run_dir, "contract.json"), json.dumps(contract, indent=2) + "\n")
        state = {
            "run_id": self.run_id,
            "phase": "created",
            "attempt": 0,
            "tool_calls": 0,
            "terminal_state": None,
            "strategies_used": [],
            "nodes": {},
            "current_decision_version": None,
            "verified_version": None,
        }
        self.save_state(state)
        self.append_trace("run_created", {"contract_job": contract.get("job"), "scenario": contract.get("scenario")})
        return state

    def load_contract(self):
        with open(os.path.join(self.run_dir, "contract.json"), encoding="utf-8") as f:
            return json.load(f)

    def load_state(self):
        with open(os.path.join(self.run_dir, "state.json"), encoding="utf-8") as f:
            return json.load(f)

    def save_state(self, state):
        _atomic_write(os.path.join(self.run_dir, "state.json"), json.dumps(state, indent=2) + "\n")

    def artifact_path(self, name):
        if not name or name != os.path.basename(name) or name in (".", ".."):
            raise ValueError("artifact name must be a single path segment")
        path = os.path.abspath(os.path.join(self.artifacts_dir, name))
        if not path.startswith(self.artifacts_dir + os.sep):
            raise ValueError("artifact path escaped the run directory")
        return path

    def write_artifact(self, name, payload):
        path = self.artifact_path(name)
        version = artifact_version(payload)
        record = {"name": name, "version": version, "payload": payload}
        _atomic_write(path, json.dumps(record, indent=2) + "\n")
        self.append_trace("artifact_written", {"name": name, "version": version})
        return version

    def read_artifact(self, name):
        path = self.artifact_path(name)
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def write_verdict(self, attempt, verdict):
        path = os.path.join(self.verdicts_dir, f"attempt-{attempt}.json")
        _atomic_write(path, json.dumps(verdict, indent=2) + "\n")
        self.append_trace("verdict", {"attempt": attempt, "passed": verdict.get("passed"), "version": verdict.get("artifact_version")})

    def write_work_order(self, attempt, work_order):
        path = os.path.join(self.work_orders_dir, f"attempt-{attempt}.json")
        _atomic_write(path, json.dumps(work_order, indent=2) + "\n")
        self.append_trace("work_order", {"attempt": attempt, "defect_count": len(work_order.get("defects", []))})

    def append_trace(self, event, data=None):
        os.makedirs(self.run_dir, exist_ok=True)
        line = {"ts": time.time(), "event": event, "data": data or {}}
        with open(os.path.join(self.run_dir, "trace.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=True) + "\n")


def new_run_id():
    return time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]


def list_runs(runs_dir):
    if not os.path.isdir(runs_dir):
        return []
    rows = []
    for name in sorted(os.listdir(runs_dir), reverse=True):
        state_path = os.path.join(runs_dir, name, "state.json")
        if os.path.isfile(state_path):
            with open(state_path, encoding="utf-8") as f:
                state = json.load(f)
            rows.append({
                "run_id": name,
                "terminal_state": state.get("terminal_state"),
                "scenario": state.get("scenario"),
                "attempt": state.get("attempt"),
            })
    return rows
