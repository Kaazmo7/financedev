from django.contrib import admin

from .models import (
    Account,
    Category,
    CategoryRule,
    ContributionLimit,
    Goal,
    IncomeProfile,
    Loan,
    NetWorthSnapshot,
    RecurringItem,
    Transaction,
)


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("name", "account_type", "balance", "is_liability", "interest_rate", "updated_at")
    list_filter = ("account_type", "is_liability")
    search_fields = ("name",)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "is_fixed", "monthly_budget")
    list_filter = ("group", "is_fixed")
    search_fields = ("name",)


@admin.register(CategoryRule)
class CategoryRuleAdmin(admin.ModelAdmin):
    list_display = ("keyword", "category", "priority")
    search_fields = ("keyword",)


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("date", "description", "amount", "account", "category", "is_transfer", "imported")
    list_filter = ("account", "category", "is_transfer", "imported")
    search_fields = ("description",)
    date_hierarchy = "date"


@admin.register(IncomeProfile)
class IncomeProfileAdmin(admin.ModelAdmin):
    list_display = (
        "label", "effective_date", "gross_pay_per_period", "net_pay_per_period", "pay_frequency",
        "tithe_percent", "tithe_basis", "is_active",
    )
    ordering = ("-effective_date",)


@admin.register(NetWorthSnapshot)
class NetWorthSnapshotAdmin(admin.ModelAdmin):
    list_display = ("date", "assets_total", "liabilities_total", "net_worth")
    ordering = ("-date",)


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("name", "goal_type", "target_amount", "current_amount", "progress_pct", "account", "target_date")
    list_filter = ("goal_type",)


@admin.register(RecurringItem)
class RecurringItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "expected_amount", "day_of_month", "is_active")
    list_filter = ("is_active", "category")


@admin.register(ContributionLimit)
class ContributionLimitAdmin(admin.ModelAdmin):
    list_display = ("year", "account_type", "limit", "catch_up_limit")
    list_filter = ("year", "account_type")


@admin.register(Loan)
class LoanAdmin(admin.ModelAdmin):
    list_display = ("name", "servicer", "balance", "apr", "minimum_payment")
    search_fields = ("name", "servicer")
