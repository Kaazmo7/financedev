from django.urls import path

from . import views

app_name = "budget"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("transactions/", views.transactions_list, name="transactions_list"),
    path("import/", views.import_csv, name="import_csv"),
    path("loans/payoff/", views.loan_payoff, name="loan_payoff"),
]
