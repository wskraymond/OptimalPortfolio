"""Workflow graph for one typed ticker: retrieve, statements, analysis, valuation."""

NODES = ("retrieve", "store", "statements", "analyze", "valuation", "verify", "package")

DEPENDENTS = {
    "retrieve": ("store", "statements", "analyze", "valuation", "verify", "package"),
    "store": ("statements", "analyze", "valuation", "verify", "package"),
    "statements": ("analyze", "valuation", "verify", "package"),
    "analyze": ("verify", "package"),
    "valuation": ("verify", "package"),
    "verify": ("package",),
    "package": (),
}

MODE_NODES = {
    "retrieve": ("retrieve", "store", "verify", "package"),
    "statements": ("retrieve", "store", "statements", "analyze", "verify", "package"),
    "valuation": ("statements", "valuation", "verify", "package"),
}


def init_nodes(store, mode="retrieve"):
    state = store.load_state()
    active = MODE_NODES.get(mode) or MODE_NODES["retrieve"]
    state["nodes"] = {
        name: {"status": "pending" if name in active else "skipped", "artifact_version": None, "depends_on": []}
        for name in NODES
    }
    state["nodes"]["store"]["depends_on"] = ["retrieve"]
    state["nodes"]["statements"]["depends_on"] = ["store"] if mode != "valuation" else []
    state["nodes"]["analyze"]["depends_on"] = ["statements"]
    state["nodes"]["valuation"]["depends_on"] = ["statements"]
    state["nodes"]["verify"]["depends_on"] = [name for name in ("analyze", "valuation", "store") if name in active]
    state["nodes"]["package"]["depends_on"] = ["verify"]
    store.save_state(state)
    store.append_trace("graph_initialized", {"nodes": list(active), "mode": mode})
    return state


def mark_node(store, name, status, artifact_version=None):
    state = store.load_state()
    node = state["nodes"][name]
    node["status"] = status
    if artifact_version is not None:
        node["artifact_version"] = artifact_version
    store.save_state(state)
    store.append_trace("node_status", {"node": name, "status": status, "artifact_version": node.get("artifact_version")})
    return state


def invalidate_branch(store, node_name, reason):
    state = store.load_state()
    affected = [node_name] + list(DEPENDENTS.get(node_name, ()))
    for name in affected:
        if name in state["nodes"] and state["nodes"][name]["status"] != "skipped":
            state["nodes"][name]["status"] = "invalidated"
    if state.get("terminal_state") == "accepted":
        state["terminal_state"] = None
        state["phase"] = "invalidated"
        state["verified_version"] = None
    store.save_state(state)
    store.append_trace("branch_invalidated", {"node": node_name, "reason": reason, "affected": affected})
    return state
