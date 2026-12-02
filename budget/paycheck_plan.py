"""
Monthly paycheck plan math. Pure functions, no Django imports.

Take-home pay is split up front into buckets. Each bucket is a dollar amount or a percent
of take-home. Spouse income is a separate "bonus" pot that is split the same way.
"""
from decimal import ROUND_HALF_UP, Decimal

TWO_PLACES = Decimal("0.01")

# (model field name, label). Each name also has a "<name>_is_percent" field on the model.
BUCKETS = [
    ("bills", "Bills & fixed costs"),
    ("spending", "Spending"),
    ("extra_loan", "Extra loan payment"),
    ("roth", "Roth IRA"),
    ("taxable", "Taxable investing"),
    ("emergency", "Emergency fund"),
]


def _decimal(value) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def allocate(income, buckets) -> dict:
    """
    Split income into buckets.

    buckets: iterable of (label, value, is_percent). A percent bucket is value% of income.
    Returns rows ({label, amount, percent of income}), allocated, unallocated (negative
    when the buckets add up to more than the income), and over (True past 100%).
    The over check uses unrounded amounts, so 50% + 50% is never over by a rounding cent.
    """
    income = _decimal(income)
    rows = []
    total = Decimal("0")
    for label, value, is_percent in buckets:
        value = _decimal(value)
        amount = income * value / Decimal("100") if is_percent else value
        total += amount
        percent = None
        if income > 0:
            percent = (amount / income * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        rows.append({"label": label, "amount": _money(amount), "percent": percent})
    return {
        "rows": rows,
        "allocated": _money(total),
        "unallocated": _money(income - total),
        "over": total > income,
    }


def roth_annual(monthly, limit) -> dict:
    """
    A monthly Roth contribution annualized (x12) against the year's limit.
    remaining is room left under the limit, over_by is how far past it; at most one is
    nonzero. Both are None when no limit is on file (limit is None).
    """
    annual = _money(_decimal(monthly) * 12)
    if limit is None:
        return {"annual": annual, "limit": None, "remaining": None, "over_by": None}
    gap = _money(_decimal(limit) - annual)
    zero = Decimal("0.00")
    return {"annual": annual, "limit": limit, "remaining": max(gap, zero), "over_by": max(-gap, zero)}
