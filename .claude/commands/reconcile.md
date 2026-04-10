---
name: reconcile
description: Reconcile a Beancount account against a bank statement or CSV export
---

Help the user reconcile an account.

1. Ask which account to reconcile and the statement end date
2. Run bean-query to get the current balance:
   ```bash
   bean-query main.beancount "SELECT sum(position) WHERE account = '<ACCOUNT>' AND date <= <DATE>"
   ```
3. Ask the user for the statement closing balance
4. Compare the two and identify any discrepancy
5. If there's a gap, help find missing or duplicate transactions by querying recent entries:
   ```bash
   bean-query main.beancount "SELECT date, payee, narration, position WHERE account = '<ACCOUNT>' AND date > <LAST_RECONCILED> ORDER BY date"
   ```
6. Once balanced, suggest adding a `balance` assertion directive to lock the ledger at that date
