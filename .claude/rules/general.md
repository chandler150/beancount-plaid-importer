---
paths:
  - "**/*"
---

# General Project Conventions

- Never modify a transaction's date or amounts without confirming with the user
- When appending to a file, preserve existing formatting and blank-line spacing
- Prefer editing the most specific include file rather than main.beancount directly
- Run `bean-check main.beancount` after any structural change to the ledger
