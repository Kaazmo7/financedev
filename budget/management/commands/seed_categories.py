from django.core.management.base import BaseCommand

from budget.models import Category, CategoryRule

DEFAULT_CATEGORIES = [
    # (name, group, is_fixed)
    ("Paycheck", Category.GROUP_INCOME, True),
    ("Other Income", Category.GROUP_INCOME, False),

    ("Giving", Category.GROUP_GIVING, True),

    ("Housing", Category.GROUP_NEEDS, True),
    ("Utilities", Category.GROUP_NEEDS, True),
    ("Groceries", Category.GROUP_NEEDS, False),
    ("Transportation", Category.GROUP_NEEDS, False),
    ("Insurance", Category.GROUP_NEEDS, True),
    ("Health / Medical", Category.GROUP_NEEDS, False),
    ("Debt Minimum Payment", Category.GROUP_NEEDS, True),

    ("Dining Out", Category.GROUP_WANTS, False),
    ("Entertainment", Category.GROUP_WANTS, False),
    ("Subscriptions", Category.GROUP_WANTS, False),
    ("Shopping", Category.GROUP_WANTS, False),
    ("Travel", Category.GROUP_WANTS, False),

    ("Emergency Fund", Category.GROUP_SAVINGS_DEBT, True),
    ("Retirement Investing", Category.GROUP_SAVINGS_DEBT, True),
    ("Extra Loan Payment", Category.GROUP_SAVINGS_DEBT, False),
    ("Savings Goal", Category.GROUP_SAVINGS_DEBT, False),
]

# Simple keyword -> category starter rules. Case-insensitive substring match against the
# imported transaction description. Meant as a starting point, not exhaustive.
DEFAULT_RULES = [
    ("CHURCH", "Giving"),
    ("TITHE", "Giving"),
    ("RENT", "Housing"),
    ("MORTGAGE", "Housing"),
    ("ELECTRIC", "Utilities"),
    ("GAS COMPANY", "Utilities"),
    ("WATER DEPT", "Utilities"),
    ("INTERNET", "Utilities"),
    ("KROGER", "Groceries"),
    ("WALMART", "Groceries"),
    ("ALDI", "Groceries"),
    ("WHOLE FOODS", "Groceries"),
    ("SHELL", "Transportation"),
    ("EXXON", "Transportation"),
    ("UBER", "Transportation"),
    ("LYFT", "Transportation"),
    ("INSURANCE", "Insurance"),
    ("PHARMACY", "Health / Medical"),
    ("CVS", "Health / Medical"),
    ("DOORDASH", "Dining Out"),
    ("UBER EATS", "Dining Out"),
    ("STARBUCKS", "Dining Out"),
    ("RESTAURANT", "Dining Out"),
    ("NETFLIX", "Subscriptions"),
    ("SPOTIFY", "Subscriptions"),
    ("HULU", "Subscriptions"),
    ("AMAZON", "Shopping"),
    ("TARGET", "Shopping"),
    ("PAYROLL", "Paycheck"),
    ("DIRECT DEP", "Paycheck"),
]


class Command(BaseCommand):
    help = "Seed default budget categories and starter auto-categorization rules."

    def handle(self, *args, **options):
        created_categories = 0
        cat_by_name = {}
        for name, group, is_fixed in DEFAULT_CATEGORIES:
            cat, created = Category.objects.get_or_create(
                name=name, defaults={"group": group, "is_fixed": is_fixed}
            )
            cat_by_name[name] = cat
            if created:
                created_categories += 1

        created_rules = 0
        for keyword, category_name in DEFAULT_RULES:
            category = cat_by_name.get(category_name)
            if not category:
                continue
            _, created = CategoryRule.objects.get_or_create(
                keyword=keyword, defaults={"category": category}
            )
            if created:
                created_rules += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {created_categories} new categories and {created_rules} new rules "
                f"(existing ones left untouched)."
            )
        )
