Help the user add a new transaction to the ledger.

Ask for:
1. Date (default: today)
2. Payee and narration
3. From account (debit)
4. To account (credit)
5. Amount and currency

Then generate a properly formatted Beancount transaction:

```
YYYY-MM-DD * "Payee" "Narration"
  Expenses:Category:Subcategory   100.00 USD
  Assets:Checking                -100.00 USD
```

Confirm with the user before appending it to the appropriate file.
