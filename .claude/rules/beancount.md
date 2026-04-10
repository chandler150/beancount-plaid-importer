---
paths:
  - "**/*.beancount"
---

# Beancount File Conventions

- Use 2-space indentation for transaction postings
- Always include both a payee and narration string: `* "Payee" "Narration"`
- Amounts must align vertically within a transaction
- Leave a blank line between transactions
- Use `!` flag for transactions that need review, `*` for cleared
- Account names use TitleCase segments separated by colons: `Expenses:Food:Groceries`
- Commodities are uppercase: `USD`, `GBP`, `EUR`
- Dates are ISO 8601: `YYYY-MM-DD`
- Do not omit the second posting amount — always make both legs explicit unless one is clearly the balancing entry
- `balance` assertions go on the day *after* the statement closing date
- Add a `; comment` to unusual or non-obvious transactions
