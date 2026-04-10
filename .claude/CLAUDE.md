# Beancount Project

## Overview

This is a [Beancount](https://beancount.github.io/) plain-text accounting project using double-entry bookkeeping.

## File Structure

```
.
├── main.beancount          # Entry point — includes all other files
├── accounts/               # Account definitions and opening balances
├── transactions/           # Transaction files, typically organized by year/month
├── prices/                 # Price directives for commodities
└── reports/                # Fava config or custom report scripts
```

## Conventions

- Transactions are organized chronologically
- Account names follow Beancount's 5-root hierarchy: `Assets`, `Liabilities`, `Income`, `Expenses`, `Equity`
- Currency is primarily expressed in the native commodity (e.g. `USD`, `GBP`)

## Common Commands

```bash
# Validate the ledger
bean-check main.beancount

# Start Fava web interface
fava main.beancount

# Query with bean-query
bean-query main.beancount "SELECT account, sum(position) WHERE account ~ 'Expenses' GROUP BY account"
```

## Notes

<!-- Add project-specific notes here -->
