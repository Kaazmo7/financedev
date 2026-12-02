from django.urls import path

from . import views

app_name = "budget"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("transactions/", views.transactions_list, name="transactions_list"),
    path("transactions/<int:pk>/edit/", views.transaction_edit, name="transaction_edit"),
    path("import/", views.import_csv, name="import_csv"),
    path("loans/payoff/", views.loan_payoff, name="loan_payoff"),
    path("student-loans/", views.student_loans, name="student_loans"),
    path("student-loans/<int:pk>/edit/", views.student_loan_edit, name="student_loan_edit"),
    path("student-loans/<int:pk>/delete/", views.student_loan_delete, name="student_loan_delete"),
    path("paycheck-plan/", views.paycheck_plan, name="paycheck_plan"),
    path("net-worth/trend/", views.net_worth_trend, name="net_worth_trend"),
    path("goals/", views.goals, name="goals"),
    path("recurring/", views.recurring_status, name="recurring_status"),
    path("contributions/", views.contribution_room, name="contribution_room"),
    path("giving/", views.giving_report, name="giving_report"),
    path("summary/", views.monthly_summary, name="monthly_summary"),
    path("income/history/", views.income_history, name="income_history"),
    path("spending/trends/", views.spending_trends, name="spending_trends"),
]
