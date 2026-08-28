import csv
import io
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import redirect, render

from .forms import CSVImportForm, LoanPayoffForm
from .loan_payoff import simulate_payoff
from .models import Account, Category, IncomeProfile, Transaction

GROUP_ORDER = [
    Category.GROUP_GIVING,
    Category.GROUP_NEEDS,
    Category.GROUP_WANTS,
    Category.GROUP_SAVINGS_DEBT,
]
GROUP_LABELS = dict(Category.GROUP_CHOICES)


def _parse_month(request):
    month_str = request.GET.get("month")
    today = date.today()
    if month_str:
        try:
            year, month = (int(part) for part in month_str.split("-"))
            return date(year, month, 1)
        except (ValueError, TypeError):
            pass
    return date(today.year, today.month, 1)


@login_required
def dashboard(request):
    period_start = _parse_month(request)
    last_day = monthrange(period_start.year, period_start.month)[1]
    period_end = date(period_start.year, period_start.month, last_day)

    income_profile = IncomeProfile.objects.filter(is_active=True).first()

    planned = {}
    if income_profile:
        planned = income_profile.budget_split()

    actual_rows = (
        Transaction.objects.filter(
            date__gte=period_start,
            date__lte=period_end,
            amount__lt=0,
            category__isnull=False,
        )
        .exclude(category__group=Category.GROUP_INCOME)
        .values("category__group")
        .annotate(total=Sum("amount"))
    )
    actual = {row["category__group"]: -row["total"] for row in actual_rows}

    budget_rows = []
    for group in GROUP_ORDER:
        planned_amt = planned.get(group, Decimal("0.00"))
        actual_amt = actual.get(group, Decimal("0.00"))
        remaining = planned_amt - actual_amt
        pct_used = (
            (actual_amt / planned_amt * 100) if planned_amt else (Decimal("100") if actual_amt else Decimal("0"))
        )
        budget_rows.append(
            {
                "group": group,
                "label": GROUP_LABELS[group],
                "planned": planned_amt,
                "actual": actual_amt,
                "remaining": remaining,
                "pct_used": pct_used,
            }
        )

    income_actual = (
        Transaction.objects.filter(
            date__gte=period_start, date__lte=period_end, amount__gt=0
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )

    accounts = Account.objects.all()
    assets_total = sum((a.balance for a in accounts if not a.is_liability), Decimal("0.00"))
    liabilities_total = sum((a.balance for a in accounts if a.is_liability), Decimal("0.00"))
    net_worth = assets_total - liabilities_total

    recent_transactions = Transaction.objects.select_related("account", "category").filter(
        date__gte=period_start, date__lte=period_end
    )[:15]

    context = {
        "period_start": period_start,
        "period_label": period_start.strftime("%B %Y"),
        "prev_month": _shift_month(period_start, -1),
        "next_month": _shift_month(period_start, 1),
        "income_profile": income_profile,
        "budget_rows": budget_rows,
        "income_actual": income_actual,
        "accounts": accounts,
        "assets_total": assets_total,
        "liabilities_total": liabilities_total,
        "net_worth": net_worth,
        "recent_transactions": recent_transactions,
    }
    return render(request, "budget/dashboard.html", context)


def _shift_month(d: date, delta: int) -> str:
    month = d.month - 1 + delta
    year = d.year + month // 12
    month = month % 12 + 1
    return f"{year:04d}-{month:02d}"


def _add_months(d: date, months: int) -> date:
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    last_day = monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


@login_required
def loan_payoff(request):
    form = LoanPayoffForm(request.GET or None)
    extra_payment = Decimal("0")
    if form.is_valid() and form.cleaned_data.get("extra_monthly_payment") is not None:
        extra_payment = form.cleaned_data["extra_monthly_payment"]

    loan_accounts = Account.objects.filter(account_type="loan", balance__gt=0)
    loans = [
        {
            "name": a.name,
            "balance": a.balance,
            "apr": a.interest_rate,
            "min_payment": a.minimum_payment,
        }
        for a in loan_accounts
    ]

    missing_inputs = [
        a.name for a in loan_accounts if a.interest_rate is None or a.minimum_payment is None
    ]

    today = date.today()
    results = {}
    for strategy in ("avalanche", "snowball"):
        sim = simulate_payoff(loans, extra_payment, strategy)
        sim["debt_free_date"] = _add_months(today, sim["total_months"]) if sim["total_months"] else None
        sim["payoff_order"] = [
            (name, month, _add_months(today, month)) for name, month in sim["payoff_order"]
        ]
        results[strategy] = sim

    interest_saved = results["snowball"]["total_interest"] - results["avalanche"]["total_interest"]
    months_saved = results["snowball"]["total_months"] - results["avalanche"]["total_months"]

    context = {
        "form": form,
        "extra_payment": extra_payment,
        "loan_accounts": loan_accounts,
        "missing_inputs": missing_inputs,
        "avalanche": results["avalanche"],
        "snowball": results["snowball"],
        "interest_saved": interest_saved,
        "months_saved": months_saved,
    }
    return render(request, "budget/loan_payoff.html", context)


@login_required
def transactions_list(request):
    period_start = _parse_month(request)
    last_day = monthrange(period_start.year, period_start.month)[1]
    period_end = date(period_start.year, period_start.month, last_day)

    transactions = Transaction.objects.select_related("account", "category").filter(
        date__gte=period_start, date__lte=period_end
    )
    context = {
        "transactions": transactions,
        "period_start": period_start,
        "period_label": period_start.strftime("%B %Y"),
        "prev_month": _shift_month(period_start, -1),
        "next_month": _shift_month(period_start, 1),
    }
    return render(request, "budget/transactions_list.html", context)


def _auto_categorize(description: str):
    from .models import CategoryRule

    desc_upper = description.upper()
    for rule in CategoryRule.objects.select_related("category").order_by("-priority"):
        if rule.keyword.upper() in desc_upper:
            return rule.category
    return None


@login_required
def import_csv(request):
    if request.method == "POST":
        form = CSVImportForm(request.POST, request.FILES)
        if form.is_valid():
            account = form.cleaned_data["account"]
            uploaded = form.cleaned_data["csv_file"]
            decoded = io.TextIOWrapper(uploaded.file, encoding="utf-8-sig")
            reader = csv.DictReader(decoded)

            fieldnames = [f.strip().lower() for f in (reader.fieldnames or [])]
            required = {"date", "description", "amount"}
            if not required.issubset(set(fieldnames)):
                messages.error(
                    request,
                    "CSV must have 'date', 'description', and 'amount' columns "
                    f"(found: {', '.join(reader.fieldnames or [])}).",
                )
                return redirect("budget:import_csv")

            created, skipped, auto_categorized = 0, 0, 0
            for raw_row in reader:
                row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items()}
                try:
                    tx_date = date.fromisoformat(row["date"])
                    amount = Decimal(row["amount"].replace(",", "").replace("$", ""))
                except (ValueError, InvalidOperation, KeyError):
                    skipped += 1
                    continue

                description = row.get("description", "")[:255]
                category = _auto_categorize(description)
                if category:
                    auto_categorized += 1

                Transaction.objects.create(
                    account=account,
                    category=category,
                    date=tx_date,
                    description=description,
                    amount=amount,
                    imported=True,
                )
                created += 1

            messages.success(
                request,
                f"Imported {created} transactions ({auto_categorized} auto-categorized, "
                f"{skipped} skipped due to bad rows).",
            )
            return redirect("budget:dashboard")
    else:
        form = CSVImportForm()

    return render(request, "budget/import_csv.html", {"form": form})
