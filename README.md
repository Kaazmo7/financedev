# Finance Dev — MVP

A self-hosted personal finance tracker: budget vs. actual, net worth, CSV import with
auto-categorization. Built for a single-income, post-college setup with a fixed 10% tithe
modeled as an automatic, off-the-top deduction before the rest of the budget split.

## Why gross, off the top, by default

The tithe is set to come off **gross pay** by default (`IncomeProfile.tithe_basis = "gross"`).
That's not the only position Christians hold — plenty tithe off net/take-home pay, reasoning
that taxes aren't really "yours" to give away first — but it's the more common default:
Malachi 3:10 ("bring the whole tithe") and the firstfruits language in Proverbs 3:9 and
Deuteronomy 14:22-23 both point toward giving off the full increase, before anything is
subtracted from it, rather than off what's left over. It's one field in the admin
(`tithe_basis`), so switch it to `net` any time — this is a setting, not a hard-coded belief.

## Quickstart

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py seed_categories     # default categories + starter auto-categorization rules
python manage.py createsuperuser     # this becomes your login for the app AND /admin/

python manage.py runserver
```

Then visit `http://127.0.0.1:8000/` and log in. Use `/admin/` to:
- Add your **Accounts** (checking, savings, 401k, Roth IRA, brokerage, loans — mark loans'
  balances as what you owe; they're automatically treated as liabilities)
- Add an **Income Profile** (your paycheck amount, frequency, tithe %/basis, and
  needs/wants/savings split — defaults to 10% gross giving, then 50/30/20 of what's left)
- Review/add **Category Rules** to improve CSV auto-categorization over time

Then use the app itself to:
- **Import CSV** — upload a bank/credit union export (`date`, `description`, `amount` columns;
  positive = money in, negative = money out) and it'll auto-categorize what it recognizes
- **Dashboard** — planned vs. actual per budget bucket for the month, plus net worth
- **Transactions** — full list for the month, filterable by URL (`?month=YYYY-MM`)
- **Loan Payoff** — compares avalanche (highest APR first) vs. snowball (smallest balance
  first) for your current loan accounts, given an extra monthly payment amount. Shows months
  to debt-free, total interest paid, and a payoff order/date per loan for each strategy.

## How the budget split works

`IncomeProfile.budget_split()` (see `budget/models.py`):

1. Normalizes your paycheck to a monthly figure based on pay frequency.
2. Takes the tithe % off the top of gross or net (your choice) — this is the fixed, automatic
   "Giving" amount.
3. Splits what's left of **net/take-home pay** into needs/wants/savings-debt by your
   percentages (defaults: 50/30/20).

Categories marked `is_fixed=True` (Giving, Housing, Retirement Investing, etc.) are meant to
represent the "happens automatically every paycheck" items — useful later if you want to build
out actual recurring-transfer tracking.

## How the loan payoff simulator works

`budget/loan_payoff.py` (`simulate_payoff`) runs a month-by-month simulation for each of your
loan accounts: accrue a month of interest, pay the minimum on every loan, then direct your
extra monthly payment (plus any minimums freed up from loans already paid off) at the
priority-ordered target — highest APR for avalanche, smallest balance for snowball — cascading
to the next loan once one clears. It's a pure function with no Django dependency, so it's
covered directly by unit tests independent of the view/template layer.

## Running the tests

```bash
python manage.py test budget -v 2
```

15 tests cover the budget-split math (including gross vs. net tithe basis), the dashboard's
net worth and actual-spend calculations, CSV import (including auto-categorization and
rejecting malformed files), and the loan payoff simulator (avalanche vs. snowball ordering,
the "avalanche never costs more interest than snowball" property, and edge cases like no
active loans or a payment too small to ever pay off the debt).

## What's intentionally NOT here (v1 scope)

- No bank credential syncing (Plaid, etc.) — CSV import only, on purpose. Your financial data
  never leaves your own machine/server. This is a deliberate security tradeoff, not a
  limitation to "fix" later unless you decide you want it.
- No emergency-fund goal tracking (target = N months of expenses) yet.
- No investment account API syncing — balances are manual entry.
- Single-user by design (no multi-tenant account model) — it's your own login, gated by
  Django's normal auth.

These are natural v2 additions once the MVP is actually being used day to day — see the
project's `brainstorm.md` doc for the fuller list.

## Deploying somewhere other than your own laptop

Set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, and `DJANGO_ALLOWED_HOSTS` as environment
variables, and put a real database (Postgres) behind it instead of SQLite if it'll see
concurrent access. SQLite is fine for single-user local/home-server use.
