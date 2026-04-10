Run a summary report on the Beancount ledger using bean-query.

Ask the user which report they want if not specified. Options:

- **expenses** — spending by category this year
- **income** — income sources this year
- **balances** — current account balances
- **net-worth** — assets minus liabilities

Then run the appropriate bean-query command:

```bash
# Expenses by account
bean-query main.beancount "SELECT account, sum(position) AS total WHERE account ~ '^Expenses' AND year = YEAR(today()) GROUP BY account ORDER BY total DESC"

# Income by account
bean-query main.beancount "SELECT account, sum(position) AS total WHERE account ~ '^Income' AND year = YEAR(today()) GROUP BY account ORDER BY total DESC"

# Current balances
bean-query main.beancount "SELECT account, sum(position) AS balance WHERE account ~ '^Assets|^Liabilities' GROUP BY account ORDER BY account"

# Net worth
bean-query main.beancount "SELECT sum(position) AS net_worth WHERE account ~ '^Assets|^Liabilities'"
```

Present the results in a clean, readable table.
