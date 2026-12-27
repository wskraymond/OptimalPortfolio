"""Workflow graph: node dependencies, versions, and branch invalidation."""

NODES = ("load", "risk", "valuation", "events", "draft", "verify", "package")

DEPENDENTS = {
    "load": ("risk", "valuation", "events", "draft", "verify", "package"),
    "risk": ("draft", "verify", "package"),
    "valuation": ("draft", "verify", "package"),
    "events": ("draft", "verify", "package"),
    "draft": ("verify", "package"),
    "verify": ("package",),
    "package": (),
}

INDEPENDENT_AFTER_LOAD = ("risk", "valuation", "events")


def init_nodes(store):
    state = store.load_state()
    state["nodes"] = {
        name: {"status": "pending", "artifact_version": None, "depends_on": []}
        for name in NODES
    }
    state["nodes"]["risk"]["depends_on"] = ["load"]
    state["nodes"]["valuation"]["depends_on"] = ["load"]
    state["nodes"]["events"]["depends_on"] = ["load"]
    state["nodes"]["draft"]["depends_on"] = ["risk", "valuation", "events"]
    state["nodes"]["verify"]["depends_on"] = ["draft"]
    state["nodes"]["package"]["depends_on"] = ["verify"]
    store.save_state(state)
    store.append_trace("graph_initialized", {"nodes": list(NODES), "independent_branches": list(INDEPENDENT_AFTER_LOAD)})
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
        if name in state["nodes"]:
            state["nodes"][name]["status"] = "invalidated"
    if state.get("terminal_state") == "accepted":
        state["terminal_state"] = None
        state["phase"] = "invalidated"
        state["verified_version"] = None
    store.save_state(state)
    store.append_trace("branch_invalidated", {"node": node_name, "reason": reason, "affected": affected})
    return state
