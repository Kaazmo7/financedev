# Finance Dev

A self-hosted personal finance tracker: budget vs. actual, net worth trend, loan payoff
planning, goals, recurring bills, retirement contribution room, a giving report, and CSV
import with auto-categorization. Built for a single-income, post-college setup with a fixed
10% tithe modeled as an automatic, off-the-top deduction before the rest of the budget split.

## Why gross, off the top, by default

The tithe is set to come off **gross pay** by default (`IncomeProfile.tithe_basis = "gross"`).
That's not the only position Christians hold — plenty tithe off net/take-home pay, reasoning
that taxes aren't really "yours" to give away first — but it's the more common default:
Malachi 3:10 ("bring the whole tithe") and the firstfruits language in Proverbs 3:9 and
Deuteronomy 14:22-23 both point toward giving off the full increase, before anything is
subtracted from it, rather than off what's left over. It's one field in the admin
(`tithe_basis`), so switch it to `net` any time — this is a setting, not a hard-coded belief.

## Quickstart (local, no Docker)

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py seed_categories             # default categories + starter auto-categorization rules
python manage.py seed_contribution_limits    # verified 2026 IRS 401(k)/Roth IRA limits
python manage.py createsuperuser             # this becomes your login for the app AND /admin/

python manage.py runserver
```

Then visit `http://127.0.0.1:8000/` and log in. Use `/admin/` to:
- Add your **Accounts** (checking, savings, 401k, Roth IRA, brokerage, loans — mark loans'
  balances as what you owe; they're automatically treated as liabilities)
- Add an **Income Profile** (your paycheck amount, frequency, effective date, tithe %/basis,
  and needs/wants/savings split — defaults to 10% gross giving, then 50/30/20 of what's left).
  When pay changes (a raise, a new job), add a **new** profile with a later effective date
  instead of editing the old one — see Income History below.
- Review/add **Category Rules** to improve CSV auto-categorization over time
- Optionally set a **monthly_budget** on any Category (e.g. Groceries: $400/mo) for a
  finer-grained budget than the four-group split gives you
- Add **Goals** (emergency fund / savings), **Recurring Items** (expected bills), and
  **Contribution Limits** (for future years, once the IRS announces them)

Then use the app itself (Dashboard, Transactions, Import CSV, and the **Tools** menu):
- **Dashboard** — planned vs. actual per budget bucket for the month, per-category budgets
  (for any category with one set), net worth, and a banner when a group or category crosses
  90% of its planned spend
- **Transactions** — a month view with **search** (switches to searching across all time,
  since the point of search is usually "find that one purchase from months back") and a
  **category filter**; each row has an **Edit** link to recategorize, flag as a transfer, and
  optionally save the correction as a permanent auto-categorization rule
- **Import CSV** — upload a bank/credit union export. Defaults to `date`/`description`/`amount`
  columns, but you can map different header names, split debit/credit columns, pick a date
  format, or flip the sign convention if your bank's export doesn't match. Nothing is saved
  on upload — you get a **preview** first (per row: parsed date/description/amount, detected
  category, new vs. likely-duplicate) and only Confirm Import actually creates transactions.
  Likely duplicates (same account/date/description/amount as one already in the app, or
  repeated within the same file) are flagged and excluded by default — useful since bank
  exports often overlap date ranges — with a checkbox to import them anyway if a row is
  flagged that genuinely isn't a duplicate (e.g. two identical $5 coffees on the same day).
- **Loan Payoff** (Tools) — avalanche or snowball plan for loans you enter on the page, compared with minimum-only payments. `/loans/payoff/` redirects there.
- **Net Worth Trend** (Tools) — a snapshot is recorded automatically each time you view the
  current month's dashboard, charted over time
- **Spending Trends** (Tools) — a 6-month multi-line chart of Giving/Needs/Wants/Savings-Debt
  spend, plus a full category-by-month table underneath (the group chart can't show which
  specific category moved, so the table fills that in)
- **Goals** (Tools) — emergency fund and named savings goals, with a suggested emergency-fund
  target based on your trailing 3-month spending
- **Income History** (Tools) — every Income Profile you've added, most recent first, so a
  raise or job change is a new row rather than overwriting the record of what used to be true
- **Recurring Bills** (Tools) — expected fixed items, flagged posted / not yet posted / overdue
- **Contribution Room** (Tools) — YTD 401(k)/Roth IRA contributions vs. the IRS annual limit
- **Giving Report** (Tools) — year-end giving total by month, for your own tax records
- **Monthly Summary** (Tools) — a plain-language recap of the month; upgrades to an
  AI-generated version if you enable the optional local Ollama integration (see below)

## How the budget split works

`IncomeProfile.budget_split()` (see `budget/models.py`):

1. Normalizes your paycheck to a monthly figure based on pay frequency.
2. Takes the tithe % off the top of gross or net (your choice) — this is the fixed, automatic
   "Giving" amount.
3. Splits what's left of **net/take-home pay** into needs/wants/savings-debt by your
   percentages (defaults: 50/30/20).

Categories marked `is_fixed=True` (Giving, Housing, Retirement Investing, etc.) represent the
"happens automatically every paycheck" items.

Which Income Profile applies to a given month isn't just "whichever is active" — it's the
most recent active profile whose `effective_date` is on or before that month
(`_income_profile_for()` in `budget/views.py`). Add a new profile with a later effective date
when pay changes rather than editing the old one; past months keep computing their planned
budget from whatever was actually true back then, and the current dashboard automatically
picks up the newest one once its effective date arrives. See Income History (Tools) to review
the full record.

A category's optional `monthly_budget` works independently of the group-level split above —
it's a specific dollar target for one category (e.g. Groceries: $400/mo), shown as its own
card on the dashboard when at least one category has one set, with its own 90%-threshold alert.

Transactions can be flagged `is_transfer=True` (via the transaction Edit page) to exclude
money moved between your own accounts from budget/income totals, so an internal transfer
doesn't look like real spending or income.

## How the loan payoff planner works

`budget/loan_payoff.py` (`plan_payoff`) is the only payoff engine. A loan's payoff balance lives
on the Loan record (name, balance, APR, minimum payment, optional servicer and notes), not on
an Account. An Account of type loan is still a net-worth liability; the planner does not read
it, so the plan has one balance. Each month accrues interest at APR/12, rounded half-up to the
cent, pays every minimum, and sends the rest — including a paid-off loan's minimum — to the
next loan: highest APR for avalanche, smallest balance for snowball. If that payment does not
cover the interest, the function returns an error instead of looping. The page at
`/student-loans/` (Tools → Loan Payoff; `/loans/payoff/` redirects there) also compares the
plan with minimum-only payments and with the other strategy.

## Optional: local-LLM assist (Ollama)

`budget/ai.py` can use a locally-running [Ollama](https://ollama.com) model to (a) categorize
transactions the keyword rules miss, and (b) write the Monthly Summary in natural language.
Off by default, and everything degrades gracefully without it — no feature requires it, and
your financial data never leaves your machine either way (no cloud AI calls). To enable:

```bash
ollama pull llama3.2   # or another model
ollama serve
export DJANGO_OLLAMA_ENABLED=True
```

## Backups / exporting your data

```bash
python manage.py export_data          # writes to ./backups by default
python manage.py export_data --out-dir /path/to/backups
```

Writes a full-fidelity JSON dump (for backup/restore) and a `transactions.csv` (for
spreadsheets or other tools), both timestamped. Run this on a cron/scheduled task if you're
self-hosting somewhere long-term — the SQLite file is your only copy of your data otherwise.

## Running the tests

```bash
python manage.py test budget -v 2
```

77 tests cover: the budget-split math (gross vs. net tithe basis), dashboard net worth and
actual-spend calculations (including transfer exclusion and budget alerts), CSV import
(default columns, custom column mapping, debit/credit split columns, sign-flipping, rejecting
malformed files, the preview/confirm split not creating transactions early, and duplicate
detection — both against existing transactions and repeats within the same file), the loan
payoff planner (a known amortization, avalanche vs. snowball ordering and interest, minimum
rollover, the never-pays-off guard, and the old payoff URL redirect), per-category budgets
and their alerts, transaction
search/filter (including switching to all-time search mode), income history (which profile
applies to which month across a raise, inactive profiles being excluded), spending trends,
transaction editing and rule-learning, net worth
snapshot recording, goals progress math, recurring item status, contribution room math, the
giving report, the monthly summary, and the optional
Ollama integration (mocked — no live server needed to test it).

## Deploying with Docker

```bash
cp .env.example .env   # fill in a real DJANGO_SECRET_KEY at minimum
docker compose up --build -d
docker compose exec web python manage.py createsuperuser
```

The compose file persists the SQLite database in a named volume (`financedev-data`, mounted
at `/app/data`, controlled by `DJANGO_DB_PATH`) so it survives image rebuilds, and mounts
`./backups` so `export_data` output lands on the host. Set `DJANGO_SUPERUSER_USERNAME` /
`_EMAIL` / `_PASSWORD` in `.env` to have a superuser created automatically on first boot
instead of running `createsuperuser` by hand.

This still isn't hardened for the open internet — see below before exposing it beyond your
own network.

For Fly.io, see [DEPLOY.md](DEPLOY.md).

## Deploying somewhere other than your own laptop (without Docker)

Set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, and `DJANGO_ALLOWED_HOSTS` as environment
variables, and put a real database (Postgres) behind it instead of SQLite if it'll see
concurrent access. SQLite is fine for single-user local/home-server use. Either way, put it
behind a reverse proxy (nginx, Caddy) for real HTTPS if it's reachable off your own machine —
this app holds real financial data and ships no TLS termination of its own. When
`DJANGO_DEBUG` is not `True`, the process refuses to start without `DJANGO_SECRET_KEY`, and
secure cookies, `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS` (3600), and
`SECURE_PROXY_SSL_HEADER` (`HTTP_X_FORWARDED_PROTO,https`) turn on so a TLS-terminating
proxy is recognized. Override any of them with the matching `DJANGO_` env var; set
`DJANGO_SECURE_SSL_REDIRECT=False` to reach the process over plain HTTP.
Session cookies are already scoped to a 14-day rolling expiry that clears on browser close
(`SESSION_COOKIE_AGE` / `SESSION_EXPIRE_AT_BROWSER_CLOSE` in `settings.py`).

## What's intentionally NOT here

- No bank credential syncing (Plaid, etc.) — CSV import only, on purpose. Your financial data
  never leaves your own machine/server. This is a deliberate security tradeoff, not a
  limitation to "fix" later unless you decide you want it.
- No investment account API syncing — balances/contributions are manual/CSV entry.
- No self-employment/irregular-income handling — this build assumes one steady paycheck.
- Single-user by design (no multi-tenant account model) — it's your own login, gated by
  Django's normal auth.

See the project's `brainstorm.md` doc (in the Claude project this was built from) for the
running list of ideas and what's already built vs. still open.
