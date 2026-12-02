from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from .paycheck_plan import BUCKETS, allocate

# Periods per month used to normalize a paycheck into a monthly figure.
PERIODS_PER_MONTH = {
    "weekly": Decimal("52") / Decimal("12"),
    "biweekly": Decimal("26") / Decimal("12"),
    "semimonthly": Decimal("2"),
    "monthly": Decimal("1"),
}


class Account(models.Model):
    ACCOUNT_TYPES = [
        ("checking", "Checking"),
        ("savings", "Savings"),
        ("credit_card", "Credit Card"),
        ("retirement_401k", "401(k) / Employer Retirement"),
        ("roth_ira", "Roth IRA"),
        ("brokerage", "Taxable Brokerage"),
        ("loan", "Loan"),
        ("other", "Other"),
    ]

    name = models.CharField(max_length=100)
    account_type = models.CharField(max_length=30, choices=ACCOUNT_TYPES)
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    is_liability = models.BooleanField(
        default=False,
        help_text="Loans and credit cards should be liabilities (subtracted from net worth).",
    )
    interest_rate = models.DecimalField(
        max_digits=5, decimal_places=3, null=True, blank=True,
        help_text="APR as a percent, e.g. 5.500 for 5.5%. Used for loan payoff planning.",
    )
    minimum_payment = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Minimum monthly payment, for loans/credit cards.",
    )
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["is_liability", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Loans and credit cards are liabilities by default.
        if self.account_type in ("loan", "credit_card"):
            self.is_liability = True
        super().save(*args, **kwargs)


class Category(models.Model):
    GROUP_INCOME = "income"
    GROUP_GIVING = "giving"
    GROUP_NEEDS = "needs"
    GROUP_WANTS = "wants"
    GROUP_SAVINGS_DEBT = "savings_debt"
    GROUP_CHOICES = [
        (GROUP_INCOME, "Income"),
        (GROUP_GIVING, "Giving"),
        (GROUP_NEEDS, "Needs"),
        (GROUP_WANTS, "Wants"),
        (GROUP_SAVINGS_DEBT, "Savings & Debt"),
    ]

    name = models.CharField(max_length=100, unique=True)
    group = models.CharField(max_length=20, choices=GROUP_CHOICES)
    is_fixed = models.BooleanField(
        default=False,
        help_text="Non-discretionary / automatic, e.g. Giving, Retirement — happens every "
        "paycheck without a case-by-case decision.",
    )
    monthly_budget = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Optional specific monthly budget for this category (e.g. Groceries: "
        "$400/mo). Separate from the group-level Giving/Needs/Wants/Savings split — this "
        "lets you see which specific category ran over, not just the group it's in.",
    )

    class Meta:
        verbose_name_plural = "categories"
        ordering = ["group", "name"]

    def __str__(self):
        return self.name


class CategoryRule(models.Model):
    """Keyword -> category mapping used to auto-categorize imported transactions."""

    keyword = models.CharField(
        max_length=100,
        help_text="Case-insensitive substring to match against the transaction description.",
    )
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="rules")
    priority = models.IntegerField(
        default=0, help_text="Higher priority rules are checked first when multiple match."
    )

    class Meta:
        ordering = ["-priority", "keyword"]

    def __str__(self):
        return f"'{self.keyword}' -> {self.category}"


class Transaction(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="transactions")
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions"
    )
    date = models.DateField()
    description = models.CharField(max_length=255)
    # Positive = inflow (paycheck, deposit). Negative = outflow (spending, giving, transfer out).
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    imported = models.BooleanField(default=False)
    is_transfer = models.BooleanField(
        default=False,
        help_text="Money moving between your own accounts — excluded from income/spending "
        "totals so it doesn't distort the budget-vs-actual numbers.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.date} | {self.description} | {self.amount}"


class IncomeProfile(models.Model):
    """
    Drives the monthly budget split. MVP assumes a single job (post-college scenario).
    Giving is treated as a fixed, automatic deduction that runs before the discretionary
    50/30/20-style split of the rest of take-home pay.
    """

    TITHE_BASIS_CHOICES = [
        ("gross", "Gross pay (before taxes/deductions)"),
        ("net", "Net / take-home pay"),
    ]
    FREQUENCY_CHOICES = [
        ("weekly", "Weekly"),
        ("biweekly", "Biweekly"),
        ("semimonthly", "Semi-monthly"),
        ("monthly", "Monthly"),
    ]

    label = models.CharField(max_length=50, default="Primary Job")
    effective_date = models.DateField(
        default=date.today,
        help_text="When this pay/split took effect. When you get a raise or change jobs, "
        "add a NEW Income Profile with a later effective date instead of editing this one — "
        "that keeps past months' budgets accurate to what was actually true back then. The "
        "dashboard for any given month uses whichever profile's effective date is the most "
        "recent one on or before that month.",
    )
    gross_pay_per_period = models.DecimalField(max_digits=10, decimal_places=2)
    net_pay_per_period = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Take-home pay per paycheck, after taxes/401k/insurance. Optional but "
        "recommended for an accurate needs/wants/savings split.",
    )
    pay_frequency = models.CharField(max_length=20, choices=FREQUENCY_CHOICES, default="biweekly")

    # Giving: modeled as a fixed, automatic, off-the-top deduction (Malachi 3:10 "bring the
    # whole tithe"; Proverbs 3:9 "firstfruits" language) — defaults to gross/off-the-top, but
    # this is a matter of conviction among Christians and is fully configurable.
    tithe_percent = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("10.00"))
    tithe_basis = models.CharField(max_length=10, choices=TITHE_BASIS_CHOICES, default="gross")

    needs_percent = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("50.00"))
    wants_percent = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("30.00"))
    savings_debt_percent = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("20.00")
    )

    is_active = models.BooleanField(
        default=True,
        help_text="Uncheck to retire a profile without deleting its history (e.g. entered "
        "in error). Retired profiles are skipped when picking the profile for a month.",
    )

    class Meta:
        verbose_name = "Income Profile"
        ordering = ["-effective_date"]

    def __str__(self):
        return f"{self.label} ({self.get_pay_frequency_display()}) — effective {self.effective_date}"

    def _periods_per_month(self) -> Decimal:
        return PERIODS_PER_MONTH[self.pay_frequency]

    def monthly_gross(self) -> Decimal:
        return (self.gross_pay_per_period * self._periods_per_month()).quantize(Decimal("0.01"))

    def monthly_net(self) -> Decimal:
        base = self.net_pay_per_period if self.net_pay_per_period is not None else self.gross_pay_per_period
        return (base * self._periods_per_month()).quantize(Decimal("0.01"))

    def budget_split(self) -> dict:
        """
        Returns planned monthly dollar amounts per budget group.

        Giving comes off the top of the chosen basis (gross or net) first. The remaining
        needs/wants/savings-debt percentages are then applied to take-home (net) pay, since
        that's what's actually available to spend/save/give further.
        """
        gross = self.monthly_gross()
        net = self.monthly_net()

        tithe_base = gross if self.tithe_basis == "gross" else net
        giving = (tithe_base * self.tithe_percent / Decimal("100")).quantize(Decimal("0.01"))

        spendable = net - giving
        if spendable < 0:
            spendable = Decimal("0.00")

        needs = (spendable * self.needs_percent / Decimal("100")).quantize(Decimal("0.01"))
        wants = (spendable * self.wants_percent / Decimal("100")).quantize(Decimal("0.01"))
        savings_debt = (
            spendable * self.savings_debt_percent / Decimal("100")
        ).quantize(Decimal("0.01"))

        return {
            Category.GROUP_GIVING: giving,
            Category.GROUP_NEEDS: needs,
            Category.GROUP_WANTS: wants,
            Category.GROUP_SAVINGS_DEBT: savings_debt,
        }


class NetWorthSnapshot(models.Model):
    """One row per month: assets/liabilities/net worth at the time it was recorded, so net
    worth can be charted as a trend instead of only ever showing the current instant."""

    date = models.DateField(unique=True, help_text="Normalized to the 1st of the month.")
    assets_total = models.DecimalField(max_digits=12, decimal_places=2)
    liabilities_total = models.DecimalField(max_digits=12, decimal_places=2)
    net_worth = models.DecimalField(max_digits=12, decimal_places=2)
    recorded_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date:%B %Y}: ${self.net_worth}"


class Goal(models.Model):
    """A savings target — either a general emergency fund or a named sinking fund
    (car, travel, gear, etc). Progress tracks either a linked Account's balance or a
    manually-updated amount, whichever is set."""

    GOAL_EMERGENCY_FUND = "emergency_fund"
    GOAL_SAVINGS = "savings"
    GOAL_TYPE_CHOICES = [
        (GOAL_EMERGENCY_FUND, "Emergency Fund"),
        (GOAL_SAVINGS, "Savings Goal"),
    ]

    name = models.CharField(max_length=100)
    goal_type = models.CharField(max_length=20, choices=GOAL_TYPE_CHOICES, default=GOAL_SAVINGS)
    target_amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text="Dollar target. For an emergency fund, a common starting point is "
        "3-6 months of essential expenses — see the suggestion on the Goals page.",
    )
    account = models.ForeignKey(
        Account, on_delete=models.SET_NULL, null=True, blank=True,
        help_text="If set, progress tracks this account's balance automatically.",
    )
    manual_current_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00"),
        help_text="Used only when no account is linked above.",
    )
    target_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["goal_type", "name"]

    def __str__(self):
        return self.name

    @property
    def current_amount(self) -> Decimal:
        if self.account is not None:
            return self.account.balance
        return self.manual_current_amount

    @property
    def progress_pct(self) -> Decimal:
        if not self.target_amount:
            return Decimal("0")
        pct = (self.current_amount / self.target_amount * Decimal("100")).quantize(Decimal("0.1"))
        return min(pct, Decimal("100"))

    @property
    def remaining(self) -> Decimal:
        return max(self.target_amount - self.current_amount, Decimal("0.00"))


class RecurringItem(models.Model):
    """A fixed, expected bill/contribution — used to show 'expected but not posted yet' on
    the dashboard rather than only reacting after the fact to what's already in the CSV."""

    name = models.CharField(max_length=100)
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="recurring_items")
    expected_amount = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text="Negative for an expense/outflow, positive for expected income.",
    )
    day_of_month = models.PositiveSmallIntegerField(
        help_text="Day of the month it's typically due/expected (1-31)."
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["day_of_month", "name"]

    def __str__(self):
        return f"{self.name} (~${abs(self.expected_amount)} on day {self.day_of_month})"


class ContributionLimit(models.Model):
    """Annual IRS contribution limits by account type, so 'room left this year' can be shown
    without hard-coding a figure that changes every year. Seeded with verified figures via
    the seed_contribution_limits management command; add a new row each year going forward."""

    ACCOUNT_TYPE_CHOICES = [
        ("retirement_401k", "401(k) / Employer Retirement"),
        ("roth_ira", "Roth IRA"),
    ]

    year = models.PositiveIntegerField()
    account_type = models.CharField(max_length=30, choices=ACCOUNT_TYPE_CHOICES)
    limit = models.DecimalField(max_digits=10, decimal_places=2)
    catch_up_limit = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Additional amount allowed for those 50+, on top of the base limit.",
    )

    class Meta:
        unique_together = [("year", "account_type")]
        ordering = ["-year", "account_type"]

    def __str__(self):
        return f"{self.year} {self.get_account_type_display()}: ${self.limit}"


class Loan(models.Model):
    """A loan on the payoff planner. Kept separate from Account so a student loan can be
    planned against without also being a net-worth balance."""

    name = models.CharField(max_length=100)
    balance = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Current amount owed.",
    )
    apr = models.DecimalField(
        max_digits=5,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Annual percentage rate as a percent, e.g. 6.530 for 6.53%.",
    )
    minimum_payment = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Required monthly payment.",
    )
    servicer = models.CharField(
        max_length=100,
        blank=True,
        help_text="Optional lender or servicer (Nelnet, MOHELA, a private lender).",
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


def _plan_amount(verbose_name, **kwargs):
    return models.DecimalField(
        verbose_name, max_digits=10, decimal_places=2, default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0"))], **kwargs,
    )


class PaycheckPlan(models.Model):
    """The monthly paycheck plan: take-home pay split up front into buckets, each a dollar
    amount or a percent of take-home. Spouse income is optional bonus income, split
    separately. One plan; the page edits the first row."""

    take_home = _plan_amount("Monthly take-home pay")
    bills = _plan_amount("Bills & fixed costs")
    bills_is_percent = models.BooleanField("%", default=False)
    spending = _plan_amount("Spending")
    spending_is_percent = models.BooleanField("%", default=False)
    extra_loan = _plan_amount("Extra loan payment")
    extra_loan_is_percent = models.BooleanField("%", default=False)
    roth = _plan_amount("Roth IRA")
    roth_is_percent = models.BooleanField("%", default=False)
    taxable = _plan_amount("Taxable investing")
    taxable_is_percent = models.BooleanField("%", default=False)
    emergency = _plan_amount("Emergency fund")
    emergency_is_percent = models.BooleanField("%", default=False)

    bonus_income = _plan_amount("Spouse monthly income", help_text="Optional bonus income.")
    bonus_loan = _plan_amount("Bonus to extra loan payment")
    bonus_savings = _plan_amount("Bonus to savings")

    def __str__(self):
        return f"Paycheck plan (${self.take_home}/mo)"

    def buckets(self):
        return [
            (label, getattr(self, name), getattr(self, f"{name}_is_percent"))
            for name, label in BUCKETS
        ]

    def bonus_buckets(self):
        return [
            ("Extra loan payment", self.bonus_loan, False),
            ("Savings", self.bonus_savings, False),
        ]

    def clean(self):
        errors = []
        split = allocate(self.take_home, self.buckets())
        if split["over"]:
            errors.append(
                f"The buckets add up to ${split['allocated']}, which is "
                f"${-split['unallocated']} more than take-home pay."
            )
        bonus = allocate(self.bonus_income, self.bonus_buckets())
        if bonus["over"]:
            errors.append(
                f"The bonus split adds up to ${bonus['allocated']}, which is "
                f"${-bonus['unallocated']} more than the bonus income."
            )
        if errors:
            raise ValidationError(errors)
