from decimal import Decimal

from django.db import models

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

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Income Profile"

    def __str__(self):
        return f"{self.label} ({self.get_pay_frequency_display()})"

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
