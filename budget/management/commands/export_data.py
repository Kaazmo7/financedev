import csv
from datetime import datetime
from pathlib import Path

from django.apps import apps
from django.core import serializers
from django.core.management.base import BaseCommand

from budget.models import Transaction


def budget_models():
    """Every concrete budget model, from the app registry, so a new model is
    part of the backup without editing this command."""
    return list(apps.get_app_config("budget").get_models())


class Command(BaseCommand):
    help = (
        "Export all app data as JSON (full fidelity, for backup/restore) and a "
        "transactions.csv (for spreadsheets/other tools). Writes into --out-dir "
        "(default: ./backups), timestamped."
    )

    def add_arguments(self, parser):
        parser.add_argument("--out-dir", default="backups")

    def handle(self, *args, **options):
        out_dir = Path(options["out_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        json_path = out_dir / f"financedev-export-{stamp}.json"
        objects = []
        for model in budget_models():
            objects.extend(model.objects.all())
        with open(json_path, "w") as f:
            f.write(serializers.serialize("json", objects, indent=2))

        csv_path = out_dir / f"transactions-{stamp}.csv"
        with open(csv_path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["date", "account", "category", "description", "amount", "is_transfer"])
            for tx in Transaction.objects.select_related("account", "category").order_by("date"):
                writer.writerow(
                    [tx.date, tx.account.name, tx.category.name if tx.category else "",
                     tx.description, tx.amount, tx.is_transfer]
                )

        self.stdout.write(self.style.SUCCESS(f"Wrote {json_path} and {csv_path}"))
