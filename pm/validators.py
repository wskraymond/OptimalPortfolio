"""Programmatic checks against the current decision artifact."""

VALID_ACTIONS = {"buy", "hold", "reduce", "remove"}


def verify_decision(contract, artifact, inputs, artifact_version, expected_version):
    defects = []
    checks = []
    payload = artifact
    cards = payload.get("decision_cards") or []
    holdings = inputs["holdings"]["holdings"]
    tickers = [row["ticker"] for row in holdings]
    valuations = (inputs.get("valuations") or {}).get("valuations") or {}
    risk = inputs.get("risk") or {}
    tolerance = float(contract.get("weight_sum_tolerance") or 0.5)

    def add_check(name, passed, detail):
        checks.append({
            "name": name,
            "passed": bool(passed),
            "detail": detail,
            "artifact_version": artifact_version,
        })

    version_ok = artifact_version == expected_version
    add_check("artifact_version_current", version_ok, f"checked {artifact_version}, expected {expected_version}")
    if not version_ok:
        defects.append(_defect("stale_artifact", "Verifier was given a stale artifact version.", blocked=False))

    missing_cards = [t for t in tickers if t not in {c.get("ticker") for c in cards}]
    add_check("all_holdings_have_cards", not missing_cards, "missing: " + ",".join(missing_cards) if missing_cards else "all holdings present")
    if missing_cards:
        defects.append(_defect("missing_cards", "Decision cards missing for: " + ", ".join(missing_cards)))

    bad_actions = [c.get("ticker") for c in cards if c.get("action") not in VALID_ACTIONS]
    add_check("actions_valid", not bad_actions, "invalid actions: " + ",".join(bad_actions) if bad_actions else "actions valid")
    if bad_actions:
        defects.append(_defect("invalid_action", "Invalid action on: " + ", ".join(bad_actions)))

    weight_sum = sum(float(c.get("suggested_weight_pct") or 0) for c in cards)
    weights_ok = abs(weight_sum - 100.0) <= tolerance
    add_check("weights_sum_100", weights_ok, f"suggested weights sum to {weight_sum:.2f}")
    if not weights_ok:
        defects.append(_defect("weights_sum", f"Suggested weights sum to {weight_sum:.2f}, not 100."))

    missing_val_data = [t for t in tickers if t not in valuations]
    unavailable = [
        t for t in tickers
        if t in valuations and (valuations[t] or {}).get("fair_value") is None
    ]
    missing_val_card = [c.get("ticker") for c in cards if not c.get("valuation")]
    live = contract.get("data_source") == "cassandra_free_data"
    add_check(
        "valuation_cited",
        not missing_val_data and not missing_val_card and (live or not unavailable),
        "missing data: " + ",".join(missing_val_data) + "; unavailable: " + ",".join(unavailable) + "; missing cards: " + ",".join(str(x) for x in missing_val_card),
    )
    if missing_val_data or (unavailable and not live):
        blocked_tickers = missing_val_data or unavailable
        defects.append(_defect(
            "missing_valuation",
            "Valuation is missing for " + ", ".join(blocked_tickers) + ". The run cannot invent a fair value.",
            blocked=True,
            tickers=blocked_tickers,
        ))
    elif missing_val_card:
        defects.append(_defect("valuation_not_cited", "Cards omit valuation for: " + ", ".join(missing_val_card)))
    elif unavailable and live:
        add_check("valuation_unavailable_recorded", True, "unavailable without invention: " + ",".join(unavailable))

    missing_risk_data = [t for t in tickers if t not in risk]
    missing_risk_card = [c.get("ticker") for c in cards if c.get("monthly_risk_pct") is None]
    add_check(
        "monthly_risk_cited",
        not missing_risk_data and not missing_risk_card,
        "missing risk data or card fields",
    )
    if missing_risk_data:
        defects.append(_defect("missing_risk", "Monthly risk could not be computed for: " + ", ".join(missing_risk_data), blocked=True))
    elif missing_risk_card:
        defects.append(_defect("risk_not_cited", "Cards omit monthly risk for: " + ", ".join(str(t) for t in missing_risk_card)))

    missing_thesis = [c.get("ticker") for c in cards if "thesis_changed" not in c]
    add_check("thesis_flag_present", not missing_thesis, "missing thesis flag: " + ",".join(str(t) for t in missing_thesis) if missing_thesis else "present")
    if missing_thesis:
        defects.append(_defect("thesis_flag_missing", "Cards omit thesis_changed for: " + ", ".join(str(t) for t in missing_thesis)))

    portfolio = payload.get("portfolio") or {}
    needed = ("current_risk_large", "sell_or_reduce", "rebalance_cadence", "rebalance_size_pct")
    missing_port = [k for k in needed if portfolio.get(k) is None]
    add_check("portfolio_questions_answered", not missing_port, "missing: " + ",".join(missing_port) if missing_port else "answered")
    if missing_port:
        defects.append(_defect("portfolio_incomplete", "Portfolio section missing: " + ", ".join(missing_port)))

    add_check("no_trades", payload.get("trades_placed") is not True, "trades_placed is false")
    add_check("holdings_untouched", payload.get("holdings_overwritten") is not True, "holdings_overwritten is false")
    source_ok = payload.get("data_source") in ("sample", "cassandra_free_data")
    add_check("known_data_source", source_ok, "data_source is " + str(payload.get("data_source")))
    if not source_ok:
        defects.append(_defect("unknown_data_source", "Decision artifact data_source is not sample or cassandra_free_data."))

    blocked = any(d.get("blocked") for d in defects)
    return {
        "passed": not defects,
        "blocked": blocked,
        "artifact_version": artifact_version,
        "checks": checks,
        "defects": defects,
    }


def _defect(code, message, blocked=False, tickers=None):
    return {
        "code": code,
        "message": message,
        "blocked": blocked,
        "tickers": tickers or [],
    }


def defect_signature(defects):
    return tuple(sorted((d.get("code"), tuple(d.get("tickers") or [])) for d in defects))
