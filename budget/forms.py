from django import forms

from .models import Account


class CSVImportForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.all())
    csv_file = forms.FileField(
        help_text="CSV with columns: date, description, amount. "
        "(Positive amount = money in, negative = money out.)"
    )
