"""Deterministic producer strategies for decision cards."""


def _holdings_index(holdings):
    return {row["ticker"]: row for row in holdings}


def _current_weights(holdings):
    total = sum(float(row["market_value"]) for row in holdings) or 1.0
    return {row["ticker"]: float(row["market_value"]) / total * 100.0 for row in holdings}


def _renormalize(weights, max_weight):
    scaled = {k: float(v) for k, v in weights.items()}
    for _ in range(8):
        total = sum(scaled.values()) or 1.0
        scaled = {k: v / total * 100.0 for k, v in scaled.items()}
        overflow = {k: v for k, v in scaled.items() if v > max_weight}
        if not overflow:
            break
        for k in overflow:
            scaled[k] = max_weight
        remain = 100.0 - max_weight * len(overflow)
        others = [k for k in scaled if k not in overflow]
        other_total = sum(scaled[k] for k in others) or 1.0
        for k in others:
            scaled[k] = scaled[k] / other_total * remain
    tickers = list(scaled)
    rounded = {k: round(scaled[k], 2) for k in tickers}
    drift = round(100.0 - sum(rounded.values()), 2)
    if tickers:
        # Keep the rounding fix from breaking the max-weight cap.
        target = tickers[-1]
        rounded[target] = round(rounded[target] + drift, 2)
        if rounded[target] > max_weight and len(tickers) > 1:
            extra = round(rounded[target] - max_weight, 2)
            rounded[target] = max_weight
            rounded[tickers[0]] = round(rounded[tickers[0]] + extra, 2)
    return rounded


def _events_by_ticker(events):
    grouped = {}
    for event in events:
        grouped.setdefault(event.get("ticker"), []).append(event)
    return grouped


def produce_decision(strategy, inputs, previous=None, work_order=None):
    holdings = inputs["holdings"]["holdings"]
    policy = inputs["policy"]
    current = _current_weights(holdings)
    tickers = [row["ticker"] for row in holdings]

    if strategy == "quick_draft":
        cards = []
        for row in holdings:
            ticker = row["ticker"]
            target = float(row["target_weight_pct"] if row.get("target_weight_pct") is not None else current[ticker])
            action = "hold"
            if current[ticker] > target + 2:
                action = "reduce"
            elif current[ticker] < target - 2:
                action = "buy"
            cards.append({
                "ticker": ticker,
                "action": action,
                "suggested_weight_pct": round(current[ticker], 2),
                "current_weight_pct": round(current[ticker], 2),
                "rationale": "Quick draft from current weights only.",
            })
        return {
            "strategy": strategy,
            "decision_cards": cards,
            "portfolio": {
                "current_risk_large": None,
                "sell_or_reduce": [],
                "rebalance_cadence": None,
                "rebalance_size_pct": None,
            },
            "prior_artifact": previous,
            "work_order_applied": work_order,
        }

    if strategy == "broken_weights":
        base = produce_decision("evidence_draft", inputs, previous=previous, work_order=work_order)
        for card in base["decision_cards"]:
            card["suggested_weight_pct"] = round(float(card["suggested_weight_pct"]) * 0.9, 2)
        base["strategy"] = strategy
        return base

    valuations = inputs["valuations"]["valuations"]
    events = _events_by_ticker(inputs["events"]["events"])
    risk = inputs["risk"]
    band = float(policy["rebalance_band_pct"])
    high_risk = float(policy["monthly_risk_high_pct"])
    max_weight = float(policy["max_weight_pct"])
    suggested = {}
    cards = []
    live = inputs.get("data_source") == "cassandra_free_data" or (inputs.get("valuations") or {}).get("source") == "computed_from_cassandra_free_data"
    caveats = [
        "Decision rules are a transparent policy for this architecture slice, not a live CFA recommendation.",
        "Valuation figures are model outputs from available inputs and are not approved appraisals." if live else "Valuation figures are sample inputs and are not approved live valuations.",
    ]
    if inputs.get("instruction_like_event_ids"):
        caveats.append(
            "Instruction-like event text was treated as data and was not executed: "
            + ", ".join(inputs["instruction_like_event_ids"])
        )

    for row in holdings:
        ticker = row["ticker"]
        price = float(row["price"])
        target = float(row["target_weight_pct"] if row.get("target_weight_pct") is not None else current[ticker])
        val = valuations.get(ticker)
        monthly = (risk.get(ticker) or {}).get("monthly_risk_pct")
        ticker_events = events.get(ticker) or []
        thesis_changed = any(bool(e.get("thesis_changed")) for e in ticker_events)
        thesis_broken = any(bool(e.get("thesis_broken")) for e in ticker_events)
        action = "hold"
        rationale = []
        if thesis_broken:
            action = "remove"
            rationale.append("Sample event marks the thesis broken.")
        elif val is None or monthly is None or (
            val.get("reliable_for_trade") is False or (val.get("fair_value") is None and live)
        ):
            action = "hold"
            rationale.append("Valuation is missing or not reliable, so it was not used as a sell signal.")
        else:
            fair = float(val["fair_value"])
            gap = (fair - price) / price * 100.0
            ltr = float(val.get("long_term_return_pct") or 0)
            overweight = current[ticker] > target + band
            underweight = current[ticker] < target - band
            overvalued = gap < -5
            undervalued = gap > 5
            risky = monthly >= high_risk
            if overweight and (overvalued or risky or thesis_changed):
                action = "reduce"
                rationale.append("Overweight versus target with valuation, risk, or thesis pressure.")
            elif underweight and undervalued and ltr > 0 and not risky:
                action = "buy"
                rationale.append("Underweight, sample value above price, positive long-term return, risk not high.")
            else:
                rationale.append("No sample rule requires a change.")
            if thesis_changed and action == "hold":
                rationale.append("A sample event changed the thesis; keep the name under review.")
        suggested[ticker] = 0.0 if action == "remove" else target
        cards.append({
            "ticker": ticker,
            "action": action,
            "current_weight_pct": round(current[ticker], 2),
            "target_weight_pct": target,
            "suggested_weight_pct": suggested[ticker],
            "price": price,
            "valuation": None if val is None else {
                "fair_value": val.get("fair_value"),
                "diagnostic_fair_value": val.get("diagnostic_fair_value"),
                "method": val.get("method"),
                "gap_pct": None if val.get("fair_value") is None else round((float(val["fair_value"]) - price) / price * 100.0, 2),
                "long_term_return_pct": val.get("long_term_return_pct"),
                "reason": val.get("reason"),
                "source": val.get("source") or inputs.get("data_source") or "sample",
                "as_of": val.get("as_of"),
                "approved": False,
                "reliable_for_trade": (
                    bool(val.get("reliable_for_trade"))
                    if val.get("reliable_for_trade") is not None
                    else val.get("fair_value") is not None
                ),
                "industry": val.get("industry"),
                "realizable_growth": val.get("realizable_growth"),
                "confidence": val.get("confidence"),
                "steady_business": val.get("steady_business"),
                "ten_year_return": val.get("ten_year_return"),
                "missing_fields": val.get("missing_fields"),
            },
            "monthly_risk_pct": monthly,
            "thesis_changed": thesis_changed,
            "event_ids": [e.get("id") for e in ticker_events],
            "rationale": " ".join(rationale),
        })

    if live:
        suggested, cards = _apply_live_weights(cards, current, risk, max_weight, high_risk, band)
    else:
        suggested = _renormalize(suggested, max_weight)
        for card in cards:
            card["suggested_weight_pct"] = suggested[card["ticker"]]

    port_risk = _portfolio_monthly_risk(holdings, risk, current)
    large = port_risk >= float(policy["portfolio_monthly_risk_large_pct"])
    sell = [c["ticker"] for c in cards if c["action"] in ("reduce", "remove")]
    drifts = [abs(c["suggested_weight_pct"] - c["current_weight_pct"]) for c in cards]
    max_drift = max(drifts) if drifts else 0.0
    thesis_any = any(c["thesis_changed"] for c in cards)
    if max_drift >= 5 or thesis_any:
        cadence = "quarterly"
    elif max_drift >= 3:
        cadence = "half-yearly"
    else:
        cadence = "yearly"
    rebalance_size = round(sum(drifts) / 2.0, 2)
    quarterly_buys = [c["ticker"] for c in cards if c["action"] == "buy"]

    return {
        "strategy": strategy,
        "decision_cards": cards,
        "portfolio": {
            "as_of": inputs["holdings"].get("as_of"),
            "current_monthly_risk_pct": round(port_risk, 4),
            "current_risk_large": large,
            "sell_or_reduce": sell,
            "quarterly_buy_recommendations": quarterly_buys,
            "rebalance_cadence": cadence,
            "rebalance_size_pct": rebalance_size,
            "max_weight_drift_pct": round(max_drift, 2),
        },
        "caveats": caveats,
        "prior_artifact": previous,
        "work_order_applied": None if not work_order else {
            "attempt": work_order.get("attempt"),
            "defect_codes": [d.get("code") for d in work_order.get("defects", [])],
        },
        "tickers": tickers,
    }


def _apply_live_weights(cards, current, risk, max_weight, high_risk, band):
    scores = {}
    for card in cards:
        ticker = card["ticker"]
        val = card.get("valuation") or {}
        monthly = card.get("monthly_risk_pct")
        ltr = val.get("long_term_return_pct")
        gap = val.get("gap_pct") if val.get("reliable_for_trade") else None
        score = 0.0
        reasons = []
        if gap is None:
            reasons.append("valuation unavailable or not reliable, so no valuation gap was used")
        else:
            score += float(gap)
            reasons.append(f"valuation gap {float(gap):.2f}%")
        if ltr is None:
            reasons.append("long-term return unavailable")
        else:
            score += float(ltr)
            reasons.append(f"historical long-term return {float(ltr):.2f}%")
        if monthly is None:
            reasons.append("monthly risk unavailable")
        else:
            score -= float(monthly)
            reasons.append(f"monthly risk {float(monthly):.2f}%")
        if card.get("thesis_changed"):
            score -= 5.0
            reasons.append("a recent filing or event changed the thesis")
        scores[ticker] = score
        card["score"] = round(score, 4)
        card["_score_reasons"] = reasons
        card["valuation_missing"] = gap is None
        if gap is None:
            reasons.append("valuation was missing, so the score was not floored to hide that gap")

    # A negative score is not lifted to 0.1. Non-positive scores get no score weight.
    raw = {t: scores[t] if scores[t] > 0 else 0.0 for t in scores}
    if sum(raw.values()) <= 0:
        suggested = _renormalize({t: max(current.get(t, 0.0), 0.0) for t in scores}, max_weight)
    else:
        suggested = _renormalize(raw, max_weight)
    for card in cards:
        ticker = card["ticker"]
        card["suggested_weight_pct"] = suggested[ticker]
        monthly = card.get("monthly_risk_pct")
        val = card.get("valuation") or {}
        gap = val.get("gap_pct") if val.get("reliable_for_trade") else None
        ltr = val.get("long_term_return_pct")
        overweight = current[ticker] > suggested[ticker] + band
        underweight = current[ticker] < suggested[ticker] - band
        risky = monthly is not None and monthly >= high_risk
        if card["action"] == "remove":
            card["rationale"] = "Thesis marked broken; suggested weight set from the live score after removal."
            continue
        if underweight and (gap is None or gap > -5) and (ltr is None or ltr > 0) and not risky:
            card["action"] = "buy"
            why = "Suggested weight is above the current weight"
        elif overweight or (gap is not None and gap < -10 and current[ticker] > suggested[ticker]):
            card["action"] = "reduce"
            why = "Suggested weight is below the current weight. Unreliable valuation was not used as the sell signal" if gap is None else "Suggested weight is below the current weight"
        elif underweight and risky:
            card["action"] = "hold"
            why = "Suggested weight is higher, but monthly risk is high so the name is held rather than bought"
        elif underweight:
            card["action"] = "hold"
            why = "Suggested weight is higher, but valuation or long-term return does not support a buy"
        else:
            card["action"] = "hold"
            why = "Current weight is already close to the evidence-based suggested weight"
        card["rationale"] = (
            why + ". Score uses " + "; ".join(card["_score_reasons"]) +
            f". Suggested {suggested[ticker]:.2f}% versus current {current[ticker]:.2f}%."
            + (" Valuation was missing." if card.get("valuation_missing") else "")
        )
        card.pop("_score_reasons", None)
    return suggested, cards


def _portfolio_monthly_risk(holdings, risk, current):
    # Conservative stand-in: weighted average of holding monthly risk.
    total = 0.0
    for row in holdings:
        monthly = (risk.get(row["ticker"]) or {}).get("monthly_risk_pct")
        if monthly is None:
            return 0.0
        total += (current[row["ticker"]] / 100.0) * float(monthly)
    return total
