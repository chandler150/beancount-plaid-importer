# Beancount Plaid Importer

Plain-text double-entry bookkeeping with [Beancount](https://beancount.github.io/), powered by [Plaid](https://plaid.com/) for automatic bank transaction imports and [beancount-import](https://github.com/jbms/beancount-import) for interactive reconciliation.

## Why Plaid?

Traditional beancount importers rely on CSV/OFX exports from your bank. Banks change their export formats constantly, breaking importers. Plaid provides a stable API that normalizes transaction data across institutions — no more format chasing.

## Features

- **Plaid integration** — connect any supported bank, pull transactions via API
- **beancount-import UI** — web-based reconciliation with smart matching and a classifier that learns your categorization patterns over time
- **Fava** — clean web interface for viewing your ledger
- **Secure token storage** — Plaid access tokens stored in OS keyring (GNOME Keyring / macOS Keychain), not plaintext
- **Rule-based categorization** — YAML config for mapping merchants to accounts, with Plaid categories as fallback
- **Document management** — attach receipts and statements to accounts via Fava

## Project Structure

```
.
├── ledger/                    # Beancount ledger files
│   ├── firstbean.beancount    # Entry point (includes all others)
│   ├── accounts.beancount     # Account definitions
│   ├── transactions.beancount # Imported transactions
│   ├── journal.beancount      # Manual entries
│   ├── prices.beancount       # Price directives
│   ├── retained.beancount     # Year-end equity
│   ├── ignored.beancount      # Excluded transactions
│   └── budget.beancount       # Budget directives
├── documents/                 # Receipts/statements by account
├── config/
│   ├── accounts.yaml          # Plaid account ID → beancount account mapping
│   └── categories.yaml        # Categorization rules
├── importer/                  # Python package (Plaid importer + CLI)
├── pyproject.toml
└── run.py                     # Standalone beancount-import launcher
```

## Setup

### Prerequisites

- Python 3.10+
- A [Plaid](https://dashboard.plaid.com/signup) account (free for Development tier, 100 linked items)

### Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

### Configure Plaid

```bash
cp .env.example .env
```

Edit `.env` with your Plaid credentials from https://dashboard.plaid.com/team/keys:

```
PLAID_CLIENT_ID=your_client_id
PLAID_SECRET=your_secret
PLAID_ENV=sandbox
```

Use `sandbox` for testing (credentials: `user_good` / `pass_good`), then switch to `development` for real banks.

### Connect a bank

```bash
bean-import link
```

Opens a browser at http://localhost:5123. Connect your bank through Plaid Link. Access tokens are stored in your OS keyring.

### Map accounts

After linking, edit `config/accounts.yaml` to map Plaid account IDs to beancount accounts:

```yaml
accounts:
  plaid_account_id_1: Assets:Bank:Checking
  plaid_account_id_2: Assets:Bank:Savings
  plaid_account_id_3: Liabilities:CreditCard
```

## Usage

```bash
# Pull new transactions from Plaid
bean-import sync

# Review and categorize in the web UI
bean-import reconcile

# Quick terminal-based categorization
bean-import categorize

# Validate the ledger
bean-import check

# View in Fava
fava ledger/firstbean.beancount

# Show linked accounts
bean-import accounts
```

## Categorization

Edit `config/categories.yaml` to add rules:

```yaml
rules:
  - payee: "(?i)whole foods|trader joe"
    account: "Expenses:Food:Groceries"
  - payee: "(?i)starbucks|dunkin"
    account: "Expenses:Food:Restaurants"
```

Rules are evaluated top-to-bottom (first match wins). Unmatched transactions fall back to Plaid's built-in categories, then to `Expenses:Uncategorized` with a `#needs-review` tag.

The beancount-import reconciliation UI also trains a classifier from your past categorization decisions, improving predictions over time.

## Documents

Store receipts and statements in `documents/`, organized by account:

```
documents/
  Expenses/Food/Restaurants/
    2026-03-12_McDonalds_Receipt.png
  Assets/Bank/Checking/
    2026-03-31_Bank_Statement.pdf
```

Files must be prefixed with a date (`YYYY-MM-DD`). They appear in Fava's Documents tab linked to the corresponding account.
