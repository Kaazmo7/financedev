import io
import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db.models.manager import BaseManager
from django.test import Client, TestCase
from django.urls import reverse

from .loan_payoff import simulate_payoff
from .models import (
    Account,
    Category,
    CategoryRule,
    ContributionLimit,
    Goal,
    IncomeProfile,
    NetWorthSnapshot,
    RecurringItem,
    Transaction,
)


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

    def test_nets_refunds_and_shows_uncategorized_spend(self):
        # Uncategorized -$80, groceries -$50, groceries refund +$20.
        # Needs is the net of the grocery rows. The uncategorized outflow is its
        # own line so the displayed actuals add up. The refund is not income.
        IncomeProfile.objects.update(effective_date=date(2026, 1, 1))
        Transaction.objects.create(
            account=self.checking, date="2026-08-03",
            description="Unknown debit", amount=Decimal("-80.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Kroger", amount=Decimal("-50.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-06",
            description="Kroger refund", amount=Decimal("20.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        needs_row = next(r for r in response.context["budget_rows"] if r["group"] == Category.GROUP_NEEDS)
        uncategorized = next(r for r in response.context["budget_rows"] if r["label"] == "Uncategorized")
        self.assertEqual(needs_row["actual"], Decimal("30.00"))
        self.assertEqual(uncategorized["actual"], Decimal("80.00"))
        self.assertEqual(
            sum(r["actual"] for r in response.context["budget_rows"]),
            Decimal("110.00"),
        )
        self.assertEqual(response.context["income_actual"], Decimal("0.00"))
        self.assertContains(response, "Uncategorized")

        summary = self.client.get(reverse("budget:monthly_summary") + "?month=2026-08")
        text = summary.context["fallback_summary"]
        self.assertIn("Needs: $30", text)
        self.assertIn("Uncategorized: $80", text)

    def test_income_counts_pay_and_uncategorized_deposits_not_refunds(self):
        paycheck = Category.objects.create(name="Paycheck", group=Category.GROUP_INCOME)
        Transaction.objects.create(
            account=self.checking, category=paycheck, date="2026-08-01",
            description="Payroll", amount=Decimal("2400.00"),
        )
        Transaction.objects.create(
            account=self.checking, date="2026-08-02",
            description="Venmo", amount=Decimal("15.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-06",
            description="Kroger refund", amount=Decimal("20.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        self.assertEqual(response.context["income_actual"], Decimal("2415.00"))
        labels = [r["label"] for r in response.context["budget_rows"]]
        self.assertNotIn("Uncategorized", labels)


class LogoutTests(TestCase):
    def setUp(self):
        User.objects.create_user("tester", password="pw12345!")
        self.client = Client(enforce_csrf_checks=True)
        self.client.login(username="tester", password="pw12345!")

    def test_logout_is_post_form_and_get_stays_logged_in(self):
        page = self.client.get(reverse("budget:dashboard"))
        self.assertContains(page, f'<form method="post" action="{reverse("logout")}">')
        self.assertContains(page, "csrfmiddlewaretoken")

        rejected = self.client.get(reverse("logout"))
        self.assertEqual(rejected.status_code, 405)
        still_in = self.client.get(reverse("budget:dashboard"))
        self.assertEqual(still_in.status_code, 200)

        token = self.client.cookies["csrftoken"].value
        logged_out = self.client.post(reverse("logout"), {"csrfmiddlewaretoken": token})
        self.assertRedirects(logged_out, reverse("login"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("budget:dashboard")).status_code, 302)


class CSVImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)
        CategoryRule.objects.create(keyword="KROGER", category=self.groceries)

    def _upload(self, csv_content, filename="transactions.csv", extra=None):
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = filename
        data = {"account": self.checking.id, "csv_file": upload}
        if extra:
            data.update(extra)
        return self.client.post(reverse("budget:import_csv"), data, follow=True)

    def test_preview_step_does_not_create_transactions(self):
        response = self._upload(
            "date,description,amount\n"
            "2026-08-01,KROGER #123,-54.32\n"
            "2026-08-02,DIRECT DEPOSIT PAYROLL,2400.00\n"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm Import")
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(response.context["new_count"], 2)
        self.assertEqual(response.context["auto_categorized_count"], 1)

    def test_confirm_step_creates_and_autocategorizes_transactions(self):
        self._upload(
            "date,description,amount\n"
            "2026-08-01,KROGER #123,-54.32\n"
            "2026-08-02,DIRECT DEPOSIT PAYROLL,2400.00\n"
        )
        response = self.client.post(reverse("budget:import_csv"), {"step": "confirm"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 2)

        kroger_tx = Transaction.objects.get(description__icontains="KROGER")
        self.assertEqual(kroger_tx.category, self.groceries)
        self.assertEqual(kroger_tx.amount, Decimal("-54.32"))

    def test_confirm_without_preview_shows_error(self):
        response = self.client.post(reverse("budget:import_csv"), {"step": "confirm"}, follow=True)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertContains(response, "expired")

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
        self.assertContains(response, "find all the mapped columns")

    def test_flags_transaction_already_in_db_as_duplicate(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-01",
            description="KROGER #123", amount=Decimal("-54.32"),
        )
        response = self._upload("date,description,amount\n2026-08-01,KROGER #123,-54.32\n")
        self.assertEqual(response.context["duplicate_count"], 1)
        self.assertEqual(response.context["new_count"], 0)

    def test_duplicate_skipped_by_default_on_confirm(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-01",
            description="KROGER #123", amount=Decimal("-54.32"),
        )
        self._upload("date,description,amount\n2026-08-01,KROGER #123,-54.32\n")
        self.client.post(reverse("budget:import_csv"), {"step": "confirm"}, follow=True)
        # Still just the one original transaction — the duplicate wasn't imported.
        self.assertEqual(Transaction.objects.count(), 1)

    def test_include_duplicates_checkbox_imports_anyway(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-01",
            description="KROGER #123", amount=Decimal("-54.32"),
        )
        self._upload("date,description,amount\n2026-08-01,KROGER #123,-54.32\n")
        self.client.post(
            reverse("budget:import_csv"), {"step": "confirm", "include_duplicates": "on"}, follow=True
        )
        self.assertEqual(Transaction.objects.count(), 2)

    def test_repeated_row_within_same_file_flagged_as_duplicate(self):
        response = self._upload(
            "date,description,amount\n"
            "2026-08-01,KROGER #123,-54.32\n"
            "2026-08-01,KROGER #123,-54.32\n"
        )
        self.assertEqual(response.context["new_count"], 1)
        self.assertEqual(response.context["duplicate_count"], 1)

    def test_confirm_rechecks_db_and_skips_row_flagged_not_duplicate(self):
        # Preview stores is_duplicate=False. The same Coffee -4.50 row is in the
        # database by confirm time (imported elsewhere, or the flag was stale).
        self._upload("date,description,amount\n2026-08-01,Coffee,-4.50\n")
        from budget.views import CSV_PREVIEW_SESSION_KEY

        preview = self.client.session[CSV_PREVIEW_SESSION_KEY]
        self.assertFalse(preview["rows"][0]["is_duplicate"])
        Transaction.objects.create(
            account=self.checking, date="2026-08-01", description="Coffee",
            amount=Decimal("-4.50"),
        )
        self.client.post(reverse("budget:import_csv"), {"step": "confirm"}, follow=True)
        self.assertEqual(
            Transaction.objects.filter(description="Coffee", amount=Decimal("-4.50")).count(),
            1,
        )

    def test_confirm_rolls_back_when_a_later_row_fails(self):
        self._upload(
            "date,description,amount\n"
            "2026-08-01,Coffee,-4.50\n"
            "2026-08-02,Tea,-3.00\n"
        )
        real_create = Transaction.objects.create

        def flaky(*args, **kwargs):
            if kwargs.get("description") == "Tea":
                raise RuntimeError("boom")
            return real_create(*args, **kwargs)

        with patch("budget.views.Transaction.objects.create", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("budget:import_csv"), {"step": "confirm"})
        self.assertEqual(Transaction.objects.count(), 0)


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


class TransferHandlingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.savings = Account.objects.create(name="Savings", account_type="savings", balance=500)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)

    def test_transfer_excluded_from_actual_spend(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Move to savings", amount=Decimal("-200.00"), is_transfer=True,
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-06",
            description="Kroger", amount=Decimal("-50.00"), is_transfer=False,
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        needs_row = next(r for r in response.context["budget_rows"] if r["group"] == Category.GROUP_NEEDS)
        self.assertEqual(needs_row["actual"], Decimal("50.00"))

    def test_transfer_excluded_from_income(self):
        Transaction.objects.create(
            account=self.savings, date="2026-08-06",
            description="From checking", amount=Decimal("200.00"), is_transfer=True,
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        self.assertEqual(response.context["income_actual"], Decimal("0.00"))


class TransactionEditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)
        self.dining = Category.objects.create(name="Dining Out", group=Category.GROUP_WANTS)
        self.tx = Transaction.objects.create(
            account=self.checking, date="2026-08-05", description="MYSTERY MERCHANT",
            amount=Decimal("-25.00"),
        )

    def test_edit_updates_category_and_transfer_flag(self):
        response = self.client.post(
            reverse("budget:transaction_edit", args=[self.tx.pk]),
            {"category": self.dining.id, "is_transfer": "on"},
        )
        self.assertEqual(response.status_code, 302)
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.category, self.dining)
        self.assertTrue(self.tx.is_transfer)

    def test_save_as_rule_creates_category_rule(self):
        self.client.post(
            reverse("budget:transaction_edit", args=[self.tx.pk]),
            {
                "category": self.dining.id,
                "save_as_rule": "on",
                "rule_keyword": "MYSTERY MERCHANT",
            },
        )
        rule = CategoryRule.objects.get(keyword="MYSTERY MERCHANT")
        self.assertEqual(rule.category, self.dining)

    def test_next_redirect_rejects_offsite_urls(self):
        edit_url = reverse("budget:transaction_edit", args=[self.tx.pk])
        safe = "/transactions/?month=2026-08"
        response = self.client.post(edit_url, {"category": self.dining.id, "next": safe})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], safe)

        for evil in ("//evil.example", "https://evil.example/phish", "http://evil.example"):
            response = self.client.post(edit_url, {"category": self.dining.id, "next": evil})
            self.assertEqual(response.status_code, 302)
            self.assertNotIn("evil.example", response["Location"])
            self.assertEqual(response["Location"], reverse("budget:transactions_list"))


class ExportDataTests(TestCase):
    def test_export_includes_every_budget_model(self):
        account = Account.objects.create(name="Checking", account_type="checking", balance=Decimal("25.00"))
        category = Category.objects.create(name="Dining Out", group=Category.GROUP_WANTS)
        CategoryRule.objects.create(keyword="COFFEE", category=category)
        Transaction.objects.create(
            account=account, category=category, date=date(2026, 8, 1),
            description="Coffee", amount=Decimal("-4.50"),
        )
        IncomeProfile.objects.create(gross_pay_per_period=Decimal("2000.00"), pay_frequency="monthly")
        NetWorthSnapshot.objects.create(
            date=date(2026, 8, 1), assets_total=Decimal("25.00"),
            liabilities_total=Decimal("0.00"), net_worth=Decimal("25.00"),
        )
        Goal.objects.create(name="Emergency Fund", target_amount=Decimal("1000.00"))
        RecurringItem.objects.create(
            name="Rent", category=category, expected_amount=Decimal("-900.00"), day_of_month=1,
        )
        ContributionLimit.objects.create(
            year=2026, account_type="roth_ira", limit=Decimal("7500.00"),
        )

        queried = []
        original_all = BaseManager.all

        def spy(self):
            model = getattr(self, "model", None)
            if model is not None and model._meta.app_label == "budget":
                queried.append(model)
            return original_all(self)

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(BaseManager, "all", spy):
                call_command("export_data", out_dir=tmp)
            files = list(Path(tmp).glob("financedev-export-*.json"))
            self.assertEqual(len(files), 1)
            payload = json.loads(files[0].read_text())

        registry = list(apps.get_app_config("budget").get_models())
        self.assertEqual(set(queried), set(registry))
        exported = {row["model"] for row in payload}
        self.assertEqual(
            exported,
            {model._meta.label_lower for model in registry if model.objects.exists()},
        )


class NetWorthTrendTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        Account.objects.create(name="Checking", account_type="checking", balance=1000)

    def test_dashboard_records_snapshot_for_current_month(self):
        today = date.today()
        self.client.get(reverse("budget:dashboard"))
        snapshot = NetWorthSnapshot.objects.get(date=date(today.year, today.month, 1))
        self.assertEqual(snapshot.net_worth, Decimal("1000.00"))

    def test_dashboard_does_not_backdate_snapshot_for_past_month(self):
        self.client.get(reverse("budget:dashboard") + "?month=2020-01")
        self.assertFalse(NetWorthSnapshot.objects.filter(date="2020-01-01").exists())

    def test_trend_page_loads(self):
        NetWorthSnapshot.objects.create(
            date="2026-07-01", assets_total=Decimal("900"), liabilities_total=Decimal("0"),
            net_worth=Decimal("900"),
        )
        NetWorthSnapshot.objects.create(
            date="2026-08-01", assets_total=Decimal("1000"), liabilities_total=Decimal("0"),
            net_worth=Decimal("1000"),
        )
        response = self.client.get(reverse("budget:net_worth_trend"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "polyline")


class GoalsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.savings = Account.objects.create(name="HYSA", account_type="savings", balance=Decimal("1500"))

    def test_goal_linked_to_account_tracks_balance(self):
        goal = Goal.objects.create(
            name="Emergency Fund", goal_type=Goal.GOAL_EMERGENCY_FUND,
            target_amount=Decimal("6000"), account=self.savings,
        )
        self.assertEqual(goal.current_amount, Decimal("1500"))
        self.assertEqual(goal.progress_pct, Decimal("25.0"))
        self.assertEqual(goal.remaining, Decimal("4500"))

    def test_goal_progress_caps_at_100_percent(self):
        goal = Goal.objects.create(
            name="Overfunded", goal_type=Goal.GOAL_SAVINGS,
            target_amount=Decimal("1000"), manual_current_amount=Decimal("2000"),
        )
        self.assertEqual(goal.progress_pct, Decimal("100"))
        self.assertEqual(goal.remaining, Decimal("0.00"))

    def test_goals_page_loads(self):
        response = self.client.get(reverse("budget:goals"))
        self.assertEqual(response.status_code, 200)


class RecurringStatusTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.rent_cat = Category.objects.create(name="Housing", group=Category.GROUP_NEEDS)
        self.recurring = RecurringItem.objects.create(
            name="Rent", category=self.rent_cat, expected_amount=Decimal("-900"), day_of_month=1,
        )

    def test_shows_not_posted_when_no_matching_transaction(self):
        response = self.client.get(reverse("budget:recurring_status") + "?month=2026-08")
        row = response.context["items"][0]
        self.assertFalse(row["posted"])

    def test_shows_posted_when_matching_transaction_exists(self):
        Transaction.objects.create(
            account=self.checking, category=self.rent_cat, date="2026-08-01",
            description="Rent payment", amount=Decimal("-900"),
        )
        response = self.client.get(reverse("budget:recurring_status") + "?month=2026-08")
        row = response.context["items"][0]
        self.assertTrue(row["posted"])


class ContributionRoomTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.roth = Account.objects.create(name="Roth IRA", account_type="roth_ira", balance=Decimal("3000"))
        ContributionLimit.objects.create(
            year=date.today().year, account_type="roth_ira",
            limit=Decimal("7500.00"), catch_up_limit=Decimal("1100.00"),
        )

    def test_computes_remaining_room_from_ytd_contributions(self):
        this_year = date.today().year
        Transaction.objects.create(
            account=self.roth, date=date(this_year, 3, 1), description="Contribution",
            amount=Decimal("2000.00"),
        )
        response = self.client.get(reverse("budget:contribution_room"))
        row = next(r for r in response.context["rows"] if "Roth" in r["label"])
        self.assertEqual(row["contributed"], Decimal("2000.00"))
        # Room left uses the base limit plus catch-up. Nothing on the user records
        # age, so the catch-up amount is included rather than shown only as a note.
        self.assertEqual(row["remaining"], Decimal("6600.00"))
        self.assertEqual(row["effective_limit"], Decimal("8600.00"))

    def test_transfer_is_not_counted_as_a_contribution(self):
        this_year = date.today().year
        Transaction.objects.create(
            account=self.roth, date=date(this_year, 2, 1),
            description="Transfer from checking", amount=Decimal("500.00"), is_transfer=True,
        )
        Transaction.objects.create(
            account=self.roth, date=date(this_year, 3, 1),
            description="Contribution", amount=Decimal("2000.00"),
        )
        response = self.client.get(reverse("budget:contribution_room"))
        row = next(r for r in response.context["rows"] if "Roth" in r["label"])
        self.assertEqual(row["contributed"], Decimal("2000.00"))

    def test_catch_up_is_included_in_the_limit_and_room_left(self):
        this_year = date.today().year
        Transaction.objects.create(
            account=self.roth, date=date(this_year, 3, 1),
            description="Contribution", amount=Decimal("2000.00"),
        )
        response = self.client.get(reverse("budget:contribution_room"))
        row = next(r for r in response.context["rows"] if "Roth" in r["label"])
        self.assertEqual(row["limit"], Decimal("7500.00"))
        self.assertEqual(row["catch_up_limit"], Decimal("1100.00"))
        self.assertEqual(row["effective_limit"], Decimal("8600.00"))
        self.assertEqual(row["remaining"], Decimal("6600.00"))
        self.assertContains(response, "8,600.00")
        self.assertContains(response, "6,600.00")
        self.assertContains(response, "No date of birth")


class GivingReportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.giving = Category.objects.create(name="Giving", group=Category.GROUP_GIVING, is_fixed=True)

    def test_totals_giving_by_month_and_year(self):
        Transaction.objects.create(
            account=self.checking, category=self.giving, date="2026-01-15",
            description="Church", amount=Decimal("-300.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.giving, date="2026-02-15",
            description="Church", amount=Decimal("-300.00"),
        )
        response = self.client.get(reverse("budget:giving_report") + "?year=2026")
        self.assertEqual(response.context["total"], Decimal("600.00"))

    def test_refund_reduces_giving_total(self):
        Transaction.objects.create(
            account=self.checking, category=self.giving, date="2026-03-01",
            description="Church", amount=Decimal("-100.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.giving, date="2026-03-20",
            description="Giving refund", amount=Decimal("25.00"),
        )
        response = self.client.get(reverse("budget:giving_report") + "?year=2026")
        march = next(r for r in response.context["rows"] if r["month"] == 3)
        self.assertEqual(march["amount"], Decimal("75.00"))
        self.assertEqual(response.context["total"], Decimal("75.00"))


class MonthlySummaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        IncomeProfile.objects.create(
            gross_pay_per_period=Decimal("3000.00"), net_pay_per_period=Decimal("2400.00"),
            pay_frequency="biweekly",
        )

    def test_summary_page_loads_with_fallback_when_ai_disabled(self):
        response = self.client.get(reverse("budget:monthly_summary"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["ai_enabled"])
        self.assertIsNone(response.context["ai_summary"])
        self.assertIn("summary", response.context["fallback_summary"])


class AiModuleTests(TestCase):
    def test_disabled_by_default_returns_none(self):
        from budget import ai
        self.assertFalse(ai.is_enabled())
        self.assertIsNone(ai.categorize_with_ollama("KROGER", ["Groceries"]))
        self.assertIsNone(ai.generate_summary_with_ollama("hello"))

    def test_categorize_parses_matching_response(self):
        from unittest.mock import patch, MagicMock
        from django.test import override_settings
        from budget import ai

        mock_response = MagicMock()
        mock_response.json.return_value = {"response": "Groceries"}
        mock_response.raise_for_status.return_value = None

        with override_settings(OLLAMA_ENABLED=True):
            with patch("budget.ai.requests.post", return_value=mock_response) as mock_post:
                result = ai.categorize_with_ollama("KROGER #123", ["Groceries", "Dining Out"])
                self.assertEqual(result, "Groceries")
                self.assertTrue(mock_post.called)

    def test_categorize_returns_none_on_request_failure(self):
        from unittest.mock import patch
        from django.test import override_settings
        import requests
        from budget import ai

        with override_settings(OLLAMA_ENABLED=True):
            with patch("budget.ai.requests.post", side_effect=requests.ConnectionError("no server")):
                result = ai.categorize_with_ollama("KROGER #123", ["Groceries"])
                self.assertIsNone(result)

    def test_categorize_returns_none_when_response_not_in_list(self):
        from unittest.mock import patch, MagicMock
        from django.test import override_settings
        from budget import ai

        mock_response = MagicMock()
        mock_response.json.return_value = {"response": "NONE"}
        mock_response.raise_for_status.return_value = None

        with override_settings(OLLAMA_ENABLED=True):
            with patch("budget.ai.requests.post", return_value=mock_response):
                result = ai.categorize_with_ollama("???", ["Groceries", "Dining Out"])
                self.assertIsNone(result)


class FlexibleCSVImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)

    def _confirm(self):
        return self.client.post(reverse("budget:import_csv"), {"step": "confirm"}, follow=True)

    def test_custom_column_names(self):
        csv_content = (
            "Transaction Date,Memo,Amt\n"
            "08/01/2026,Coffee Shop,-4.50\n"
        )
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = "custom.csv"
        preview = self.client.post(
            reverse("budget:import_csv"),
            {
                "account": self.checking.id, "csv_file": upload,
                "date_column": "Transaction Date", "description_column": "Memo",
                "amount_column": "Amt", "date_format": "us",
            },
            follow=True,
        )
        self.assertEqual(preview.status_code, 200)
        response = self._confirm()
        self.assertEqual(response.status_code, 200)
        tx = Transaction.objects.get(description="Coffee Shop")
        self.assertEqual(tx.date, date(2026, 8, 1))
        self.assertEqual(tx.amount, Decimal("-4.50"))

    def test_debit_credit_split_columns(self):
        csv_content = (
            "date,description,debit,credit\n"
            "2026-08-01,Rent,900.00,\n"
            "2026-08-02,Paycheck,,2400.00\n"
        )
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = "splitcols.csv"
        self.client.post(
            reverse("budget:import_csv"),
            {
                "account": self.checking.id, "csv_file": upload,
                "debit_column": "debit", "credit_column": "credit",
            },
            follow=True,
        )
        response = self._confirm()
        self.assertEqual(response.status_code, 200)
        rent = Transaction.objects.get(description="Rent")
        paycheck = Transaction.objects.get(description="Paycheck")
        self.assertEqual(rent.amount, Decimal("-900.00"))
        self.assertEqual(paycheck.amount, Decimal("2400.00"))

    def test_flip_sign_option(self):
        csv_content = "date,description,amount\n2026-08-01,Groceries,54.32\n"
        upload = io.BytesIO(csv_content.encode("utf-8"))
        upload.name = "flipped.csv"
        self.client.post(
            reverse("budget:import_csv"),
            {"account": self.checking.id, "csv_file": upload, "flip_sign": "on"},
            follow=True,
        )
        response = self._confirm()
        self.assertEqual(response.status_code, 200)
        tx = Transaction.objects.get(description="Groceries")
        self.assertEqual(tx.amount, Decimal("-54.32"))


class CategoryBudgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.groceries = Category.objects.create(
            name="Groceries", group=Category.GROUP_NEEDS, monthly_budget=Decimal("400.00")
        )
        self.dining = Category.objects.create(name="Dining Out", group=Category.GROUP_WANTS)

    def test_category_with_budget_appears_on_dashboard(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Kroger", amount=Decimal("-120.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        rows = response.context["category_budget_rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Groceries")
        self.assertEqual(rows[0]["actual"], Decimal("120.00"))
        self.assertEqual(rows[0]["planned"], Decimal("400.00"))

    def test_category_actual_nets_refunds(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Kroger", amount=Decimal("-50.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-06",
            description="Kroger refund", amount=Decimal("20.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        rows = response.context["category_budget_rows"]
        self.assertEqual(rows[0]["actual"], Decimal("30.00"))

    def test_category_without_budget_not_included(self):
        Transaction.objects.create(
            account=self.checking, category=self.dining, date="2026-08-05",
            description="Restaurant", amount=Decimal("-30.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        names = [r["name"] for r in response.context["category_budget_rows"]]
        self.assertNotIn("Dining Out", names)

    def test_category_alert_fires_at_90_percent(self):
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-05",
            description="Big shop", amount=Decimal("-380.00"),
        )
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-08")
        alert_labels = [a["label"] for a in response.context["alerts"]]
        self.assertIn("Groceries", alert_labels)


class TransactionSearchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.shopping = Category.objects.create(name="Shopping", group=Category.GROUP_WANTS)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)
        Transaction.objects.create(
            account=self.checking, category=self.shopping, date="2026-03-01",
            description="AMAZON.COM ORDER", amount=Decimal("-30.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date="2026-08-01",
            description="KROGER", amount=Decimal("-50.00"),
        )

    def test_search_finds_transaction_outside_current_month(self):
        response = self.client.get(reverse("budget:transactions_list"), {"q": "amazon"})
        self.assertTrue(response.context["search_mode"])
        descriptions = [tx.description for tx in response.context["transactions"]]
        self.assertIn("AMAZON.COM ORDER", descriptions)
        self.assertNotIn("KROGER", descriptions)

    def test_category_filter_narrows_results(self):
        response = self.client.get(
            reverse("budget:transactions_list"),
            {"month": "2026-08", "category": self.groceries.id},
        )
        self.assertFalse(response.context["search_mode"])
        descriptions = [tx.description for tx in response.context["transactions"]]
        self.assertEqual(descriptions, ["KROGER"])

    def test_category_filter_combines_with_search(self):
        Transaction.objects.create(
            account=self.checking, category=self.shopping, date="2026-03-15",
            description="AMAZON BOOKS", amount=Decimal("-12.00"),
        )
        response = self.client.get(
            reverse("budget:transactions_list"), {"q": "amazon", "category": self.groceries.id}
        )
        self.assertTrue(response.context["search_mode"])
        self.assertEqual(list(response.context["transactions"]), [])

    def test_no_query_defaults_to_month_scoped(self):
        response = self.client.get(reverse("budget:transactions_list") + "?month=2026-08")
        self.assertFalse(response.context["search_mode"])
        descriptions = [tx.description for tx in response.context["transactions"]]
        self.assertEqual(descriptions, ["KROGER"])


class IncomeHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.old_profile = IncomeProfile.objects.create(
            label="First job", effective_date=date(2025, 1, 1),
            gross_pay_per_period=Decimal("2000.00"), pay_frequency="biweekly",
        )
        self.new_profile = IncomeProfile.objects.create(
            label="After raise", effective_date=date(2026, 6, 1),
            gross_pay_per_period=Decimal("3000.00"), pay_frequency="biweekly",
        )

    def test_dashboard_uses_profile_in_effect_for_past_month(self):
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-03")
        self.assertEqual(response.context["income_profile"], self.old_profile)

    def test_dashboard_uses_newer_profile_after_its_effective_date(self):
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-07")
        self.assertEqual(response.context["income_profile"], self.new_profile)

    def test_dashboard_uses_no_profile_before_any_effective_date(self):
        response = self.client.get(reverse("budget:dashboard") + "?month=2024-01")
        self.assertIsNone(response.context["income_profile"])

    def test_income_history_page_lists_both_profiles(self):
        response = self.client.get(reverse("budget:income_history"))
        self.assertEqual(response.status_code, 200)
        labels = [r["profile"].label for r in response.context["rows"]]
        self.assertIn("First job", labels)
        self.assertIn("After raise", labels)

    def test_inactive_profile_excluded_from_selection(self):
        self.new_profile.is_active = False
        self.new_profile.save()
        response = self.client.get(reverse("budget:dashboard") + "?month=2026-07")
        self.assertEqual(response.context["income_profile"], self.old_profile)


class SpendingTrendsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.checking = Account.objects.create(name="Checking", account_type="checking", balance=1000)
        self.groceries = Category.objects.create(name="Groceries", group=Category.GROUP_NEEDS)

    def test_page_loads_with_chart_series_for_all_groups(self):
        response = self.client.get(reverse("budget:spending_trends"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["chart_series"]), 4)
        self.assertEqual(len(response.context["month_labels"]), 6)

    def test_category_table_includes_recent_spend(self):
        today = date.today()
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date=today,
            description="Kroger", amount=Decimal("-75.00"),
        )
        response = self.client.get(reverse("budget:spending_trends"))
        names = [row["name"] for row in response.context["category_table"]]
        self.assertIn("Groceries", names)
        groceries_row = next(r for r in response.context["category_table"] if r["name"] == "Groceries")
        self.assertEqual(sum(groceries_row["month_values"]), Decimal("75.00"))

    def test_category_table_nets_refunds_and_shows_uncategorized(self):
        today = date.today()
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date=today,
            description="Kroger", amount=Decimal("-50.00"),
        )
        Transaction.objects.create(
            account=self.checking, category=self.groceries, date=today,
            description="Kroger refund", amount=Decimal("20.00"),
        )
        Transaction.objects.create(
            account=self.checking, date=today,
            description="Mystery debit", amount=Decimal("-80.00"),
        )
        response = self.client.get(reverse("budget:spending_trends"))
        groceries_row = next(r for r in response.context["category_table"] if r["name"] == "Groceries")
        self.assertEqual(sum(groceries_row["month_values"]), Decimal("30.00"))
        uncategorized = next(r for r in response.context["category_table"] if r["name"] == "Uncategorized")
        self.assertEqual(sum(uncategorized["month_values"]), Decimal("80.00"))
        self.assertContains(response, "Uncategorized")
