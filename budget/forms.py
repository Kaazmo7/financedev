from decimal import Decimal

from django import forms

from .models import Account, Category, Loan


class CSVImportForm(forms.Form):
    DATE_FORMAT_CHOICES = [
        ("auto", "Auto-detect (ISO, MM/DD/YYYY, or MM/DD/YY)"),
        ("iso", "YYYY-MM-DD"),
        ("us", "MM/DD/YYYY"),
        ("us_short", "MM/DD/YY"),
    ]

    account = forms.ModelChoiceField(queryset=Account.objects.all())
    csv_file = forms.FileField(
        help_text="Any CSV export from your bank/credit union — column names don't have to "
        "match exactly if you fill in the mapping below."
    )

    # Column mapping overrides. Left blank, these default to 'date' / 'description' / 'amount'.
    date_column = forms.CharField(
        required=False, help_text="Header name for the date column (default: 'date')."
    )
    description_column = forms.CharField(
        required=False, help_text="Header name for the description column (default: 'description')."
    )
    amount_column = forms.CharField(
        required=False,
        help_text="Header name for a single signed amount column (default: 'amount'). "
        "Leave blank if your export uses separate debit/credit columns instead.",
    )
    debit_column = forms.CharField(
        required=False,
        help_text="Optional: header name for a 'money out' column, if your bank splits "
        "debit/credit instead of one signed amount column.",
    )
    credit_column = forms.CharField(
        required=False, help_text="Optional: header name for a 'money in' column."
    )
    date_format = forms.ChoiceField(choices=DATE_FORMAT_CHOICES, initial="auto", required=False)
    flip_sign = forms.BooleanField(
        required=False,
        help_text="Check this if your bank exports expenses as positive numbers "
        "(this app expects money out to be negative).",
    )


class LoanPayoffForm(forms.Form):
    extra_monthly_payment = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0"),
        initial=Decimal("0"),
        required=False,
        help_text="Extra amount you can put toward debt each month, on top of minimums.",
    )


class LoanForm(forms.ModelForm):
    class Meta:
        model = Loan
        fields = ["name", "balance", "apr", "minimum_payment", "servicer", "notes"]
        labels = {
            "apr": "APR (%)",
            "balance": "Current balance",
            "minimum_payment": "Minimum monthly payment",
        }
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class StudentLoanPlanForm(forms.Form):
    extra_monthly = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0"),
        initial=Decimal("0.00"),
        required=False,
        label="Extra monthly payment",
    )
    strategy = forms.ChoiceField(
        choices=[
            ("avalanche", "Avalanche — highest APR"),
            ("snowball", "Snowball — smallest balance"),
        ],
        initial="avalanche",
        required=False,
        widget=forms.RadioSelect,
    )


class TransactionEditForm(forms.Form):
    category = forms.ModelChoiceField(queryset=Category.objects.all(), required=False)
    is_transfer = forms.BooleanField(
        required=False,
        help_text="Money moving between your own accounts — excluded from budget/income totals.",
    )
    save_as_rule = forms.BooleanField(
        required=False, label="Always categorize matching transactions this way",
    )
    rule_keyword = forms.CharField(
        required=False,
        help_text="Substring to match future transaction descriptions against. "
        "Pre-filled from this transaction's description — edit it to be more general "
        "(e.g. just the merchant name) if you'd like.",
    )
