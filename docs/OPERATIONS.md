# SpendMax

A personal, local-first app for tracking cash, bills and spending, and for
credit-card reward optimization, using your own bank data through [Plaid](https://plaid.com).
Single user, runs only on your machine: SQLite for storage, a small FastAPI
web UI on `127.0.0.1`.

## Features

- **Overview:** what's safe to spend (cash minus the bills you must pay in the
  next 14 days), cash on hand, your buffer and this week's delivery income
  against targets you can edit under Settings, bills and card minimums due in the next 14
  days, and spending by category. You choose which accounts and which income
  category count. Light or dark follows your Mac.
- **Accounts:** link banks and cards with Plaid Link, sync transactions
  incrementally, reconnect when a bank asks you to log in again, unlink.
- **Spending:** income and spending over six months, and each category this
  month compared with last.
- **Bills:** a list you keep by hand on the Overview. A bill for a linked card
  is marked paid when exactly one posted payment on that card, from 21 days
  before it's due to 7 days after, covers at least 90% of it. For a statement or
  adjusted balance, a payment of at least that card's listed minimum is marked
  "paid, confirm amount", and the rest still counts until you confirm. Anything unclear (two payments, a small one, a
  transfer, one that was returned) is only offered as a possible payment. Mark
  or unmark any bill by hand. Your answer always wins. Paid bills leave
  safe-to-spend. A past-due bill of any type stays listed, and is subtracted
  from safe-to-spend, until you mark it paid. Set
  autopay per bill on the Mac to see what pulls itself. Each bill is a minimum, a statement or adjusted
  balance, or fixed, so what you must pay is totaled apart from balances you
  pay to avoid interest. A statement balance on a linked card can use the
  card's current balance, updated by each sync. That includes purchases since
  the statement closed. If the balance is missing, over 7 days old or not above
  zero, the amount you typed is used and the bill says why.
- **Categories:** your own categories, plus rules that map Plaid's
  categories to them. Pin any transaction by hand, and rules never override it.
  Archiving a category stops its rules: those transactions become
  uncategorized until you restore it or change the rule.
- **Merchant rules:** file transactions by merchant name, direction and
  account type. Add them by hand or import a CSV, preview the result, then
  apply. Anything unclear is left for you to review. Transfers in (Venmo,
  Apple Cash, another bank) never count as income until you categorize them
  or add a rule for that name.
- **Merchant lookup:** type a store under "Which card should I use?" and
  SpendMax fills in the category it codes as, then ranks your cards. For a new
  store, pick the category and save it. Lookup-only rules never file
  transactions, and the monthly report still uses Plaid's own category.
- **Card payments:** payments to a card are filed under that card, so they
  never count as spending twice.
- **Cards and Rewards:** describe each card's earning rules (bonus
  categories, caps, rotating quarters, point value), ask which card is best
  for a purchase, and see each month what you earned vs. what you could have.
  Cards that are charging you interest, don't have enough credit left for the
  purchase, or have a 0% offer you flagged as maybe not covering purchases are
  ranked last and never called best. The monthly "best possible" leaves out
  cards charging interest or flagged, and shows the every-card figure beside it.
  Cards that are charging you interest are ranked last.
- **Tax set-aside:** 20% of delivery income, before gas, against the tax vault
  you pick under Settings, and how much to move. Each tax year is separate, and
  last year stays through April 15. The vault covers the older year first, so no
  dollar counts twice. Record tax you've paid (Mac only) and it comes off that
  year. The card says when the year is partial: when the first filed deposit
  is, where bank history starts late, and how many deposits have no category.
- **Forecast:** estimated cash for each of the next 45 days if every listed bill
  is paid on its due date, with the lowest day marked. It's not a promise:
  everyday spending isn't in it. Income is $0 unless you enter some on the page
  (Mac only). Each amount repeats monthly as it is today.
- **Debt:** total card and loan debt, card utilization, estimated interest a
  month (balance × APR ÷ 12), what gets each card under 89%, 50% and 30%, when
  0% offers end, and days until a refinance decision. The page only reads saved
  data. Anything missing a balance, limit or APR is named, never guessed. No
  bank reports a loan's APR here, so you type it. Unlinked cards are marked manual, and any balance
  over 14 days old is flagged. Loan APRs, the decision date and your payoff order are in
  Settings, on the Mac.
- **Settings:** targets, what counts as cash, loan APRs and the debt plan. Forms
  here and on the Cards page save only when you press the button, and say whether
  they have. The phone can change the targets.
- **Balance history:** each refresh saves one balance per account and card per
  day, and the Cards and Debt pages chart the last 90 days: cards, loans and the two
  together. History starts the day you upgrade to schema v11 (for a loan, the
  first sync after that). The total uses the last known balance on days a bank
  didn't answer, and names any card with no balance at all. Deleting a card
  deletes its history. Unlinking a bank deletes its cash and loan history, and
  keeps its cards'.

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
python -m spendmax.seed_merchants  # preview common stores for the card lookup (--apply to add)
python -m spendmax.sync          # pull new transactions and balances for every linked bank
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
   hold your transactions, so keep them out of shared or cloud-synced folders.
   Bank tokens aren't in them: if you lose the tokens file, link your banks again.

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

## On your iPhone

SpendMax stays on the Mac. Your phone reaches it through
[Tailscale](https://tailscale.com), a private network between your own devices.

1. Install Tailscale on the Mac and the iPhone, and sign in to the same
   account on both. Give the Mac a neutral name: it ends up in a public
   certificate log.
2. At <https://login.tailscale.com/admin/dns>, turn on MagicDNS and HTTPS
   Certificates.
3. Run `python -m spendmax.phone`. It starts SpendMax in the background, and at
   every login, and prints your private address.
4. Open that address in Safari on the phone, then Share, Add to Home Screen.

The phone can see everything, and can change categories, bills and targets and
sync. Everything else, including linking and unlinking banks, only works on the
Mac. The Mac has to be awake, online and logged in.

```sh
python -m spendmax.service restart   # after updating the code
python -m spendmax.phone --off       # stop sharing with the phone
```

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
- Plaid keys live only in `.env`. Access tokens live only in an owner-only
  file beside the database (`spendmax-live-tokens.json`), not in the database
  or in backups made since schema v8. Neither is ever logged or sent to the browser.
- A pre-commit check blocks secrets, databases and private files.
- **If secrets may have leaked:** close the app and create a new secret in the
  Plaid Dashboard. Put it in `.env`, check that a sync works, then delete the
  old secret. Next run `python -m spendmax.rotate_tokens --only N` for one bank
  and sync again. If that works, use `--only` for each remaining bank, or
  `--all`. Then make a new backup and delete older ones.
- Account numbers and masks are never stored.
- The web app listens on `127.0.0.1` only. Requests passed on by Tailscale must
  carry your private address and your Tailscale login, and can change only a
  short list of things (`access.py`). Never turn on Tailscale Funnel for it.
- It rejects any other `Host` header, and rejects any state-changing request from another website (`Origin`
  checks), so pages open in your browser can't drive it.
- Pages may only run SpendMax's own scripts (plus Plaid Link on the Accounts
  page), and no other site can embed them.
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
  tokens.py         access tokens, in a file beside the database
  rotate_tokens.py  replace access tokens after a possible leak
  sync.py           /transactions/sync into SQLite
  categories.py     categories, Plaid-category rules, categorization
  rules.py          merchant rules: decide, preview, apply
  merchants.py      what a store codes as, for the card lookup
  seed_merchants.py add common stores to it
  spending.py       monthly income and spending
  cash.py           cash, buffer and delivery income, with their targets
  bills.py          monthly bills and what's due soon
  bill_payments.py  which bills are paid, matched or marked by hand
  rewards.py        reward engine, best card, monthly report
  card_balances.py  card balances and which cards are charging interest
  debt.py           what the Debt page shows, and its payoff order
  history.py        daily balance snapshots, and debt over time
  seed_cards.py     add cards from a JSON file
  taxes.py          tax set-aside from delivery income
  forecast.py       cash over the next 45 days, from bills and expected income
  overview.py       everything the Overview page shows
  web.py            FastAPI app, security middleware, link routes
  access.py         what this Mac and your phone may do
  service.py        keep SpendMax running in the background
  phone.py          connect your phone through Tailscale
  routes_*.py       JSON API for the pages
  static/           the pages (plain HTML + JS, no build step)
.githooks/          pre-commit hook
tools/              the secret check it runs
tests/
```
