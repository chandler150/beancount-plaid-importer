# Beancount Plaid Importer

Plain-text double-entry bookkeeping with [Beancount](https://beancount.github.io/), powered by [Plaid](https://plaid.com/) for automatic bank transaction imports and [beancount-import](https://github.com/jbms/beancount-import) for interactive reconciliation. Ships with a unified dashboard that wraps Plaid Link, sync, reconcile, and Fava in a single browser tab.

## Why Plaid?

Traditional beancount importers rely on CSV/OFX exports from your bank. Banks change their export formats constantly, breaking importers. Plaid provides a stable API that normalizes transaction data across institutions — no more format chasing.

## Features

- **Unified dashboard** — one command, one URL, tabs for Link / Sync / Reconcile / Fava
- **Plaid integration** — depository, credit, and investment accounts (stocks, ETFs, options) via a single API
- **Investment support** — per-ticker subaccounts with cost basis, option contract multiplier handling, auto-routed dividend/cap-gains/interest, OPTIONEXPIRATION close-outs
- **fava-investor** — asset allocation, tax-loss harvesting, cash drag, gains minimizer
- **Holdings reconciliation** — balance assertions auto-generated from Plaid holdings; ledger mismatches surface as actionable diffs
- **Auto price + commodity directives** — pulled from Plaid securities + Yahoo metadata
- **Transfer-pair merging** — internal account transfers auto-combined into single 2-leg transactions in reconcile
- **Counterparty-cleaned payees** — PayPal/Venmo/ACH cruft replaced with the actual entity name
- **Secure token storage** — Plaid access tokens stored in OS keyring (macOS Keychain / GNOME Keyring), never plaintext
- **Document management** — attach receipts and statements to accounts via Fava

## Project Structure

```
.
├── ledger/                       # Beancount ledger (gitignored — yours stays local)
│   ├── firstbean.beancount       # Entry point: includes all others
│   ├── accounts.beancount        # Account definitions
│   ├── commodities.beancount     # Tickers + asset_allocation_* metadata
│   ├── transactions.beancount    # Confirmed transactions (written by reconcile)
│   ├── prices.beancount          # Price directives (auto-updated from Plaid)
│   ├── balances.beancount        # Balance assertions (auto-updated from Plaid)
│   ├── historical.beancount      # Pre-Plaid historical data (optional)
│   ├── historical_accounts.beancount  # Opens/closes for legacy accounts
│   ├── journal.beancount         # Manual entries + Fava extension config
│   ├── retained.beancount        # Year-end opening balances
│   ├── ignored.beancount         # Excluded transactions
│   └── budget.beancount          # Budget directives
├── config/
│   ├── accounts.example.yaml     # template; copy to accounts.yaml (gitignored)
│   └── categories.yaml           # Regex categorization rules
├── importer/                     # Python package
│   ├── cli.py                    # `bean-import` entry point
│   ├── link.py                   # Plaid Link flow + dashboard server
│   ├── fetcher.py                # transactions/sync + investments/transactions
│   ├── plaid_source.py           # beancount-import Source plugin
│   ├── holdings.py               # prices/balances/holdings reconciliation
│   ├── formatter.py              # Legacy formatter (rarely used)
│   └── categorizer.py            # Regex rule engine
├── imports/raw/                  # Saved Plaid JSON responses (gitignored)
├── importer_state/               # Sync cursors + dedup state (gitignored)
├── documents/                    # Receipts/statements (gitignored)
└── pyproject.toml
```

## Setup

### Prerequisites

- Python 3.10+
- A [Plaid](https://dashboard.plaid.com/signup) account (development tier is free for up to 100 linked items)

### Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
pip install fava-investor   # optional, enables Investor tab in Fava
```

### Configure Plaid

```bash
cp .env.example .env
```

Edit `.env` with your Plaid credentials from https://dashboard.plaid.com/team/keys:

```
PLAID_CLIENT_ID=your_client_id
PLAID_SECRET=your_secret
PLAID_ENV=sandbox        # or 'development' / 'production'
```

## The Dashboard (recommended workflow)

```bash
bean-import dashboard
```

Opens http://localhost:5123 with four tabs:

| Tab | What it does |
|---|---|
| **Link** | Connect bank or credit card / 401k / brokerage via Plaid Link |
| **Sync** | "Sync Transactions" pulls new activity from all linked institutions; "Refresh Prices & Holdings" updates `prices.beancount`, `balances.beancount`, and `commodities.beancount`, then reports any position discrepancies + bean-check errors |
| **Reconcile** | beancount-import UI — confirm/edit pending transactions; classifier learns from your choices |
| **Fava** | Full ledger view — balance sheet, income statement, investor reports |

Press `Ctrl+C` in the terminal to shut all three services down cleanly.

### Day-to-day flow

1. **Link** a bank (first time only) — pick "Connect Bank / Credit Card" for most institutions, "Connect 401k / Brokerage" for retirement-only providers (Voya, Fidelity NetBenefits, etc.).
2. After linking, copy `config/accounts.example.yaml` to `config/accounts.yaml` and edit it to map each Plaid account ID to a beancount account. Run `bean-import accounts` to list the IDs with their bank name and last-4 digits.
3. Click **Sync Transactions** to pull new activity.
4. Click **Refresh Prices & Holdings** to update prices, balance assertions, and auto-add commodity directives for any new tickers.
5. Open **Reconcile** to confirm pending transactions. Transfer pairs auto-merge. Investment buys/sells handle cost basis automatically. Dividends auto-route to your capital-gains account after a few examples (use **Retrain** in the UI if the classifier feels stale).
6. Open **Fava** to view the ledger, check asset allocation under the Investor tab, etc.

## Account mapping

`config/accounts.yaml` maps each Plaid account ID to a beancount account:

```yaml
accounts:
  <plaid-account-id>:  Assets:Bank:Savings          # savings account
  <plaid-account-id>:  Assets:Bank:Checking         # checking account
  <plaid-account-id>:  Liabilities:Bank:Visa        # credit card
  <plaid-account-id>:  Assets:Broker:Brokerage      # brokerage account
```

For investment accounts, the mapping points to the **base** account; per-ticker subaccounts (`Assets:Schwab:Brokerage:VTI`, `:Cash`, etc.) are auto-opened by the importer when needed.

## Categorization

`config/categories.yaml` holds regex rules:

```yaml
rules:
  - payee: "(?i)whole foods|trader joe|costco"
    account: "Expenses:Food:Grocery"
  - payee: "(?i)dividend deposit|qualified div"
    account: "Income:Dividend:Schwab"
```

Rules are evaluated top-to-bottom, first match wins. Unmatched transactions fall back to `Expenses:FIXME` in the reconcile UI where you pick the right account. The classifier picks up patterns from your confirmations and auto-suggests on future similar transactions.

## CLI reference

Most things are reachable through the dashboard, but the underlying commands are:

```bash
bean-import dashboard          # Launches Link/Sync/Reconcile/Fava in one tab (recommended)
bean-import link               # Standalone Plaid Link server
bean-import sync               # Pull new transactions from Plaid → imports/raw/
bean-import holdings           # Refresh prices, balances, commodities; report diffs
bean-import reconcile          # Standalone beancount-import web UI
bean-import accounts           # List linked accounts with names + mappings
bean-import check              # Run bean-check on the ledger
bean-import rebuild            # Rebuild transactions.beancount from raw JSON (rarely needed)
```

## Investment-specific notes

- **Options** use total-cost lot syntax (`{{ total USD, date }}`) to capture the 100-share contract multiplier. Sells use `{}` lot matching + total-price `@@`, with realized P&L routed to `Income:Capital-Gains:Schwab:Options`.
- **OPTIONEXPIRATION** events (Plaid sends them as `transfer/transfer` with amount=0) auto-close the position with the cost basis becoming a realized loss.
- **Schwab Futures** — Plaid only sees the cash sweeps in/out of brokerage, not the trades. Sweeps auto-route to `Assets:Schwab:Futures`. Periodically book a manual P&L journal entry against your Schwab Futures statement to zero out that account.
- **Cost basis gap** — if you have positions Plaid reports that aren't in the ledger (e.g., bought before sync coverage), use beancount `pad` directives in `journal.beancount` to bootstrap.

## Documents

Store receipts and statements in `documents/`, organized by account, with a date prefix:

```
documents/
  Expenses/Food/Restaurants/
    2026-03-12_McDonalds_Receipt.png
  Assets/Schwab/Brokerage/
    2026-03-31_Schwab_Statement.pdf
```

They appear in Fava's Documents tab linked to the corresponding account.

## Privacy

Your personal data is kept out of git:

- `ledger/*.beancount`, `config/accounts.yaml`, `documents/`, `imports/raw/`, `importer_state/`, `*.csv`, and `.env` are all gitignored.
- The tracked `ledger/*.beancount` files are templates. They don't contain real transactions. `config/accounts.yaml` isn't tracked; start from `config/accounts.example.yaml`.
- If you fork this repo and want to keep your ledger private while still pulling upstream changes, run `git update-index --skip-worktree ledger/*.beancount` so git ignores your local edits.

### PII checks

`scripts/check_pii.py` blocks personal financial data from reaching git. It flags:

- changes to personal-data paths, even when force-added;
- Plaid tokens and IDs, card numbers, masked account numbers ("ending in NNNN");
- SSNs, phone numbers and email addresses;
- dollar amounts in Markdown files and commit messages.

Turn on the local hooks once per clone:

```bash
git config core.hooksPath .githooks
```

This runs the check before every commit (`pre-commit`) and on every commit message (`commit-msg`). A GitHub Action runs the same check on every pull request and push to `main`, and masks what it finds so the logs stay clean.

For terms only you know (your name, address, account last-4s), add one case-insensitive regex per line to `.pii-denylist` at the repo root. That file is gitignored, the checker refuses to commit it, and CI doesn't see it.

If a flagged line isn't personal data, add `pii-allow` to it. `git commit --no-verify` skips the local hooks, but CI still checks the PR. To audit everything already committed, run `python3 scripts/check_pii.py --all`.
