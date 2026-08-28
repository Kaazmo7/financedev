import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .loan_payoff import simulate_payoff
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


class LoanPayoffSimulationTests(TestCase):
    def test_avalanche_prioritizes_higher_interest_rate(self):
        loans = [
            {"name": "Low APR", "balance": Decimal("2000"), "apr": Decimal("3"), "min_payment": Decimal("50")},
            {"name": "High APR", "balance": Decimal("2000"), "apr": Decimal("20"), "min_payment": Decimal("50")},
        ]
        result = simulate_payoff(loans, Decimal("200"), "avalanche")
        first_paid = min(result["payoff_order"], key=lambda p: p[1])
        self.assertEqual(first_paid[0], "High APR")

    def test_snowball_prioritizes_smaller_balance(self):
        loans = [
            {"name": "Big Balance", "balance": Decimal("5000"), "apr": Decimal("10"), "min_payment": Decimal("50")},
            {"name": "Small Balance", "balance": Decimal("500"), "apr": Decimal("10"), "min_payment": Decimal("25")},
        ]
        result = simulate_payoff(loans, Decimal("200"), "snowball")
        first_paid = min(result["payoff_order"], key=lambda p: p[1])
        self.assertEqual(first_paid[0], "Small Balance")

    def test_avalanche_never_pays_more_total_interest_than_snowball(self):
        # Classic property: avalanche is interest-optimal, so its total interest should be
        # less than or equal to snowball's for the same set of loans/extra payment.
        loans = [
            {"name": "Credit Card", "balance": Decimal("4000"), "apr": Decimal("22"), "min_payment": Decimal("80")},
            {"name": "Car Loan", "balance": Decimal("9000"), "apr": Decimal("6"), "min_payment": Decimal("220")},
            {"name": "Student Loan", "balance": Decimal("15000"), "apr": Decimal("5"), "min_payment": Decimal("150")},
        ]
        avalanche = simulate_payoff(loans, Decimal("300"), "avalanche")
        snowball = simulate_payoff(loans, Decimal("300"), "snowball")
        self.assertLessEqual(avalanche["total_interest"], snowball["total_interest"])

    def test_no_active_loans_returns_zero_result(self):
        result = simulate_payoff([{"name": "Paid Off", "balance": Decimal("0"), "apr": Decimal("5"), "min_payment": Decimal("50")}], Decimal("0"), "avalanche")
        self.assertEqual(result["total_months"], 0)
        self.assertEqual(result["payoff_order"], [])

    def test_insufficient_payment_hits_max_months(self):
        # Minimum payment doesn't even cover monthly interest, and no extra payment offered.
        loans = [{"name": "Runaway", "balance": Decimal("10000"), "apr": Decimal("30"), "min_payment": Decimal("5")}]
        result = simulate_payoff(loans, Decimal("0"), "avalanche", max_months=24)
        self.assertTrue(result["hit_max_months"])


class LoanPayoffViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        Account.objects.create(
            name="Student Loan", account_type="loan", balance=Decimal("15000"),
            interest_rate=Decimal("5.5"), minimum_payment=Decimal("150"),
        )
        Account.objects.create(
            name="Credit Card", account_type="loan", balance=Decimal("3000"),
            interest_rate=Decimal("21"), minimum_payment=Decimal("75"),
        )

    def test_page_loads_with_both_strategies(self):
        response = self.client.get(reverse("budget:loan_payoff"), {"extra_monthly_payment": "200"})
        self.assertEqual(response.status_code, 200)
        self.assertGreater(response.context["avalanche"]["total_months"], 0)
        self.assertGreater(response.context["snowball"]["total_months"], 0)
        self.assertContains(response, "Avalanche")
        self.assertContains(response, "Snowball")

    def test_flags_missing_rate_or_minimum(self):
        Account.objects.create(name="Personal Loan", account_type="loan", balance=Decimal("1000"))
        response = self.client.get(reverse("budget:loan_payoff"))
        self.assertIn("Personal Loan", response.context["missing_inputs"])
