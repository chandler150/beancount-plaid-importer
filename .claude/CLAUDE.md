# Beancount Project

## Overview

This is a [Beancount](https://beancount.github.io/) plain-text accounting project using double-entry bookkeeping, with a Plaid-based transaction importer and beancount-import for reconciliation.

## File Structure

```
.
├── ledger/                    # All beancount ledger files
│   ├── firstbean.beancount    # Entry point — includes all other files
│   ├── accounts.beancount     # Account definitions
│   ├── transactions.beancount # Imported transactions (managed by importer)
│   ├── journal.beancount      # Manual journal entries
│   ├── prices.beancount       # Price directives
│   ├── retained.beancount     # Retained earnings / year-end equity
│   ├── ignored.beancount      # Excluded transactions
│   └── budget.beancount       # Budget directives
├── documents/                 # Receipts/statements organized by account
├── config/                    # YAML configuration
│   ├── accounts.yaml          # Plaid account ID -> beancount account mapping
│   └── categories.yaml        # Categorization rules
├── importer/                  # Python package — Plaid importer + CLI
├── imports/raw/               # Raw Plaid JSON (gitignored)
├── importer_state/            # Sync cursors and dedup state (gitignored)
├── pyproject.toml
└── run.py                     # Standalone beancount-import launcher
```

## Conventions

- Transactions are organized chronologically
- Account names follow Beancount's 5-root hierarchy: `Assets`, `Liabilities`, `Income`, `Expenses`, `Equity`
- Currency is primarily expressed in USD
- Plaid access tokens are stored in the OS keyring (not plaintext)

## Common Commands

```bash
# Validate the ledger
bean-check ledger/firstbean.beancount

# Start Fava web interface
fava ledger/firstbean.beancount

# CLI commands
bean-import link          # Connect a bank via Plaid
bean-import sync          # Pull transactions from Plaid
bean-import reconcile     # Launch beancount-import reconciliation UI
bean-import categorize    # Terminal-based transaction review
bean-import check         # Run bean-check
bean-import accounts      # Show linked accounts and mappings
```
