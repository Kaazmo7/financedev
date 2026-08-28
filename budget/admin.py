from django.contrib import admin

from .models import Account, Category, CategoryRule, IncomeProfile, Transaction


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("name", "account_type", "balance", "is_liability", "interest_rate", "updated_at")
    list_filter = ("account_type", "is_liability")
    search_fields = ("name",)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "is_fixed")
    list_filter = ("group", "is_fixed")
    search_fields = ("name",)


@admin.register(CategoryRule)
class CategoryRuleAdmin(admin.ModelAdmin):
    list_display = ("keyword", "category", "priority")
    search_fields = ("keyword",)


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("date", "description", "amount", "account", "category", "imported")
    list_filter = ("account", "category", "imported")
    search_fields = ("description",)
    date_hierarchy = "date"


@admin.register(IncomeProfile)
class IncomeProfileAdmin(admin.ModelAdmin):
    list_display = (
        "label", "gross_pay_per_period", "net_pay_per_period", "pay_frequency",
        "tithe_percent", "tithe_basis", "is_active",
    )
