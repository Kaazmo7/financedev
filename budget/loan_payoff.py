"""
Avalanche vs. snowball debt payoff simulation. Pure functions, no Django imports, so this
is easy to unit test and to reuse (e.g. from a management command) later.
"""
from decimal import ROUND_HALF_UP, Decimal

TWO_PLACES = Decimal("0.01")


def simulate_payoff(loans, extra_payment: Decimal, strategy: str, max_months: int = 600) -> dict:
    """
    loans: iterable of dicts with keys: name, balance, apr (percent, e.g. 5.5), min_payment.
    strategy: "avalanche" (highest APR first) or "snowball" (smallest balance first).
    extra_payment: additional amount applied on top of minimums each month, directed by
        strategy priority order and cascaded to the next loan once one is paid off.

    Returns: {
        "total_months": int,
        "total_interest": Decimal,
        "payoff_order": [(loan_name, month_paid_off), ...],
        "hit_max_months": bool,  # True if debt-free wasn't reached within max_months
    }
    """
    extra_payment = Decimal(extra_payment)
    states = [
        {
            "name": loan["name"],
            "balance": Decimal(loan["balance"]),
            "apr": Decimal(loan["apr"] or 0),
            "min_payment": Decimal(loan["min_payment"] or 0),
        }
        for loan in loans
        if Decimal(loan["balance"]) > 0
    ]

    if not states:
        return {
            "total_months": 0,
            "total_interest": Decimal("0.00"),
            "payoff_order": [],
            "hit_max_months": False,
        }

    if strategy == "avalanche":
        sort_key = lambda s: (-s["apr"], s["name"])
    elif strategy == "snowball":
        sort_key = lambda s: (s["balance"], s["name"])
    else:
        raise ValueError(f"Unknown strategy: {strategy!r}")

    total_interest = Decimal("0.00")
    paid_off = set()
    payoff_order = []
    month = 0

    while any(s["balance"] > 0 for s in states) and month < max_months:
        month += 1

        # 1. Accrue a month of interest on every remaining balance.
        for s in states:
            if s["balance"] > 0:
                interest = (s["balance"] * s["apr"] / Decimal(100) / Decimal(12)).quantize(
                    TWO_PLACES, rounding=ROUND_HALF_UP
                )
                s["balance"] += interest
                total_interest += interest

        # 2. Minimum payments freed from already-paid-off loans become extra this month.
        freed = sum((s["min_payment"] for s in states if s["balance"] <= 0), Decimal("0.00"))
        pool = extra_payment + freed

        # 3. Pay the minimum on every still-active loan.
        active = [s for s in states if s["balance"] > 0]
        for s in active:
            s["balance"] -= min(s["min_payment"], s["balance"])

        # 4. Direct the extra pool at the priority-ordered target, cascading as loans clear.
        for s in sorted(active, key=sort_key):
            if pool <= 0 or s["balance"] <= 0:
                continue
            pay = min(pool, s["balance"])
            s["balance"] -= pay
            pool -= pay

        # 5. Record anything that hit zero this month.
        for s in states:
            if s["balance"] <= 0 and s["name"] not in paid_off:
                paid_off.add(s["name"])
                payoff_order.append((s["name"], month))

    hit_max_months = month >= max_months and any(s["balance"] > 0 for s in states)

    return {
        "total_months": month,
        "total_interest": total_interest.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        "payoff_order": payoff_order,
        "hit_max_months": hit_max_months,
    }
