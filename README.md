# SpendMax

A local-first personal finance app. It pulls my bank and card transactions
through [Plaid](https://plaid.com), stores them in SQLite on my Mac, and answers
one question quickly: *am I okay for the next two weeks?*

I built it for one user, me, against real bank accounts. That made the security
decisions matter as much as the features.

**Stack:** Python, FastAPI, SQLite, plain HTML/CSS/JavaScript, Plaid, Tailscale

> This repository contains no real financial data. Screenshots show the
> app in Sandbox mode, with made-up balances, deposits, bills and cards.

![Overview page on a Mac, Sandbox data](docs/screenshots/overview-desktop.png)

## What it does

The Overview page shows:

- **Safe to spend:** cash minus the bills I must pay in the next 14 days. This
  is the answer to the question above, so it comes first.
- **Cash:** the combined balance of the accounts I choose to count. For me,
  that's SoFi checking and savings.
- **Buffer:** my savings balance against a $500 target.
- **Delivery income:** this week's delivery deposits, Monday to Sunday, against
  a $1,000 target.
- **Bills:** what's due in the next 14 days, with what I must pay totaled apart
  from card balances I pay to avoid interest.
- **Spending:** this month's total for each category, with last month marked.
- **Cash ahead:** the next 45 days as a line, with the lowest day marked.
- **Total debt:** where it stands, and how it moved over 90 days.

It also shows how long ago the banks last synced, and warns when that is over a
day or a sync failed. Targets are on the Settings page, and nothing
there saves until you press Save. Other pages handle transactions, categories,
merchant rules, which credit card earns the most on a purchase, and total debt
with utilization, interest and 0% offer deadlines.

**Spending** compares categories with last month:

![Spending page on a Mac, Sandbox data](docs/screenshots/spending-desktop.png)

**Rewards** ranks my cards for a purchase, by merchant or category:

![Rewards page on a Mac, Sandbox data](docs/screenshots/rewards-desktop.png)

### Why I built it, and why I changed it

SpendMax started as a zero-based budgeting app, where every dollar gets assigned
to a category. That version worked, but on December 23, 2026 I removed it. The
method only helps if you keep assigning money, and I knew I wouldn't keep up
with it.

I replaced it with numbers that need little upkeep. Balances and deposits come
from a sync. Bills are a short list I maintain by hand. The change included a
database migration that dropped the old budgeting table and kept the
transactions, categories and rules.

## Architecture

```mermaid
flowchart LR
    Phone["iPhone<br/>Home Screen web app"] -->|HTTPS over private network| TS["Tailscale Serve"]
    subgraph Mac
        Browser["Mac browser"] --> App["FastAPI app<br/>127.0.0.1 only"]
        TS --> App
        App --> DB[("SQLite<br/>transactions, bills, rules")]
        App --> Files["Owner-only files<br/>.env and bank tokens"]
    end
    App -->|HTTPS| Plaid["Plaid API"]
    Plaid --- Banks["Banks and cards"]
```

- **Local-first:** the app and its data live on my Mac. There is no hosted
  server or cloud database. Plaid is the connection to the banks.
- **One gateway to Plaid:** only `plaid_gateway.py` imports the Plaid SDK, so
  tests can swap in a fake client and never touch the network.
- **Safe syncing:** each bank's new transactions and its sync position are saved
  in one database transaction. A crash partway through means the next sync
  repeats the work instead of losing or duplicating it.
- **Exact money:** amounts are stored as whole cents, never floating point.
- **Phone access:** the phone opens the same web app through Tailscale, a
  private network between my own devices. The phone keeps no financial data for
  offline use. If the Mac is unreachable, it shows an offline page.
- **Bank linking is Mac-only:** the phone can view everything, but can only
  change categories, bills and targets, or start a sync.

<p>
  <img src="docs/screenshots/overview-phone.png" width="250" alt="Overview on a phone, Sandbox data">
  <img src="docs/screenshots/spending-phone.png" width="250" alt="Spending on a phone, Sandbox data">
  <img src="docs/screenshots/rewards-phone.png" width="250" alt="Rewards on a phone, Sandbox data">
</p>

## Security decisions

| Risk | Decision |
| --- | --- |
| Secrets uploaded by cloud sync | The Plaid secret, bank tokens, databases and backups live in `~/Library/Application Support/SpendMax`, not in the project folder, which iCloud may sync. |
| A copied database exposing bank access | Bank tokens are in a separate owner-only file, so the database and its backups don't contain them. The migration also rewrote the database file to clear leftover traces. |
| Secrets committed to Git | A pre-commit check blocks private files, anything shaped like a Plaid token or key, and the exact secrets in use on this machine. If the check can't run, the commit is blocked. |
| Another website driving the app | The app listens only on `127.0.0.1`, rejects unknown `Host` headers and cross-site changes, and uses a Content Security Policy that blocks inline scripts. |
| A lost or misused phone | Requests through Tailscale must match my private address and my login. Changes are refused unless they're on a short allowlist. |
| Secrets leaking through logs | Plaid errors are reduced to a code, type and request ID before they're logged. Tokens are never sent to the browser. |
| Mixing test and real data | Sandbox and production use separate databases, and each one refuses to open in the other environment. |

### Cleaning up my own mistake

Early versions kept `.env` and the database inside the project folder. The
folder was on my Desktop, which iCloud can sync, and the database held the bank
tokens. Because copies may have been uploaded, I treated the secrets as exposed:

1. Moved the secrets and data out of the project folder, and added the
   pre-commit check.
2. Created a new Plaid secret and deleted the old one.
3. Replaced every bank token, using a command I added for it
   (`rotate_tokens.py`), and confirmed that syncing still worked.
4. Moved the tokens out of the database.
5. Deleted the old backups that still contained tokens.

### Known limits

- The database and token file are protected by file permissions. SpendMax
  doesn't encrypt them, so they aren't safe from malware running as my user.
- The phone has no separate SpendMax passcode. It relies on the phone's own lock
  and on Tailscale.

## Run it with test data

You need Python 3 (tested on 3.15) and a free Plaid account for Sandbox keys.
Use Sandbox only. No real bank login is needed.

```sh
git clone https://github.com/kochchris/SpendMax.git
cd SpendMax
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
git config core.hooksPath .githooks    # turn on the pre-commit check
```

Create a separate folder for the test settings and data:

```sh
export SPENDMAX_HOME="$HOME/spendmax-sandbox"
mkdir -p -m 700 "$SPENDMAX_HOME"
cp .env.example "$SPENDMAX_HOME/.env"
chmod 600 "$SPENDMAX_HOME/.env"
```

Open that `.env` in an editor, add your Plaid client ID and **Sandbox** secret,
and leave `PLAID_ENV=sandbox`. Then, in the same terminal:

```sh
python -m spendmax.sandbox_link    # link Plaid's test bank
python -m spendmax.sync            # pull its test transactions
python -m spendmax                 # open http://127.0.0.1:8000
```

If sync reports `NOT_READY`, wait a minute and run it again. On the Overview,
click **Create default categories**, then open **Settings** to choose which
accounts count as cash and which is the buffer. The page shows a **SANDBOX**
badge.

To run the tests, which need no Plaid keys and use a fake Plaid client:

```sh
python -m unittest
```

## What I learned

- **Where a secret is stored matters as much as whether it's in Git.** My
  `.env` was ignored by Git from the start, but it was still in a folder that
  could sync to the cloud.
- **Moving a secret isn't enough.** Old copies and backups still work until the
  secret is replaced, so rotation and cleanup belong together.
- **Order matters when rotating.** Plaid disables the old token as soon as it
  issues a new one, so the command checks that it can save before it asks.
- **Allowlists fail safely.** New features stay blocked on the phone until I
  permit them, and a test checks every route that changes data.
- **A working feature can still be the wrong one.** Budgeting did what I
  designed it to do. It didn't fit how I'd really use it, so I removed it.

## Project layout

```
spendmax/      the app: Plaid gateway, sync, storage, rules, rewards, web routes
  static/      the pages (no build step)
tests/         unittest suite with a fake Plaid client
tools/         the secret check
.githooks/     the pre-commit hook that runs it
docs/          operating notes
```

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for backups, token rotation, phone
setup and the full module list.

