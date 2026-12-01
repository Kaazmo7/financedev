"""
Avalanche vs. snowball debt payoff simulation. Pure functions, no Django imports, so this
is easy to unit test and to reuse (e.g. from a management command) later.

simulate_payoff is the account-based summary used by the existing Loan Payoff page.
plan_payoff is the student-loan planner: a month-by-month schedule, payoff dates, and an
error (instead of an open-ended loop) when the payment never covers the interest.
"""
from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

TWO_PLACES = Decimal("0.01")
# A real plan finishes well inside this. Past it, stop with an error instead of spinning.
MAX_MONTHS = 600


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


def _money(value) -> Decimal:
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _decimal(value) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    last_day = monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def _loan_parts(loan):
    if isinstance(loan, dict):
        name = loan["name"]
        balance = loan["balance"]
        apr = loan.get("apr") or 0
        minimum = loan.get("min_payment", loan.get("minimum_payment")) or 0
    else:
        name = loan.name
        balance = loan.balance
        apr = getattr(loan, "apr", None) or 0
        minimum = getattr(loan, "minimum_payment", None)
        if minimum is None:
            minimum = getattr(loan, "min_payment", None) or 0
    return name, _money(balance), _decimal(apr), _money(minimum)


def _empty_plan():
    return {
        "error": None,
        "months": 0,
        "payoff_date": None,
        "total_interest": Decimal("0.00"),
        "loan_payoffs": [],
        "schedule": [],
    }


def _failed(message):
    plan = _empty_plan()
    plan["error"] = message
    plan["months"] = None
    plan["total_interest"] = None
    return plan


def plan_payoff(loans, extra_monthly, strategy, start=None) -> dict:
    """
    Month-by-month payoff plan.

    loans: iterable of dicts or objects with name, balance, apr (percent, e.g. 6.53),
        and min_payment or minimum_payment.
    extra_monthly: dollars paid on top of the minimums every month.
    strategy: "avalanche" (highest APR first) or "snowball" (smallest balance first).
    start: the date the plan is counted from. Month 1 is one month later. Defaults to today.

    Interest each month is balance * APR/100/12, rounded half-up to the cent. The monthly
    budget is every loan's minimum plus extra_monthly, and it stays that size: minimums are
    paid first, then whatever is left — including a loan's minimum once that loan is paid
    off, and any leftover when a final minimum is bigger than the balance — goes to the
    next loan in strategy order.

    If a month's interest is greater than or equal to the budget, the balance cannot fall.
    The result's "error" is set and "schedule" is empty. The function does not keep going.
    """
    if strategy == "avalanche":
        def priority(loan):
            return (-loan["apr"], loan["name"])
    elif strategy == "snowball":
        def priority(loan):
            return (loan["sort_balance"], loan["name"])
    else:
        raise ValueError(f"Unknown strategy: {strategy!r}")

    extra = _money(extra_monthly)
    if extra < 0:
        raise ValueError("extra_monthly cannot be negative")

    states = []
    for loan in loans:
        name, balance, apr, minimum = _loan_parts(loan)
        if balance <= 0:
            continue
        states.append({
            "name": name,
            "balance": balance,
            "apr": apr,
            "min_payment": minimum,
            "interest_paid": Decimal("0.00"),
            "payoff_month": None,
            "payoff_date": None,
        })

    if not states:
        return _empty_plan()

    # Paid-off loans keep contributing their minimum, so the budget does not shrink.
    monthly_budget = extra + sum((loan["min_payment"] for loan in states), Decimal("0.00"))
    start = start or date.today()
    schedule = []
    total_interest = Decimal("0.00")
    month = 0

    while any(loan["balance"] > 0 for loan in states):
        month += 1
        if month > MAX_MONTHS:
            return _failed(
                "These payments do not pay the loans off within 50 years. "
                "The monthly amount is not covering the interest."
            )

        month_interest = Decimal("0.00")
        for loan in states:
            loan["month_interest"] = Decimal("0.00")
            loan["month_payment"] = Decimal("0.00")
            if loan["balance"] <= 0:
                continue
            interest = (loan["balance"] * loan["apr"] / Decimal("100") / Decimal("12")).quantize(
                TWO_PLACES, rounding=ROUND_HALF_UP
            )
            loan["balance"] += interest
            loan["interest_paid"] += interest
            loan["month_interest"] = interest
            month_interest += interest
            loan["sort_balance"] = loan["balance"]
        total_interest += month_interest

        if monthly_budget <= month_interest:
            return _failed(
                f"A payment of ${monthly_budget:.2f} does not cover ${month_interest:.2f} "
                "of interest this month, so the balance never falls. Raise the extra "
                "payment or the minimums."
            )

        active = [loan for loan in states if loan["balance"] > 0]
        pool = monthly_budget
        for loan in active:
            pay = min(loan["min_payment"], loan["balance"])
            loan["balance"] -= pay
            loan["month_payment"] += pay
            pool -= pay

        for loan in sorted(active, key=priority):
            if pool <= 0:
                break
            if loan["balance"] <= 0:
                continue
            pay = min(pool, loan["balance"])
            loan["balance"] -= pay
            loan["month_payment"] += pay
            pool -= pay

        when = _add_months(start, month)
        for loan in states:
            if loan["balance"] <= 0 and loan["payoff_month"] is None:
                loan["balance"] = Decimal("0.00")
                loan["payoff_month"] = month
                loan["payoff_date"] = when

        schedule.append({
            "month": month,
            "date": when,
            "interest": month_interest,
            "payment": sum((loan["month_payment"] for loan in states), Decimal("0.00")),
            "balance": sum((loan["balance"] for loan in states), Decimal("0.00")),
            "loans": [
                {
                    "name": loan["name"],
                    "interest": loan["month_interest"],
                    "payment": loan["month_payment"],
                    "balance": loan["balance"],
                }
                for loan in states
            ],
        })

    loan_payoffs = sorted(
        (
            {
                "name": loan["name"],
                "month": loan["payoff_month"],
                "payoff_date": loan["payoff_date"],
                "interest": loan["interest_paid"],
            }
            for loan in states
        ),
        key=lambda row: (row["month"], row["name"]),
    )
    return {
        "error": None,
        "months": month,
        "payoff_date": _add_months(start, month),
        "total_interest": total_interest,
        "loan_payoffs": loan_payoffs,
        "schedule": schedule,
    }
