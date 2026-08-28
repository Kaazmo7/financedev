from decimal import Decimal

from django.core.management.base import BaseCommand

from budget.models import ContributionLimit

# Verified against irs.gov ("401(k) limit increases to $24,500 for 2026, IRA limit increases
# to $7,500", IRS Newsroom). The $7,500 IRA limit is the combined traditional+Roth annual cap
# for those under 50 -- applied here to Roth IRA since that's the account type this app tracks.
LIMITS_2026 = [
    # (account_type, limit, catch_up_limit)
    ("retirement_401k", Decimal("24500.00"), Decimal("8000.00")),
    ("roth_ira", Decimal("7500.00"), Decimal("1100.00")),
]


class Command(BaseCommand):
    help = "Seed verified 2026 IRS contribution limits for 401(k) and Roth IRA. Add future years by hand in the admin, or extend LIMITS_* here."

    def handle(self, *args, **options):
        created = 0
        for account_type, limit, catch_up in LIMITS_2026:
            _, was_created = ContributionLimit.objects.get_or_create(
                year=2026,
                account_type=account_type,
                defaults={"limit": limit, "catch_up_limit": catch_up},
            )
            if was_created:
                created += 1
        self.stdout.write(self.style.SUCCESS(f"Seeded {created} new 2026 contribution limit rows."))
