import csv
import io
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from . import ai
from .forms import CSVImportForm, LoanForm, PaycheckPlanForm, StudentLoanPlanForm, TransactionEditForm
from .loan_payoff import plan_payoff
from .models import (
    Account,
    Category,
    CategoryRule,
    ContributionLimit,
    Goal,
    IncomeProfile,
    Loan,
    NetWorthSnapshot,
    PaycheckPlan,
    RecurringItem,
    Transaction,
)
from .paycheck_plan import BUCKETS, allocate, roth_annual

GROUP_ORDER = [
    Category.GROUP_GIVING,
    Category.GROUP_NEEDS,
    Category.GROUP_WANTS,
    Category.GROUP_SAVINGS_DEBT,
]
GROUP_LABELS = dict(Category.GROUP_CHOICES)
ALERT_THRESHOLD_PCT = Decimal("90")
TRANSACTION_SEARCH_LIMIT = 300
SPENDING_TREND_MONTHS = 6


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


def _month_bounds(period_start: date):
    last_day = monthrange(period_start.year, period_start.month)[1]
    return period_start, date(period_start.year, period_start.month, last_day)


def _net_worth_now():
    accounts = Account.objects.all()
    assets_total = sum((a.balance for a in accounts if not a.is_liability), Decimal("0.00"))
    liabilities_total = sum((a.balance for a in accounts if a.is_liability), Decimal("0.00"))
    net_worth = assets_total - liabilities_total
    return accounts, assets_total, liabilities_total, net_worth


def _income_profile_for(period_start: date):
    """The IncomeProfile in effect for a given month: the most recent active profile whose
    effective_date is on or before that month, so past months keep using the pay/split that
    was actually true at the time even after a raise or job change adds a newer profile."""
    return (
        IncomeProfile.objects.filter(is_active=True, effective_date__lte=period_start)
        .order_by("-effective_date")
        .first()
    )


def _as_outflow(total) -> Decimal:
    """Signed amount sum as a positive outflow. Refunds (positive amounts) reduce it."""
    if total is None:
        return Decimal("0.00")
    return -total


def _spending_qs(qs):
    """Non-transfer spending rows, both signs, including uncategorized outflows.

    A positive amount in a spending category is a refund and stays here so it nets
    against that category. Income-category rows are not spending. An uncategorized
    inflow is income (see _income_total), not a refund — nothing on the model marks
    an uncategorized deposit as one.
    """
    return qs.filter(is_transfer=False).filter(
        Q(category__group__in=GROUP_ORDER) | Q(category__isnull=True, amount__lt=0)
    )


def _net_outflow_by(qs, *fields):
    """Net spending for qs (expenses minus refunds), transfers excluded.

    With no fields, returns one Decimal. Otherwise each row has the grouping
    fields plus 'outflow'. Uncategorized expenses group under null category fields.
    """
    spending = _spending_qs(qs)
    if not fields:
        return _as_outflow(spending.aggregate(total=Sum("amount"))["total"])
    grouped = []
    for row in spending.values(*fields).annotate(total=Sum("amount")):
        item = {field: row[field] for field in fields}
        item["outflow"] = _as_outflow(row["total"])
        grouped.append(item)
    return grouped


def _group_outflows(qs):
    """Net outflow per budget group, plus uncategorized expenses as their own total."""
    by_group = {}
    uncategorized = Decimal("0.00")
    for row in _net_outflow_by(qs, "category__group"):
        group = row["category__group"]
        if group is None:
            uncategorized = row["outflow"]
        else:
            by_group[group] = row["outflow"]
    return by_group, uncategorized


def _income_total(qs):
    """Positive non-transfer amounts that are income, not refunds.

    A positive amount in giving, needs, wants, or savings & debt is a refund and
    is left out (it reduces that category via _net_outflow_by). Income is a
    positive amount in an income category, or an uncategorized positive.
    """
    total = (
        qs.filter(amount__gt=0, is_transfer=False)
        .filter(Q(category__isnull=True) | Q(category__group=Category.GROUP_INCOME))
        .aggregate(total=Sum("amount"))["total"]
    )
    return total or Decimal("0.00")


@login_required
def dashboard(request):
    period_start = _parse_month(request)
    period_start, period_end = _month_bounds(period_start)

    income_profile = _income_profile_for(period_start)

    planned = {}
    if income_profile:
        planned = income_profile.budget_split()

    period_qs = Transaction.objects.filter(date__gte=period_start, date__lte=period_end)
    actual, uncategorized_spend = _group_outflows(period_qs)

    budget_rows = []
    alerts = []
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
        if planned_amt > 0 and pct_used >= ALERT_THRESHOLD_PCT:
            alerts.append(
                {
                    "label": GROUP_LABELS[group],
                    "pct_used": pct_used,
                    "over": pct_used >= 100,
                }
            )

    if uncategorized_spend:
        budget_rows.append(
            {
                "group": None,
                "label": "Uncategorized",
                "planned": Decimal("0.00"),
                "actual": uncategorized_spend,
                "remaining": -uncategorized_spend,
                "pct_used": Decimal("100"),
            }
        )

    # Per-category budgets — a finer-grained view than the group-level table above, for
    # whichever specific categories have a monthly_budget set (e.g. "Groceries: $400/mo").
    category_actual = {
        row["category_id"]: row["outflow"]
        for row in _net_outflow_by(
            period_qs.filter(category__monthly_budget__isnull=False),
            "category_id",
        )
    }

    category_budget_rows = []
    for category in Category.objects.filter(monthly_budget__isnull=False):
        actual_amt = category_actual.get(category.id, Decimal("0.00"))
        planned_amt = category.monthly_budget
        remaining = planned_amt - actual_amt
        pct_used = (actual_amt / planned_amt * 100) if planned_amt else Decimal("0")
        category_budget_rows.append(
            {
                "name": category.name,
                "planned": planned_amt,
                "actual": actual_amt,
                "remaining": remaining,
                "pct_used": pct_used,
            }
        )
        if planned_amt > 0 and pct_used >= ALERT_THRESHOLD_PCT:
            alerts.append(
                {
                    "label": category.name,
                    "pct_used": pct_used,
                    "over": pct_used >= 100,
                }
            )

    income_actual = _income_total(period_qs)

    accounts, assets_total, liabilities_total, net_worth = _net_worth_now()

    # Auto-record a net worth snapshot for the current calendar month only — browsing to a
    # past month shouldn't backdate a snapshot using today's live balances.
    today = date.today()
    if period_start == date(today.year, today.month, 1):
        NetWorthSnapshot.objects.update_or_create(
            date=period_start,
            defaults={
                "assets_total": assets_total,
                "liabilities_total": liabilities_total,
                "net_worth": net_worth,
            },
        )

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
        "category_budget_rows": category_budget_rows,
        "alerts": alerts,
        "income_actual": income_actual,
        "accounts": accounts,
        "assets_total": assets_total,
        "liabilities_total": liabilities_total,
        "net_worth": net_worth,
        "recent_transactions": recent_transactions,
    }
    return render(request, "budget/dashboard.html", context)


def loan_payoff(request):
    """Old account-based payoff URL. The planner lives at student-loans now."""
    params = request.GET.copy()
    legacy_extra = params.get("extra_monthly_payment")
    if legacy_extra and "extra_monthly" not in params:
        params["extra_monthly"] = legacy_extra
    if "extra_monthly_payment" in params:
        del params["extra_monthly_payment"]
    url = reverse("budget:student_loans")
    encoded = params.urlencode()
    if encoded:
        url = f"{url}?{encoded}"
    return redirect(url)


_STRATEGY_LABELS = {"avalanche": "Avalanche", "snowball": "Snowball"}


def _student_loan_plan(request):
    plan_form = StudentLoanPlanForm(request.GET or None)
    extra = Decimal("0.00")
    strategy = "avalanche"
    if plan_form.is_valid():
        entered = plan_form.cleaned_data.get("extra_monthly")
        if entered is not None:
            extra = entered
        strategy = plan_form.cleaned_data.get("strategy") or "avalanche"

    loans = list(Loan.objects.all())
    today = date.today()
    # plan_payoff copies the numbers into its own state, so the same rows can be planned again.
    plan = plan_payoff(loans, extra, strategy, start=today)
    baseline = plan_payoff(loans, Decimal("0.00"), strategy, start=today)
    other_strategy = "snowball" if strategy == "avalanche" else "avalanche"
    other_plan = plan_payoff(loans, extra, other_strategy, start=today)
    months_saved = None
    interest_saved = None
    if plan["error"] is None and baseline["error"] is None:
        months_saved = baseline["months"] - plan["months"]
        interest_saved = baseline["total_interest"] - plan["total_interest"]
    other_months_saved = None
    other_interest_saved = None
    if plan["error"] is None and other_plan["error"] is None:
        other_months_saved = other_plan["months"] - plan["months"]
        other_interest_saved = other_plan["total_interest"] - plan["total_interest"]
    return {
        "plan_form": plan_form,
        "loans": loans,
        "extra": extra,
        "strategy": strategy,
        "strategy_label": _STRATEGY_LABELS[strategy],
        "plan": plan,
        "baseline": baseline,
        "months_saved": months_saved,
        "interest_saved": interest_saved,
        "other_label": _STRATEGY_LABELS[other_strategy],
        "other_plan": other_plan,
        "other_months_saved": other_months_saved,
        "other_interest_saved": other_interest_saved,
    }


@login_required
def student_loans(request):
    if request.method == "POST":
        form = LoanForm(request.POST)
        if form.is_valid():
            loan = form.save()
            messages.success(request, f"Added {loan.name}.")
            return redirect("budget:student_loans")
    else:
        form = LoanForm()

    context = _student_loan_plan(request)
    context["form"] = form
    return render(request, "budget/student_loans.html", context)


@login_required
def student_loan_edit(request, pk):
    loan = get_object_or_404(Loan, pk=pk)
    if request.method == "POST":
        form = LoanForm(request.POST, instance=loan)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated {loan.name}.")
            return redirect("budget:student_loans")
    else:
        form = LoanForm(instance=loan)
    return render(request, "budget/student_loan_edit.html", {"form": form, "loan": loan})


@login_required
def student_loan_delete(request, pk):
    loan = get_object_or_404(Loan, pk=pk)
    if request.method == "POST":
        name = loan.name
        loan.delete()
        messages.success(request, f"Deleted {name}.")
    return redirect("budget:student_loans")


@login_required
def paycheck_plan(request):
    plan = PaycheckPlan.objects.first()
    if request.method == "POST":
        form = PaycheckPlanForm(request.POST, instance=plan)
        if form.is_valid():
            form.save()
            messages.success(request, "Saved the paycheck plan.")
            return redirect("budget:paycheck_plan")
    else:
        initial = {}
        profile = _income_profile_for(date.today()) if plan is None else None
        if profile is not None:
            initial["take_home"] = profile.monthly_net()
        form = PaycheckPlanForm(instance=plan, initial=initial)

    context = {
        "form": form,
        "bucket_fields": [(form[name], form[f"{name}_is_percent"]) for name, _ in BUCKETS],
        "plan": plan,
    }
    if plan is not None:
        split = allocate(plan.take_home, plan.buckets())
        bonus = allocate(plan.bonus_income, plan.bonus_buckets())
        amounts = {name: row["amount"] for (name, _), row in zip(BUCKETS, split["rows"])}
        # Plain annual limit: catch-up only applies at 50+.
        limit_row = ContributionLimit.objects.filter(
            year=date.today().year, account_type="roth_ira"
        ).first()
        roth_limit = limit_row.limit if limit_row else None
        budgets = dict(
            Category.objects.filter(monthly_budget__isnull=False)
            .values_list("group")
            .annotate(total=Sum("monthly_budget"))
        )
        zero = Decimal("0.00")
        context.update({
            "split": split,
            "bonus": bonus,
            "amounts": amounts,
            "loan_extra": amounts["extra_loan"] + bonus["rows"][0]["amount"],
            "roth": roth_annual(amounts["roth"], roth_limit),
            "roth_year": date.today().year,
            "bills_budget": budgets.get(Category.GROUP_NEEDS, zero) + budgets.get(Category.GROUP_GIVING, zero),
            "spending_budget": budgets.get(Category.GROUP_WANTS, zero),
        })
    return render(request, "budget/paycheck_plan.html", context)


@login_required
def transactions_list(request):
    query = (request.GET.get("q") or "").strip()
    category_id = request.GET.get("category") or ""

    period_start = _parse_month(request)
    period_start, period_end = _month_bounds(period_start)

    # A search query switches to an all-time search across every month (capped), rather than
    # being confined to whatever month happened to be selected — the point of search is
    # usually "find that one purchase from a few months back."
    search_mode = bool(query)

    transactions = Transaction.objects.select_related("account", "category")
    if search_mode:
        transactions = transactions.filter(description__icontains=query)
    else:
        transactions = transactions.filter(date__gte=period_start, date__lte=period_end)

    if category_id:
        transactions = transactions.filter(category_id=category_id)

    if search_mode:
        transactions = transactions[:TRANSACTION_SEARCH_LIMIT]

    context = {
        "transactions": transactions,
        "query": query,
        "category_id": category_id,
        "categories": Category.objects.all(),
        "search_mode": search_mode,
        "period_start": period_start,
        "period_label": period_start.strftime("%B %Y"),
        "prev_month": _shift_month(period_start, -1),
        "next_month": _shift_month(period_start, 1),
    }
    return render(request, "budget/transactions_list.html", context)


@login_required
def transaction_edit(request, pk):
    transaction = get_object_or_404(Transaction, pk=pk)

    if request.method == "POST":
        form = TransactionEditForm(request.POST)
        if form.is_valid():
            transaction.category = form.cleaned_data["category"]
            transaction.is_transfer = form.cleaned_data["is_transfer"]
            transaction.save()

            if form.cleaned_data["save_as_rule"] and transaction.category:
                keyword = (form.cleaned_data["rule_keyword"] or transaction.description).strip()
                if keyword:
                    CategoryRule.objects.get_or_create(
                        keyword=keyword, defaults={"category": transaction.category}
                    )
                    messages.success(request, f"Saved a rule: '{keyword}' → {transaction.category}.")

            messages.success(request, "Transaction updated.")
            next_url = request.POST.get("next")
            if next_url and url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect("budget:transactions_list")
    else:
        form = TransactionEditForm(
            initial={
                "category": transaction.category_id,
                "is_transfer": transaction.is_transfer,
                "rule_keyword": transaction.description,
            }
        )

    return render(
        request, "budget/transaction_edit.html",
        {"form": form, "transaction": transaction, "next": request.GET.get("next", "")},
    )


def _auto_categorize(description: str):
    desc_upper = description.upper()
    for rule in CategoryRule.objects.select_related("category").order_by("-priority"):
        if rule.keyword.upper() in desc_upper:
            return rule.category

    if ai.is_enabled():
        category_names = list(Category.objects.values_list("name", flat=True))
        matched_name = ai.categorize_with_ollama(description, category_names)
        if matched_name:
            return Category.objects.filter(name=matched_name).first()

    return None


def _parse_csv_date(raw: str, date_format: str) -> date:
    raw = raw.strip()
    if date_format == "iso":
        return date.fromisoformat(raw)
    if date_format == "us":
        month, day, year = raw.split("/")
        return date(int(year), int(month), int(day))
    if date_format == "us_short":
        month, day, year = raw.split("/")
        year_int = int(year)
        year_int += 2000 if year_int < 100 else 0
        return date(year_int, int(month), int(day))

    # auto-detect
    for fmt_name in ("iso", "us", "us_short"):
        try:
            return _parse_csv_date(raw, fmt_name)
        except (ValueError, IndexError):
            continue
    raise ValueError(f"Unrecognized date format: {raw!r}")


def _parse_money(raw: str) -> Decimal:
    return Decimal(raw.replace(",", "").replace("$", "").strip())


CSV_PREVIEW_SESSION_KEY = "csv_import_preview"
MAX_PREVIEW_ROWS_DISPLAYED = 500


def _is_duplicate_in_db(account_id: int, tx_date: date, description: str, amount: Decimal) -> bool:
    return Transaction.objects.filter(
        account_id=account_id, date=tx_date, description=description, amount=amount
    ).exists()


@login_required
def import_csv(request):
    if request.method == "POST" and request.POST.get("step") == "confirm":
        return _confirm_csv_import(request)
    if request.method == "POST":
        return _preview_csv_import(request)

    request.session.pop(CSV_PREVIEW_SESSION_KEY, None)
    return render(request, "budget/import_csv.html", {"form": CSVImportForm()})


def _preview_csv_import(request):
    form = CSVImportForm(request.POST, request.FILES)
    if not form.is_valid():
        return render(request, "budget/import_csv.html", {"form": form})

    account = form.cleaned_data["account"]
    uploaded = form.cleaned_data["csv_file"]
    date_col = (form.cleaned_data.get("date_column") or "date").strip().lower()
    desc_col = (form.cleaned_data.get("description_column") or "description").strip().lower()
    amount_col = (form.cleaned_data.get("amount_column") or "").strip().lower()
    debit_col = (form.cleaned_data.get("debit_column") or "").strip().lower()
    credit_col = (form.cleaned_data.get("credit_column") or "").strip().lower()
    date_format = form.cleaned_data.get("date_format") or "auto"
    flip_sign = form.cleaned_data.get("flip_sign")

    using_debit_credit = bool(debit_col or credit_col)
    if not using_debit_credit and not amount_col:
        amount_col = "amount"

    decoded = io.TextIOWrapper(uploaded.file, encoding="utf-8-sig")
    reader = csv.DictReader(decoded)
    fieldnames = [f.strip().lower() for f in (reader.fieldnames or [])]

    required = {date_col, desc_col}
    if using_debit_credit:
        required |= {c for c in (debit_col, credit_col) if c}
    else:
        required.add(amount_col)

    if not required.issubset(set(fieldnames)):
        messages.error(
            request,
            "Couldn't find all the mapped columns in this file. Looking for: "
            f"{', '.join(sorted(required))}. Found in the file: "
            f"{', '.join(reader.fieldnames or [])}. Fill in the column mapping "
            "fields to match your file's actual headers.",
        )
        return redirect("budget:import_csv")

    preview_rows = []
    skipped = 0
    seen_signatures = set()

    for raw_row in reader:
        row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items()}
        try:
            tx_date = _parse_csv_date(row[date_col], date_format)
            if using_debit_credit:
                debit = _parse_money(row[debit_col]) if debit_col and row.get(debit_col) else Decimal("0")
                credit = _parse_money(row[credit_col]) if credit_col and row.get(credit_col) else Decimal("0")
                amount = credit - abs(debit)
            else:
                amount = _parse_money(row[amount_col])
                if flip_sign:
                    amount = -amount
        except (ValueError, InvalidOperation, KeyError, IndexError):
            skipped += 1
            continue

        description = row.get(desc_col, "")[:255]
        category = _auto_categorize(description)

        signature = (tx_date.isoformat(), description, str(amount))
        is_duplicate = signature in seen_signatures or _is_duplicate_in_db(
            account.id, tx_date, description, amount
        )
        seen_signatures.add(signature)

        preview_rows.append(
            {
                "date": tx_date.isoformat(),
                "description": description,
                "amount": str(amount),
                "category_id": category.id if category else None,
                "category_name": category.name if category else None,
                "is_duplicate": is_duplicate,
            }
        )

    if not preview_rows and skipped == 0:
        messages.error(request, "No rows found in that file.")
        return redirect("budget:import_csv")

    request.session[CSV_PREVIEW_SESSION_KEY] = {
        "account_id": account.id,
        "rows": preview_rows,
        "skipped_bad_rows": skipped,
    }

    new_count = sum(1 for r in preview_rows if not r["is_duplicate"])
    duplicate_count = len(preview_rows) - new_count
    auto_categorized_count = sum(1 for r in preview_rows if r["category_id"] and not r["is_duplicate"])

    context = {
        "account": account,
        "rows": preview_rows[:MAX_PREVIEW_ROWS_DISPLAYED],
        "truncated": len(preview_rows) > MAX_PREVIEW_ROWS_DISPLAYED,
        "total_rows": len(preview_rows),
        "new_count": new_count,
        "duplicate_count": duplicate_count,
        "auto_categorized_count": auto_categorized_count,
        "skipped_bad_rows": skipped,
    }
    return render(request, "budget/import_preview.html", context)


def _confirm_csv_import(request):
    data = request.session.get(CSV_PREVIEW_SESSION_KEY)
    if not data:
        messages.error(request, "That import preview expired — please upload the file again.")
        return redirect("budget:import_csv")

    account = get_object_or_404(Account, pk=data["account_id"])
    include_duplicates = request.POST.get("include_duplicates") == "on"

    created, skipped_duplicates, auto_categorized = 0, 0, 0
    seen_signatures = set()
    with transaction.atomic():
        for row in data["rows"]:
            tx_date = date.fromisoformat(row["date"])
            description = row["description"]
            amount = Decimal(row["amount"])
            # Same rule as the preview: repeated in this batch, or already stored
            # for this account. The preview flag can be stale by the time the
            # user confirms, so it is not trusted on its own.
            signature = (tx_date.isoformat(), description, str(amount))
            is_duplicate = (
                row["is_duplicate"]
                or signature in seen_signatures
                or _is_duplicate_in_db(account.id, tx_date, description, amount)
            )
            seen_signatures.add(signature)
            if is_duplicate and not include_duplicates:
                skipped_duplicates += 1
                continue

            category_id = row["category_id"]
            if category_id:
                auto_categorized += 1

            Transaction.objects.create(
                account=account,
                category_id=category_id,
                date=tx_date,
                description=description,
                amount=amount,
                imported=True,
            )
            created += 1

    request.session.pop(CSV_PREVIEW_SESSION_KEY, None)

    messages.success(
        request,
        f"Imported {created} transactions ({auto_categorized} auto-categorized, "
        f"{skipped_duplicates} likely duplicates skipped, "
        f"{data['skipped_bad_rows']} skipped due to bad rows).",
    )
    return redirect("budget:dashboard")


@login_required
def net_worth_trend(request):
    snapshots = list(NetWorthSnapshot.objects.order_by("date"))

    points = []
    if snapshots:
        values = [s.net_worth for s in snapshots]
        lo, hi = min(values), max(values)
        span = (hi - lo) or Decimal("1")
        chart_w, chart_h, pad = 600, 200, 10
        n = len(snapshots)
        for i, s in enumerate(snapshots):
            x = pad if n == 1 else pad + (chart_w - 2 * pad) * i / (n - 1)
            y = chart_h - pad - (chart_h - 2 * pad) * float((s.net_worth - lo) / span)
            points.append(f"{x:.1f},{y:.1f}")

    context = {
        "snapshots": snapshots,
        "polyline_points": " ".join(points),
    }
    return render(request, "budget/net_worth_trend.html", context)


@login_required
def goals(request):
    goal_list = Goal.objects.select_related("account").all()

    # Suggested emergency-fund target: trailing 3-month average of Needs+Wants actual spend,
    # times a configurable number of months (default 6). This is a suggestion only — the
    # Goal's actual target_amount is set explicitly by the user (in the admin).
    today = date.today()
    three_months_ago = _add_months(date(today.year, today.month, 1), -3)
    trailing_spend = _net_outflow_by(
        Transaction.objects.filter(
            date__gte=three_months_ago,
            date__lt=date(today.year, today.month, 1),
            category__group__in=[Category.GROUP_NEEDS, Category.GROUP_WANTS],
        )
    )
    avg_monthly_spend = (trailing_spend / Decimal("3")).quantize(Decimal("0.01"))
    suggested_emergency_target_6mo = (avg_monthly_spend * 6).quantize(Decimal("0.01"))

    context = {
        "goals": goal_list,
        "avg_monthly_spend": avg_monthly_spend,
        "suggested_emergency_target_6mo": suggested_emergency_target_6mo,
    }
    return render(request, "budget/goals.html", context)


@login_required
def recurring_status(request):
    period_start = _parse_month(request)
    period_start, period_end = _month_bounds(period_start)
    today = date.today()

    items = []
    for item in RecurringItem.objects.filter(is_active=True).select_related("category"):
        posted = Transaction.objects.filter(
            category=item.category, date__gte=period_start, date__lte=period_end, is_transfer=False
        ).exists()
        last_day = monthrange(period_start.year, period_start.month)[1]
        expected_date = date(period_start.year, period_start.month, min(item.day_of_month, last_day))
        items.append(
            {
                "item": item,
                "posted": posted,
                "expected_date": expected_date,
                "is_overdue": (not posted) and period_start.month == today.month
                and period_start.year == today.year and expected_date < today,
            }
        )

    context = {
        "items": items,
        "period_start": period_start,
        "period_label": period_start.strftime("%B %Y"),
        "prev_month": _shift_month(period_start, -1),
        "next_month": _shift_month(period_start, 1),
    }
    return render(request, "budget/recurring_status.html", context)


@login_required
def contribution_room(request):
    today = date.today()
    year_start = date(today.year, 1, 1)
    year_end = date(today.year, 12, 31)

    rows = []
    for account_type, type_label in Account.ACCOUNT_TYPES:
        if account_type not in ("retirement_401k", "roth_ira"):
            continue
        accounts = Account.objects.filter(account_type=account_type)
        if not accounts.exists():
            continue

        contributed = (
            Transaction.objects.filter(
                account__in=accounts,
                date__gte=year_start,
                date__lte=year_end,
                amount__gt=0,
                is_transfer=False,
            ).aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        limit_row = ContributionLimit.objects.filter(year=today.year, account_type=account_type).first()
        base_limit = limit_row.limit if limit_row else None
        catch_up_limit = limit_row.catch_up_limit if limit_row else None
        # No date of birth or other catch-up eligibility is stored, so room left
        # is measured against the base limit plus catch-up whenever one is on file.
        if base_limit is None:
            effective_limit = remaining = pct_used = None
        else:
            effective_limit = base_limit + (catch_up_limit or Decimal("0.00"))
            remaining = effective_limit - contributed
            pct_used = (contributed / effective_limit * 100) if effective_limit else None

        rows.append(
            {
                "label": type_label,
                "accounts": accounts,
                "contributed": contributed,
                "limit": base_limit,
                "catch_up_limit": catch_up_limit,
                "effective_limit": effective_limit,
                "remaining": remaining,
                "pct_used": pct_used,
            }
        )

    context = {"rows": rows, "year": today.year}
    return render(request, "budget/contribution_room.html", context)


@login_required
def giving_report(request):
    try:
        year = int(request.GET.get("year", date.today().year))
    except ValueError:
        year = date.today().year

    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)

    monthly = _net_outflow_by(
        Transaction.objects.filter(
            date__gte=year_start, date__lte=year_end, category__group=Category.GROUP_GIVING,
        ),
        "date__month",
    )
    by_month = {row["date__month"]: row["outflow"] for row in monthly}
    rows = [
        {"month": m, "label": date(year, m, 1).strftime("%B"), "amount": by_month.get(m, Decimal("0.00"))}
        for m in range(1, 13)
    ]
    total = sum((r["amount"] for r in rows), Decimal("0.00"))

    context = {"year": year, "rows": rows, "total": total}
    return render(request, "budget/giving_report.html", context)


@login_required
def monthly_summary(request):
    period_start = _parse_month(request)
    period_start, period_end = _month_bounds(period_start)

    income_profile = _income_profile_for(period_start)
    planned = income_profile.budget_split() if income_profile else {}

    period_qs = Transaction.objects.filter(date__gte=period_start, date__lte=period_end)
    actual, uncategorized_spend = _group_outflows(period_qs)

    _, _, _, net_worth = _net_worth_now()
    prev_snapshot = NetWorthSnapshot.objects.filter(date__lt=period_start).order_by("-date").first()
    net_worth_change = (net_worth - prev_snapshot.net_worth) if prev_snapshot else None

    ai_summary = None
    if ai.is_enabled():
        fact_lines = [
            f"- {GROUP_LABELS[g]}: planned ${planned.get(g, 0)}, actual ${actual.get(g, 0)}"
            for g in GROUP_ORDER
        ]
        if uncategorized_spend:
            fact_lines.append(f"- Uncategorized: actual ${uncategorized_spend}")
        facts = "\n".join(fact_lines)
        prompt = (
            f"Write a short (3-4 sentence), encouraging, plain-language summary of this "
            f"person's {period_start.strftime('%B %Y')} budget. Facts:\n{facts}\n"
            f"Current net worth: ${net_worth}."
        )
        ai_summary = ai.generate_summary_with_ollama(prompt)

    # Deterministic fallback summary — always available, no AI required.
    lines = [f"{period_start.strftime('%B %Y')} summary:"]
    for group in GROUP_ORDER:
        planned_amt = planned.get(group, Decimal("0.00"))
        actual_amt = actual.get(group, Decimal("0.00"))
        if not planned_amt:
            continue
        pct = (actual_amt / planned_amt * 100).quantize(Decimal("1"))
        status = "over" if pct > 100 else "on track" if pct >= 70 else "well under"
        lines.append(f"{GROUP_LABELS[group]}: ${actual_amt} of ${planned_amt} planned ({pct}%, {status}).")
    if uncategorized_spend:
        lines.append(f"Uncategorized: ${uncategorized_spend} not assigned to a category.")
    lines.append(f"Net worth is currently ${net_worth}"
                 + (f", {'up' if net_worth_change >= 0 else 'down'} ${abs(net_worth_change)} from last recorded month."
                    if net_worth_change is not None else "."))
    fallback_summary = " ".join(lines)

    context = {
        "period_start": period_start,
        "period_label": period_start.strftime("%B %Y"),
        "prev_month": _shift_month(period_start, -1),
        "next_month": _shift_month(period_start, 1),
        "ai_summary": ai_summary,
        "fallback_summary": fallback_summary,
        "ai_enabled": ai.is_enabled(),
    }
    return render(request, "budget/monthly_summary.html", context)


@login_required
def income_history(request):
    profiles = IncomeProfile.objects.all().order_by("-effective_date")
    rows = []
    for profile in profiles:
        split = profile.budget_split()
        rows.append(
            {
                "profile": profile,
                "monthly_gross": profile.monthly_gross(),
                "monthly_net": profile.monthly_net(),
                "split": split,
            }
        )
    context = {"rows": rows}
    return render(request, "budget/income_history.html", context)


@login_required
def spending_trends(request):
    today = date.today()
    current_month_start = date(today.year, today.month, 1)
    month_starts = [
        _add_months(current_month_start, -offset)
        for offset in range(SPENDING_TREND_MONTHS - 1, -1, -1)
    ]
    window_start = month_starts[0]
    window_end = _month_bounds(month_starts[-1])[1]

    # Group-level series, for the chart.
    group_totals = {group: {m: Decimal("0.00") for m in month_starts} for group in GROUP_ORDER}
    window_qs = Transaction.objects.filter(date__gte=window_start, date__lte=window_end)
    group_rows = _net_outflow_by(window_qs, "category__group", "date__year", "date__month")
    for row in group_rows:
        m = date(row["date__year"], row["date__month"], 1)
        group = row["category__group"]
        if group in group_totals and m in group_totals[group]:
            group_totals[group][m] = row["outflow"]

    # Build one polyline per group, scaled to a shared axis.
    all_values = [v for series in group_totals.values() for v in series.values()]
    lo, hi = (min(all_values), max(all_values)) if all_values else (Decimal("0"), Decimal("0"))
    span = (hi - lo) or Decimal("1")
    chart_w, chart_h, pad = 600, 220, 10
    n = len(month_starts)
    colors = {
        Category.GROUP_GIVING: "#3ecf8e",
        Category.GROUP_NEEDS: "#5b8cff",
        Category.GROUP_WANTS: "#f2b84b",
        Category.GROUP_SAVINGS_DEBT: "#b28dff",
    }
    chart_series = []
    for group in GROUP_ORDER:
        points = []
        for i, m in enumerate(month_starts):
            x = pad if n == 1 else pad + (chart_w - 2 * pad) * i / (n - 1)
            value = group_totals[group][m]
            y = chart_h - pad - (chart_h - 2 * pad) * float((value - lo) / span)
            points.append(f"{x:.1f},{y:.1f}")
        chart_series.append(
            {"label": GROUP_LABELS[group], "color": colors[group], "points": " ".join(points)}
        )

    # Per-category monthly table — only categories with at least one transaction in the window.
    category_rows = _net_outflow_by(
        window_qs, "category_id", "category__name", "date__year", "date__month",
    )
    by_category = {}
    for row in category_rows:
        m = date(row["date__year"], row["date__month"], 1)
        cat_id = row["category_id"] if row["category_id"] is not None else "uncategorized"
        name = row["category__name"] or "Uncategorized"
        entry = by_category.setdefault(cat_id, {"name": name, "months": {}})
        entry["months"][m] = row["outflow"]

    category_table = []
    for cat_id, entry in sorted(by_category.items(), key=lambda kv: kv[1]["name"]):
        month_values = [entry["months"].get(m, Decimal("0.00")) for m in month_starts]
        category_table.append({"name": entry["name"], "month_values": month_values})

    context = {
        "month_labels": [m.strftime("%b %Y") for m in month_starts],
        "chart_series": chart_series,
        "category_table": category_table,
    }
    return render(request, "budget/spending_trends.html", context)
