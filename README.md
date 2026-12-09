# Finance Dev

A self-hosted, single-user Django app for a post-college, single-income money plan: a monthly paycheck plan, loan payoff, Roth/investing, and keeping spending in check. Works on a phone and a laptop.

[![tests](https://github.com/Kaazmo7/financedev/actions/workflows/test.yml/badge.svg)](https://github.com/Kaazmo7/financedev/actions/workflows/test.yml)

## Screenshots

![Dashboard: budget vs actual, category budgets, net worth, recent transactions](docs/images/dashboard.png)

![Paycheck plan](docs/images/paycheck-plan.png)

![Student loan payoff planner](docs/images/student-loans.png)

<table>
  <tr>
    <td><img src="docs/images/dashboard-mobile.png" alt="Dashboard on a phone" width="300"></td>
    <td><img src="docs/images/paycheck-plan-mobile.png" alt="Paycheck plan on a phone" width="300"></td>
  </tr>
</table>

## Features

- **Monthly paycheck plan** (`/paycheck-plan/`): split take-home pay into six buckets (bills & fixed costs, spending, extra loan payment, Roth IRA, taxable investing, emergency fund). Each bucket is a dollar amount or a percent of take-home, and the page shows what is left unallocated (the form rejects a plan that adds up to more than take-home). Optional spouse income is a separate bonus pot split between an extra loan payment and savings. The Roth bucket is annualized and checked against the plain annual IRA limit for the current year (no age-50 catch-up). The combined extra loan payment links to the loan planner with `?extra_monthly=` filled in.
- **Student loan payoff planner** (`/student-loans/`): add, edit and delete loans, then get an avalanche or snowball plan with payoff dates and total interest, compared with minimum-only payments and with the other strategy.
- **Dashboard**: planned vs. actual spend per budget group for the month, per-category budgets, net worth, recent transactions, and an alert when a group or category crosses 90% of its planned spend.
- **Transactions**: month view, all-time search, category filter, and an edit page to recategorize, mark a transfer, or save the fix as an auto-categorization rule.
- **CSV import**: map columns, split debit/credit, pick a date format, flip signs. Every upload shows a preview first (parsed row, detected category, new vs. likely duplicate). Duplicates against existing transactions or within the same file are skipped unless you tick them.
- **Net worth trend**: a snapshot is recorded when you view the current month's dashboard and charted over time.
- **Spending trends**: 6 months of spend by group, plus a category-by-month table.
- **Goals**: emergency fund and named savings goals, with a suggested emergency-fund target from trailing 3-month spending.
- **Income history**: each pay change is a new Income Profile with an effective date, so past months keep their old plan.
- **Recurring bills**: expected fixed items flagged posted, not yet posted, or overdue.
- **Contribution room**: year-to-date 401(k) and Roth IRA contributions vs. the IRS limits on file.
- **Giving report**: year-end giving total by month.
- **Monthly summary**: a plain-language recap of the month.
- **Optional local Ollama assist**: categorizes transactions the keyword rules miss and writes the monthly summary. Off by default.
- **Export/backup**: `export_data` writes a JSON dump and a transactions CSV.
- **Mobile layout**: responsive templates with phone breakpoints at 640px.

## Tech stack

- Python 3.11 (Docker and CI), Django 5.2
- SQLite
- Server-rendered Django templates
- WhiteNoise for static files
- gunicorn in Docker
- GitHub Actions CI (migration check plus the test suite)
- Fly.io deploy config (`fly.toml`, one machine with a volume for the SQLite file)

## Run locally

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py seed_categories             # default categories + starter auto-categorization rules
python manage.py seed_contribution_limits    # verified 2026 IRS 401(k)/Roth IRA limits
python manage.py createsuperuser             # your login for the app and /admin/

python manage.py runserver
```

Visit `http://127.0.0.1:8000/` and log in. In `/admin/`, add your Accounts (loan accounts count as liabilities), an Income Profile, and optionally Category Rules, per-category `monthly_budget` values, Goals, Recurring Items, and future Contribution Limits. Loans for the payoff planner and the paycheck plan are entered on their own pages.

## Tests

```bash
python manage.py test budget
```

92 tests cover the budget split math, dashboard totals and alerts, CSV import and duplicate detection, the paycheck plan, the loan payoff planner, transaction search and editing, income history, the Tools pages, export, and the Ollama integration (mocked, no live server needed).

## Deploy

See [DEPLOY.md](DEPLOY.md) for Fly.io. For local Docker, `docker compose up --build -d` runs the app with gunicorn and keeps the SQLite database in a named volume (copy `.env.example` to `.env` and set `DJANGO_SECRET_KEY` first).

With `DJANGO_DEBUG` off, the app refuses to start without `DJANGO_SECRET_KEY` and turns on secure cookies, HTTPS redirect, and HSTS. Put it behind a TLS-terminating proxy if it is reachable from outside your own machine.

## How the budget split works

`IncomeProfile.budget_split()` in `budget/models.py`:

1. Converts the paycheck to a monthly figure from the pay frequency.
2. Takes the tithe percent (default 10%) off the top as the Giving amount, based on gross or net pay (`tithe_basis`, default `gross`; switch it to `net` in the admin).
3. Splits what is left of net pay into needs, wants, and savings/debt by your percentages (default 50/30/20).

The profile used for a month is the most recent active one whose `effective_date` is on or before that month (`_income_profile_for()` in `budget/views.py`). When pay changes, add a new profile instead of editing the old one, so past months still use what was true then.

A category's `monthly_budget` is a separate dollar target for that one category, shown on the dashboard with its own 90% alert. Transactions marked `is_transfer` are left out of spending and income totals.

## How the loan payoff planner works

`plan_payoff` in `budget/loan_payoff.py` is the only payoff engine. It reads Loan records (name, balance, APR, minimum payment), not loan Accounts; those stay net-worth liabilities only. Each month it:

1. Adds interest at APR/12, rounded half-up to the cent.
2. Pays every minimum.
3. Sends the rest of the budget (minimums plus the extra payment, including the minimum of any loan already paid off) to the next loan: highest APR for avalanche, smallest balance for snowball.

If a month's payment does not cover that month's interest, it returns an error instead of looping. The page runs the plan three times: your strategy, minimum-only, and the other strategy, and shows months and interest saved. The old `/loans/payoff/` URL redirects to `/student-loans/`.

## Backups and export

```bash
python manage.py export_data                         # writes to ./backups
python manage.py export_data --out-dir /path/to/backups
```

Writes a timestamped JSON dump (for restore) and `transactions.csv`. The SQLite file is the only copy of your data, so schedule this if you self-host long term.

## Optional: local LLM assist (Ollama)

`budget/ai.py` can use a local [Ollama](https://ollama.com) model to categorize transactions the keyword rules miss and to write the monthly summary. It is off by default, nothing requires it, and no data goes to a cloud AI service.

```bash
ollama pull llama3.2   # or another model
ollama serve
export DJANGO_OLLAMA_ENABLED=True
```

## What's intentionally NOT here

- No bank credential syncing (Plaid, etc.). CSV import only, so financial data stays on your own machine or server.
- No investment account API syncing. Balances and contributions are entered by hand or CSV.
- No self-employment or irregular income handling. It assumes one steady paycheck.
- Single user by design, behind Django's normal login.
