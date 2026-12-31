"""Interpret a stored ETF expense ratio as a decimal fraction.

The Fund model stores an annual percentage. yfinance ``netExpenseRatio`` is
also a percentage: GLD 0.40 means 0.40% a year. The older yahooquery writer
stored ``annualReportExpenseRatio`` as a decimal fraction: GLD 0.004.

A known source decides the unit. With no source, a value below 0.02 is kept
as a fraction and a value of 0.02 or more is read as percentage points. That
split matches the rows already stored for this portfolio and does not divide
a correctly stored fraction such as 0.004.
"""

PERCENT_SOURCES = ("yfinance", "netexpenseratio")
FRACTION_SOURCES = ("yahooquery", "annualreportexpenseratio")
UNKNOWN_PERCENT_FLOOR = 0.02


def expense_ratio_fraction(stored, source=None):
    """Return the annual expense ratio as a decimal fraction."""
    if stored is None or stored == "":
        return 0.0
    value = float(stored)
    if value == 0.0:
        return 0.0
    label = (source or "").strip().lower()
    if any(token in label for token in PERCENT_SOURCES):
        return value / 100.0
    if any(token in label for token in FRACTION_SOURCES):
        return value
    if abs(value) >= UNKNOWN_PERCENT_FLOOR:
        return value / 100.0
    return value
