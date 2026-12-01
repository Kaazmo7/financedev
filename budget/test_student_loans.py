import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .loan_payoff import plan_payoff
from .models import Loan

START = date(2026, 12, 1)


def _loan_row(rows, name):
    return next(row for row in rows if row["name"] == name)


class PlanPayoffTests(TestCase):
    def test_known_amortization(self):
        # $500 at 12% APR, $100 a month. Monthly rate is 1%, interest rounded half-up
        # to the cent. Hand schedule:
        #   500.00 + 5.00 - 100 = 405.00
        #   405.00 + 4.05 - 100 = 309.05
        #   309.05 + 3.09 - 100 = 212.14
        #   212.14 + 2.12 - 100 = 114.26
        #   114.26 + 1.14 - 100 = 15.40
        #    15.40 + 0.15 - 15.55 = 0
        loans = [{
            "name": "Note",
            "balance": Decimal("500.00"),
            "apr": Decimal("12"),
            "min_payment": Decimal("100"),
        }]
        result = plan_payoff(loans, Decimal("0"), "avalanche", start=START)

        self.assertIsNone(result["error"])
        self.assertEqual(result["months"], 6)
        self.assertEqual(result["payoff_date"], date(2027, 6, 1))
        self.assertEqual(result["total_interest"], Decimal("15.55"))
        self.assertEqual(result["loan_payoffs"], [{
            "name": "Note",
            "month": 6,
            "payoff_date": date(2027, 6, 1),
            "interest": Decimal("15.55"),
        }])

        expected = [
            (1, "5.00", "100.00", "405.00", date(2027, 1, 1)),
            (2, "4.05", "100.00", "309.05", date(2027, 2, 1)),
            (3, "3.09", "100.00", "212.14", date(2027, 3, 1)),
            (4, "2.12", "100.00", "114.26", date(2027, 4, 1)),
            (5, "1.14", "100.00", "15.40", date(2027, 5, 1)),
            (6, "0.15", "15.55", "0.00", date(2027, 6, 1)),
        ]
        self.assertEqual(len(result["schedule"]), len(expected))
        for row, (month, interest, payment, balance, when) in zip(result["schedule"], expected):
            self.assertEqual(row["month"], month)
            self.assertEqual(row["date"], when)
            self.assertEqual(row["interest"], Decimal(interest))
            self.assertEqual(row["payment"], Decimal(payment))
            self.assertEqual(row["balance"], Decimal(balance))

    def test_avalanche_and_snowball_pick_different_loans_first(self):
        loans = [
            {"name": "Small", "balance": Decimal("100"), "apr": Decimal("1"), "min_payment": Decimal("10")},
            {"name": "Large", "balance": Decimal("500"), "apr": Decimal("20"), "min_payment": Decimal("10")},
        ]
        avalanche = plan_payoff(loans, Decimal("150"), "avalanche", start=START)
        snowball = plan_payoff(loans, Decimal("150"), "snowball", start=START)

        self.assertIsNone(avalanche["error"])
        self.assertIsNone(snowball["error"])
        self.assertEqual(avalanche["loan_payoffs"][0]["name"], "Large")
        self.assertEqual(snowball["loan_payoffs"][0]["name"], "Small")
        self.assertNotEqual(
            avalanche["loan_payoffs"][0]["name"],
            snowball["loan_payoffs"][0]["name"],
        )

    def test_paid_off_minimum_rolls_into_the_next_loan(self):
        # A's $100 minimum pays off a $50 balance in month 1, so $50 is left over.
        # That leftover, and A's minimum in later months, go to B (the only loan left,
        # and the avalanche target). Without the rollover, B would only receive its $50.
        loans = [
            {"name": "A", "balance": Decimal("50"), "apr": Decimal("0"), "min_payment": Decimal("100")},
            {"name": "B", "balance": Decimal("300"), "apr": Decimal("10"), "min_payment": Decimal("50")},
        ]
        result = plan_payoff(loans, Decimal("0"), "avalanche", start=START)
        self.assertIsNone(result["error"])

        first = result["schedule"][0]
        self.assertEqual(_loan_row(first["loans"], "A")["balance"], Decimal("0.00"))
        # B: 300 + 2.50 interest - 50 minimum - 50 of A's leftover = 202.50
        b_first = _loan_row(first["loans"], "B")
        self.assertEqual(b_first["payment"], Decimal("100.00"))
        self.assertEqual(b_first["balance"], Decimal("202.50"))

        # Month 2 still has the full $150 budget (A's $100 + B's $50), all on B.
        # 202.50 + 1.69 interest - 150 = 54.19
        second = result["schedule"][1]
        b_second = _loan_row(second["loans"], "B")
        self.assertEqual(b_second["payment"], Decimal("150.00"))
        self.assertEqual(b_second["balance"], Decimal("54.19"))

    def test_rolled_minimum_follows_the_strategy(self):
        # Closer's $100 minimum clears a $40 balance, leaving $60. Snowball sends that
        # to Low (smaller balance). Avalanche sends it to High (higher APR).
        loans = [
            {"name": "Closer", "balance": Decimal("40"), "apr": Decimal("0"), "min_payment": Decimal("100")},
            {"name": "Low", "balance": Decimal("200"), "apr": Decimal("2"), "min_payment": Decimal("10")},
            {"name": "High", "balance": Decimal("800"), "apr": Decimal("18"), "min_payment": Decimal("10")},
        ]
        snow = plan_payoff(loans, Decimal("0"), "snowball", start=START)
        avalanche = plan_payoff(loans, Decimal("0"), "avalanche", start=START)

        self.assertEqual(_loan_row(snow["schedule"][0]["loans"], "Low")["payment"], Decimal("70.00"))
        self.assertEqual(_loan_row(snow["schedule"][0]["loans"], "High")["payment"], Decimal("10.00"))
        self.assertEqual(_loan_row(avalanche["schedule"][0]["loans"], "High")["payment"], Decimal("70.00"))
        self.assertEqual(_loan_row(avalanche["schedule"][0]["loans"], "Low")["payment"], Decimal("10.00"))

    def test_payment_that_never_covers_interest_returns_an_error(self):
        # 10,000 * 30% / 12 = $250.00 interest. A $5 payment cannot catch it.
        loans = [{
            "name": "Runaway",
            "balance": Decimal("10000"),
            "apr": Decimal("30"),
            "min_payment": Decimal("5"),
        }]
        result = plan_payoff(loans, Decimal("0"), "snowball", start=START)
        self.assertIn("does not cover", result["error"])
        self.assertIn("$5.00", result["error"])
        self.assertIn("$250.00", result["error"])
        self.assertIsNone(result["payoff_date"])
        self.assertIsNone(result["months"])
        self.assertEqual(result["schedule"], [])

    def test_extra_payment_shortens_the_payoff(self):
        loans = [{
            "name": "Note",
            "balance": Decimal("500.00"),
            "apr": Decimal("12"),
            "min_payment": Decimal("100"),
        }]
        minimum = plan_payoff(loans, Decimal("0"), "avalanche", start=START)
        extra = plan_payoff(loans, Decimal("50"), "avalanche", start=START)

        # Extra $50 makes the payment $150. Hand schedule finishes in 4 months:
        # 355.00, 208.55, 60.64, 0. Interest 5.00 + 3.55 + 2.09 + 0.61 = 11.25.
        self.assertEqual(extra["months"], 4)
        self.assertEqual(extra["payoff_date"], date(2027, 4, 1))
        self.assertEqual(extra["total_interest"], Decimal("11.25"))
        self.assertLess(extra["months"], minimum["months"])
        self.assertLess(extra["payoff_date"], minimum["payoff_date"])
        self.assertLess(extra["total_interest"], minimum["total_interest"])
        self.assertEqual(minimum["months"] - extra["months"], 2)
        self.assertEqual(minimum["total_interest"] - extra["total_interest"], Decimal("4.30"))

    def test_avalanche_interest_is_never_higher_than_snowball(self):
        loans = [
            {"name": "Credit Card", "balance": Decimal("4000"), "apr": Decimal("22"), "min_payment": Decimal("80")},
            {"name": "Car Loan", "balance": Decimal("9000"), "apr": Decimal("6"), "min_payment": Decimal("220")},
            {"name": "Student Loan", "balance": Decimal("15000"), "apr": Decimal("5"), "min_payment": Decimal("150")},
        ]
        avalanche = plan_payoff(loans, Decimal("300"), "avalanche", start=START)
        snowball = plan_payoff(loans, Decimal("300"), "snowball", start=START)
        self.assertIsNone(avalanche["error"])
        self.assertLessEqual(avalanche["total_interest"], snowball["total_interest"])

    def test_zero_balance_is_an_empty_plan(self):
        result = plan_payoff(
            [{"name": "Paid Off", "balance": Decimal("0"), "apr": Decimal("5"), "min_payment": Decimal("50")}],
            Decimal("0"),
            "avalanche",
            start=START,
        )
        self.assertIsNone(result["error"])
        self.assertEqual(result["months"], 0)
        self.assertEqual(result["loan_payoffs"], [])
        self.assertEqual(result["schedule"], [])


class StudentLoanPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", password="pw12345!")
        self.client.login(username="tester", password="pw12345!")

    def _sample_loan(self, **overrides):
        fields = {
            "name": "Note",
            "balance": Decimal("500.00"),
            "apr": Decimal("12.000"),
            "minimum_payment": Decimal("100.00"),
            "servicer": "Nelnet",
        }
        fields.update(overrides)
        return Loan.objects.create(**fields)

    def test_page_compares_extra_payment_with_minimums(self):
        self._sample_loan()
        response = self.client.get(reverse("budget:student_loans"), {
            "extra_monthly": "50",
            "strategy": "avalanche",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["plan"]["months"], 4)
        self.assertEqual(response.context["plan"]["total_interest"], Decimal("11.25"))
        self.assertEqual(response.context["months_saved"], 2)
        self.assertEqual(response.context["interest_saved"], Decimal("4.30"))
        self.assertContains(response, "2 months")
        self.assertContains(response, "$4.30")
        self.assertContains(response, "Nelnet")

    def test_strategy_toggle_changes_which_loan_is_first(self):
        self._sample_loan(name="Small", balance=Decimal("100.00"), apr=Decimal("1.000"), minimum_payment=Decimal("10.00"))
        self._sample_loan(name="Large", balance=Decimal("500.00"), apr=Decimal("20.000"), minimum_payment=Decimal("10.00"), servicer="")
        response = self.client.get(reverse("budget:student_loans"), {
            "extra_monthly": "150",
            "strategy": "snowball",
        })
        self.assertEqual(response.context["plan"]["loan_payoffs"][0]["name"], "Small")
        self.assertContains(response, "Snowball")

        response = self.client.get(reverse("budget:student_loans"), {
            "extra_monthly": "150",
            "strategy": "avalanche",
        })
        self.assertEqual(response.context["plan"]["loan_payoffs"][0]["name"], "Large")
        self.assertLessEqual(
            response.context["plan"]["total_interest"],
            response.context["other_plan"]["total_interest"],
        )
        self.assertContains(response, "versus Snowball")

    def test_old_payoff_url_redirects_to_the_planner(self):
        response = self.client.get(reverse("budget:loan_payoff"))
        self.assertRedirects(response, reverse("budget:student_loans"))

        response = self.client.get(
            reverse("budget:loan_payoff"), {"extra_monthly_payment": "200"},
        )
        self.assertRedirects(
            response, reverse("budget:student_loans") + "?extra_monthly=200",
        )

    def test_page_shows_the_never_pays_off_error(self):
        self._sample_loan(name="Runaway", balance=Decimal("10000.00"), apr=Decimal("30.000"), minimum_payment=Decimal("5.00"))
        response = self.client.get(reverse("budget:student_loans"))
        self.assertContains(response, "does not cover")
        self.assertContains(response, "$250.00")

    def test_create_edit_and_delete(self):
        response = self.client.post(reverse("budget:student_loans"), {
            "name": "Federal Unsubsidized",
            "balance": "8000.00",
            "apr": "6.530",
            "minimum_payment": "90.00",
            "servicer": "Nelnet",
            "notes": "in school",
        })
        self.assertRedirects(response, reverse("budget:student_loans"))
        loan = Loan.objects.get()
        self.assertEqual(loan.balance, Decimal("8000.00"))
        self.assertEqual(loan.apr, Decimal("6.530"))
        self.assertEqual(loan.servicer, "Nelnet")

        response = self.client.post(reverse("budget:student_loan_edit", args=[loan.pk]), {
            "name": "Federal Unsubsidized",
            "balance": "7500.00",
            "apr": "6.530",
            "minimum_payment": "90.00",
            "servicer": "MOHELA",
            "notes": "after a payment",
        })
        self.assertRedirects(response, reverse("budget:student_loans"))
        loan.refresh_from_db()
        self.assertEqual(loan.balance, Decimal("7500.00"))
        self.assertEqual(loan.servicer, "MOHELA")
        self.assertEqual(loan.notes, "after a payment")

        self.client.get(reverse("budget:student_loan_delete", args=[loan.pk]))
        self.assertEqual(Loan.objects.count(), 1)

        response = self.client.post(reverse("budget:student_loan_delete", args=[loan.pk]))
        self.assertRedirects(response, reverse("budget:student_loans"))
        self.assertEqual(Loan.objects.count(), 0)

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(reverse("budget:student_loans"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_loan_is_in_the_export(self):
        Loan.objects.create(
            name="Federal",
            balance=Decimal("5500.00"),
            apr=Decimal("5.500"),
            minimum_payment=Decimal("60.00"),
            servicer="Nelnet",
        )
        with tempfile.TemporaryDirectory() as tmp:
            call_command("export_data", out_dir=tmp)
            files = list(Path(tmp).glob("financedev-export-*.json"))
            self.assertEqual(len(files), 1)
            payload = json.loads(files[0].read_text())

        exported = [row for row in payload if row["model"] == "budget.loan"]
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["fields"]["name"], "Federal")
        self.assertEqual(exported[0]["fields"]["servicer"], "Nelnet")
        self.assertEqual(exported[0]["fields"]["balance"], "5500.00")
