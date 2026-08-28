from decimal import Decimal

from django import forms

from .models import Account


class CSVImportForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.all())
    csv_file = forms.FileField(
        help_text="CSV with columns: date, description, amount. "
        "(Positive amount = money in, negative = money out.)"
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
