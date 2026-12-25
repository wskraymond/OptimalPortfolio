"""Map a company onto industry models, including hybrids such as Tesla."""

# Yahoo industry / sector strings -> internal model family.
INDUSTRY_RULES = [
    ("finance", ("bank", "insurance", "capital markets", "asset management",
                 "financial", "credit services", "mortgage")),
    ("automobile", ("auto manufacturer", "auto parts", "auto ", "automobile",
                    "recreational vehicles")),
    ("technology", ("software", "semiconductor", "information technology",
                    "consumer electronics", "internet", "computer hardware",
                    "electronic", "communication equipment")),
    ("retail_consumer", ("discount store", "grocery", "retail", "apparel",
                         "restaurant", "beverage", "household", "packaged food",
                         "department store", "specialty retail", "consumer defensive",
                         "consumer cyclical")),
    ("energy", ("oil", "gas", "energy", "coal")),
    ("healthcare", ("drug", "biotech", "medical", "health", "pharma")),
    ("utilities", ("utilit",)),
    ("real_estate", ("reit", "real estate")),
    ("industrials", ("industrial", "aerospace", "machinery", "rail", "airline")),
]

# Known hybrids where the filing business is wider than the Yahoo industry label.
KNOWN_HYBRIDS = {
    "TSLA": ["automobile", "technology"],
}

HYBRID_KEYWORDS = {
    "technology": ("artificial intelligence", "software", "autonomous", "robotaxi",
                   "full self-driving", "cloud", "semiconductor"),
    "automobile": ("electric vehicle", "vehicles", "automotive"),
    "energy": ("energy storage", "solar", "megapack", "powerwall"),
    "finance": ("insurance", "financing", "credit"),
}


def _norm(text):
    return (text or "").strip().lower()


def families_from_labels(sector, industry):
    blob = f"{_norm(sector)} {_norm(industry)}"
    found = []
    for family, needles in INDUSTRY_RULES:
        if any(n in blob for n in needles):
            found.append(family)
    # Consumer cyclical alone is too broad to force retail if auto already matched.
    if "automobile" in found and "retail_consumer" in found:
        found = [f for f in found if f != "retail_consumer"]
    if "technology" in found and "retail_consumer" in found and "internet" in blob:
        found = [f for f in found if f != "retail_consumer"]
    return found or ["general"]


def classify(ticker, sector, industry, business_text=""):
    ticker = (ticker or "").upper()
    families = families_from_labels(sector, industry)
    reasons = []
    if families != ["general"]:
        reasons.append(
            f"Yahoo sector/industry: {sector or 'n/a'} / {industry or 'n/a'}."
        )
    else:
        reasons.append(
            "Yahoo sector/industry did not match a dedicated family; using the general framework."
        )

    text = _norm(business_text)
    mentioned = []
    if text:
        for family, words in HYBRID_KEYWORDS.items():
            hits = [w for w in words if w in text]
            # One casual mention of software or financing is not enough to change the model.
            if family not in families and len(hits) >= 2:
                mentioned.append(family)
        if mentioned:
            reasons.append(
                "Filing or business description also discusses: " + ", ".join(mentioned) + "."
            )

    known = KNOWN_HYBRIDS.get(ticker)
    if known:
        for family in known:
            if family not in families:
                families.append(family)
        reasons.append(
            "Tesla is treated as a hybrid: automobile manufacturing plus technology "
            "(software, autonomy, and energy), matching the workbook comparison of "
            "Toyota, GM, and Apple multiples."
        )

    for family in mentioned:
        if family not in families and family != "finance":
            # Do not silently turn an automaker into a bank because it offers financing.
            families.append(family)

    # Keep a stable order and drop duplicates.
    ordered = []
    for family in families:
        if family not in ordered:
            ordered.append(family)
    hybrid = len(ordered) > 1
    primary = ordered[0]
    return {
        "primary": primary,
        "families": ordered,
        "hybrid": hybrid,
        "label": " + ".join(ordered) if hybrid else primary,
        "reasons": reasons,
        "sector": sector,
        "industry": industry,
    }
