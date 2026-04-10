---
name: import
description: Import transactions from a CSV or OFX file into the Beancount ledger
---

Help the user import transactions from an exported bank/card file.

1. Ask for the file path and which account it belongs to
2. Read the file and parse its transactions
3. For each transaction, generate a Beancount entry — infer the `Expenses:*` or `Income:*` account from the payee name where possible, otherwise use `Expenses:Uncategorized`
4. Show the user the proposed entries and ask for confirmation or corrections
5. Append confirmed entries to the appropriate transactions file (e.g. `transactions/YYYY.beancount`)
6. Run `bean-check main.beancount` after importing to verify no errors were introduced
