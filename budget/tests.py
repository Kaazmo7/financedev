import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Account, Category, CategoryRule, IncomeProfile, Transaction


class IncomeProfileBudgetSplitTests(TestCase):
    def test_gross_based_tithe_and_default_split(self):
        # $3,000/paycheck, biweekly, tithe off gross, default 50/30/20 of the rest.
        profile = IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("3000.00"),
            net_pay_per_period=Decimal("2400.00"),
            pay_frequency="biweekly",
            tithe_percent=Decimal("10.00"),
            tithe_basis="gross",
        )
        split = profile.budget_split()

        monthly_gross = Decimal("3000.00") * Decimal("26") / Decimal("12")
        expected_giving = (monthly_gross * Decimal("10") / Decimal("100")).quantize(Decimal("0.01"))
        self.assertEqual(split[Category.GROUP_GIVING], expected_giving)

        monthly_net = Decimal("2400.00") * Decimal("26") / Decimal("12")
        spendable = monthly_net - expected_giving
        self.assertEqual(
            split[Category.GROUP_NEEDS],
            (spendable * Decimal("50") / Decimal("100")).quantize(Decimal("0.01")),
        )
        self.assertEqual(
            split[Category.GROUP_WANTS],
            (spendable * Decimal("30") / Decimal("100")).quantize(Decimal("0.01")),
        )
        self.assertEqual(
            split[Category.GROUP_SAVINGS_DEBT],
            (spendable * Decimal("20") / Decimal("100")).quantize(Decimal("0.01")),
        )

        # The four buckets should account for all of net pay minus rounding.
        total = sum(split.values())
        self.assertAlmostEqual(float(total), float(monthly_net), delta=0.05)

    def test_net_based_tithe_is_smaller_than_gross_based(self):
        gross_profile = IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("3000.00"),
            net_pay_per_period=Decimal("2400.00"),
            pay_frequency="biweekly",
            tithe_basis="gross",
        )
        net_profile = IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("3000.00"),
            net_pay_per_period=Decimal("2400.00"),
            pay_frequency="biweekly",
            tithe_basis="net",
        )
        self.assertGreater(
            gross_profile.budget_split()[Category.GROUP_GIVING],
            net_profile.budget_split()[Category.GROUP_GIVING],
        )

    def test_falls_back_to_gross_when_net_not_provided(self):
        profile = IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("2000.00"),
            pay_frequency="monthly",
        )
        self.assertEqual(profile.monthly_net(), profile.monthly_gross())


class DashboardViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.loan = Account.objects.create(
            name="Student Loan", account_type="loan", balance=5000, interest_rate=Decimal("5.5")
        )
        self.giving = Category.objects.create(name="Giving", group=Category.GROUP_GIVING, is_fixed=True)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)
        IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("3000.00"),
            net_pay_per_period=Decimal("2400.00"),
            pay_frequency="biweekly",
        )

    def test_dashboard_loads_and_computes_net_worth(self):
        response = self.client.get(reverse("budget:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["net_worth"], Decimal("-4000.00"))

    def test_dashboard_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("budget:dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_actual_spend_matches_negative_transactions(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Kroger", amount=Decimal("-120.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        needs_row = next(r for r in response.context["budget_rows"] if r["group"] == Category.GROUP_NEEDS)
        self.assertEqual(needs_row["actual"], Decimal("120.00"))


class CSVImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)
        CategoryRule.objects.create(keyword="KROGER", category=self.groceries)

    def test_import_creates_and_autocategorizes_transactions(self):
        csv_content = (
            "date,description,amount\n"
            "2026-08-01,KROGER #123,-54.32\n"
            "2026-08-02,DIRECT DEPOSIT PAYROLL,2400.00\n"
        )
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = "transactions.csv"

        response = self.client.post(
            reverse("budget:import_csv"),
            {"account": self.checking.id, "csv_file": upload},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 2)

        kroger_tx = Transaction.objects.get(description__icontains="KROGER")
        self.assertEqual(kroger_tx.category, self.groceries)
        self.assertEqual(kroger_tx.amount, Decimal("-54.32"))

    def test_import_rejects_missing_columns(self):
        csv_content = "date,amount\n2026-08-01,-10.00\n"
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = "bad.csv"

        response = self.client.post(
            reverse("budget:import_csv"),
            {"account": self.checking.id, "csv_file": upload},
            follow=True,
        )
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertContains(response, "must have")
