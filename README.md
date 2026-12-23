# SpendMax

A personal, local-first app for zero-based budgeting and credit-card reward
optimization, using your own bank data through [Plaid](https://plaid.com).
Single user, runs only on your machine: SQLite for storage, a small FastAPI
web UI on `127.0.0.1`.

## Features

- **Overview:** what's ready to assign, income and spending over six months,
  spending by category, and rewards. Light or dark follows your Mac.
- **Accounts:** link banks and cards with Plaid Link, sync transactions
  incrementally, reconnect when a bank asks you to log in again, unlink.
- **Budget:** zero-based. Income funds "Ready to assign", and you give every
  dollar a job by assigning it to categories. Surpluses and overspending roll
  forward month to month.
- **Categories:** your own categories, plus rules that map Plaid's
  categories to them. Pin any transaction by hand, and rules never override it.
  Archiving a category stops its rules: those transactions become
  uncategorized until you restore it or change the rule.
- **Merchant rules:** file transactions by merchant name, direction and
  account type. Add them by hand or import a CSV, preview the result, then
  apply. Anything unclear is left for you to review.
- **Card payments:** each card has a bucket of cash set aside to pay it.
  Purchases on the card fund it, payments draw it down, and "Ready to
  assign" stays cash only.
- **Cards and Rewards:** describe each card's earning rules (bonus
  categories, caps, rotating quarters, point value), ask which card is best
  for a purchase, and see each month what you earned vs. what you could have.
  Cards that are charging you interest are ranked last.

## Setup

Requires Python 3.12+.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
git config core.hooksPath .githooks   # block commits that contain secrets

# Settings and data live outside the project folder:
mkdir -p -m 700 ~/Library/Application\ Support/SpendMax
cp .env.example ~/Library/Application\ Support/SpendMax/.env
chmod 600 ~/Library/Application\ Support/SpendMax/.env
open -e ~/Library/Application\ Support/SpendMax/.env   # add your client_id and Sandbox secret
```

Keys come from the Plaid Dashboard (Developers → Keys). Start with
`PLAID_ENV=sandbox`.

## Run

```sh
python -m spendmax               # starts the app and opens http://127.0.0.1:8000
python -m spendmax --no-browser  # same, without opening a browser
```

In Sandbox, link a test bank with username `user_good`, password `pass_good`.

Command-line helpers:

```sh
python -m spendmax.sandbox_link  # link Plaid's test bank without a browser (sandbox only)
python -m spendmax.seed_cards F  # rehearse adding cards from a JSON file (--apply to do it)
python -m spendmax.sync          # pull new transactions for every linked bank
python -m spendmax.db            # create or upgrade the database, print its schema version
```

`SPENDMAX_DB=/path/to/file.db` picks a different database file.

## Going live (real accounts)

1. In the Plaid Dashboard, request **Production** access for your app and
   wait for approval.
2. Put the **Production** secret in `.env` and set `PLAID_ENV=production`.
   The client ID stays the same.
3. Run `python -m spendmax`. The nav shows a green **LIVE** badge, and data
   goes to `spendmax-live.db`. Sandbox data stays in `spendmax.db`. Each
   database is locked to its environment, so the two can never mix.
4. Link your real banks and cards on the Accounts page. SpendMax asks for two
   years of history (Plaid's maximum), so the first pull may take a while. If
   sync says `NOT_READY`, sync again later.
5. Back up regularly with `python -m spendmax.backup`. This writes
   owner-only snapshots to a `backups` folder beside the database and keeps the newest 10. Backups
   contain access tokens, so keep them out of shared or cloud-synced folders.

Notes:
- **Billing:** in Production, Plaid bills per linked bank (Item) for
  Transactions. **Unlink** on the Accounts page revokes the Item at Plaid,
  which ends its billing.
- **Reconnect:** if a bank shows "last sync failed: ITEM_LOGIN_REQUIRED",
  click Reconnect and log in again through Plaid.
- **OAuth banks:** some large banks use an OAuth login. SpendMax doesn't
  register an OAuth redirect URI. If such a bank fails to link, that's the
  missing piece.
- To go back to Sandbox, set `PLAID_ENV=sandbox` and the sandbox secret.
- **History:** the two-year request is fixed when a bank is linked. A bank
  linked by an older version of SpendMax keeps its 90 days. To get more,
  unlink it and link it again.

## Test

```sh
python -m unittest
```

The tests use in-memory or temporary databases and a fake Plaid client. They
never touch your real database or the network.

## Security

- `.env`, the databases and backups live in
  `~/Library/Application Support/SpendMax` (set `SPENDMAX_HOME` to change it).
  Never put them on the Desktop or in Documents: iCloud may upload them.
- Plaid keys live only in `.env`. Access tokens live only in the local SQLite
  database and its backups. Neither is ever logged or sent to the browser.
- A pre-commit check blocks secrets, databases and private files.
- **If secrets may have leaked:** close the app and create a new secret in the
  Plaid Dashboard. Put it in `.env`, check that a sync works, then delete the
  old secret. Next run `python -m spendmax.rotate_tokens --only N` for one bank
  and sync again. If that works, use `--only` for each remaining bank, or
  `--all`. Then make a new backup and delete older ones.
- Account numbers and masks are never stored.
- The web app listens on `127.0.0.1` only. It rejects other `Host` headers,
  and rejects any state-changing request from another website (`Origin`
  checks), so pages open in your browser can't drive it.
- Plaid errors are reduced to their code, type and request ID before they
  are logged.

## Layout

```
spendmax/
  config.py         .env / environment loading
  db.py             SQLite connection, migrations, settings
  money.py          exact decimal <-> integer cents
  plaid_gateway.py  the only module that talks to Plaid
  link.py           linking, reconnecting and removing Items
  backup.py         owner-only database snapshots
  rotate_tokens.py  replace access tokens after a possible leak
  sync.py           /transactions/sync into SQLite
  categories.py     categories, Plaid-category rules, categorization
  rules.py          merchant rules: decide, preview, apply
  budget.py         zero-based budget math, card payment buckets
  rewards.py        reward engine, best card, monthly report
  card_balances.py  card balances and which cards are charging interest
  seed_cards.py     add cards from a JSON file
  overview.py       the Overview page's monthly summary
  web.py            FastAPI app, security middleware, link routes
  routes_*.py       JSON API for budget and rewards
  static/           the pages (plain HTML + JS, no build step)
.githooks/          pre-commit hook
tools/              the secret check it runs
tests/
```
