import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import ContributionLimit, PaycheckPlan
from .paycheck_plan import allocate, roth_annual


class AllocateTests(SimpleTestCase):
    def test_mixed_amounts_and_percents_leave_the_rest_unallocated(self):
        result = allocate(Decimal("4000.00"), [
            ("Bills", Decimal("1500.00"), False),
            ("Spending", Decimal("20"), True),       # 800.00
            ("Roth IRA", Decimal("500.00"), False),
        ])
        self.assertEqual([row["amount"] for row in result["rows"]],
                         [Decimal("1500.00"), Decimal("800.00"), Decimal("500.00")])
        self.assertEqual(result["rows"][1]["percent"], Decimal("20.0"))
        self.assertEqual(result["allocated"], Decimal("2800.00"))
        self.assertEqual(result["unallocated"], Decimal("1200.00"))
        self.assertFalse(result["over"])

    def test_exactly_100_percent_is_not_over(self):
        result = allocate(Decimal("4000.00"), [
            ("Bills", Decimal("3000.00"), False),
            ("Spending", Decimal("25"), True),
        ])
        self.assertEqual(result["unallocated"], Decimal("0.00"))
        self.assertFalse(result["over"])

    def test_percent_rounding_does_not_trip_the_guard(self):
        # 50% of 100.01 is 50.005, which rounds to 50.01 each — 100.02 shown — but the
        # plan is exactly 100%, not over.
        result = allocate(Decimal("100.01"), [
            ("A", Decimal("50"), True),
            ("B", Decimal("50"), True),
        ])
        self.assertFalse(result["over"])
        self.assertEqual(result["unallocated"], Decimal("0.00"))

    def test_over_100_percent_is_flagged_with_negative_unallocated(self):
        result = allocate(Decimal("3000.00"), [
            ("Bills", Decimal("2500.00"), False),
            ("Roth IRA", Decimal("20"), True),       # 600.00
        ])
        self.assertTrue(result["over"])
        self.assertEqual(result["unallocated"], Decimal("-100.00"))

    def test_zero_income_with_buckets_is_over(self):
        result = allocate(Decimal("0"), [("Bills", Decimal("10"), False)])
        self.assertTrue(result["over"])
        self.assertIsNone(result["rows"][0]["percent"])

    def test_no_bonus_income_is_an_empty_split(self):
        result = allocate(None, [("Loans", Decimal("0"), False), ("Savings", None, False)])
        self.assertFalse(result["over"])
        self.assertEqual(result["unallocated"], Decimal("0.00"))


class RothAnnualTests(SimpleTestCase):
    def test_monthly_is_annualized_under_the_limit(self):
        result = roth_annual(Decimal("583.33"), Decimal("7500.00"))
        self.assertEqual(result["annual"], Decimal("6999.96"))
        self.assertEqual(result["remaining"], Decimal("500.04"))
        self.assertEqual(result["over_by"], Decimal("0.00"))

    def test_over_the_limit(self):
        result = roth_annual(Decimal("700.00"), Decimal("7500.00"))
        self.assertEqual(result["annual"], Decimal("8400.00"))
        self.assertEqual(result["remaining"], Decimal("0.00"))
        self.assertEqual(result["over_by"], Decimal("900.00"))

    def test_no_limit_on_file(self):
        result = roth_annual(Decimal("500.00"), None)
        self.assertEqual(result["annual"], Decimal("6000.00"))
        self.assertIsNone(result["remaining"])
        self.assertIsNone(result["over_by"])


def _form_data(**overrides):
    data = {
        "take_home": "4000.00",
        "bills": "1500.00",
        "spending": "20", "spending_is_percent": "on",   # 800.00
        "extra_loan": "300.00",
        "roth": "10", "roth_is_percent": "on",           # 400.00 -> 4800.00/yr
        "taxable": "200.00",
        "emergency": "0",
        "bonus_income": "1000.00",
        "bonus_loan": "250.00",
        "bonus_savings": "500.00",
    }
    data.update(overrides)
    return data


class PaycheckPlanPageTests(TestCase):
    def setUp(self):
        User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")
        self.url = reverse("budget:paycheck_plan")

    def test_saved_plan_shows_split_bonus_and_links(self):
        ContributionLimit.objects.create(
            year=date.today().year, account_type="roth_ira", limit=Decimal("7000.00"),
            catch_up_limit=Decimal("1100.00"),  # not counted: catch-up is 50+ only
        )
        response = self.client.post(self.url, _form_data())
        self.assertRedirects(response, self.url)

        response = self.client.get(self.url)
        self.assertEqual(response.context["split"]["unallocated"], Decimal("800.00"))
        self.assertEqual(response.context["bonus"]["unallocated"], Decimal("250.00"))
        self.assertEqual(response.context["roth"]["annual"], Decimal("4800.00"))
        self.assertContains(response, "$2,200.00 under")
        # Base extra plus the bonus extra feeds the loan planner.
        self.assertContains(
            response, reverse("budget:student_loans") + "?extra_monthly=550.00",
        )
        followed = self.client.get(reverse("budget:student_loans"), {"extra_monthly": "550.00"})
        self.assertEqual(followed.context["extra"], Decimal("550.00"))

    def test_over_100_percent_is_not_saved(self):
        response = self.client.post(self.url, _form_data(bills="3000.00"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "more than take-home pay")
        self.assertFalse(PaycheckPlan.objects.exists())

    def test_bonus_over_its_income_is_not_saved(self):
        response = self.client.post(self.url, _form_data(bonus_savings="900.00"))
        self.assertContains(response, "more than the bonus income")
        self.assertFalse(PaycheckPlan.objects.exists())

    def test_editing_keeps_one_plan(self):
        self.client.post(self.url, _form_data())
        self.client.post(self.url, _form_data(take_home="4200.00"))
        self.assertEqual(PaycheckPlan.objects.count(), 1)
        self.assertEqual(PaycheckPlan.objects.get().take_home, Decimal("4200.00"))

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_plan_is_in_the_export(self):
        self.client.post(self.url, _form_data())
        with tempfile.TemporaryDirectory() as tmp:
            call_command("export_data", out_dir=tmp)
            payload = json.loads(next(Path(tmp).glob("financedev-export-*.json")).read_text())
        exported = [row for row in payload if row["model"] == "budget.paycheckplan"]
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["fields"]["take_home"], "4000.00")
