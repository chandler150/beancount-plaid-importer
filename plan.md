# Beancount Project Plan

## Goal

Rebuild a Beancount plain-text accounting system with:
- **Fava** for ledger visualization
- **Plaid API** for reliable, format-stable transaction ingestion
- **beancount-import** ([jbms/beancount-import](https://github.com/jbms/beancount-import)) for interactive reconciliation, smart categorization, and duplicate matching

---

## Phase 1: Beancount Ledger Structure

Set up the core beancount files and their roles.

| File | Purpose |
|---|---|
| `firstbean.beancount` | Main entry point. `include` directives for all other files. |
| `accounts.beancount` | All `open` / `close` account directives (Assets, Liabilities, Income, Expenses, Equity). |
| `transactions.beancount` | Imported transactions (output target of the Plaid importer). |
| `journal.beancount` | Manual journal entries (adjustments, transfers, corrections). |
| `prices.beancount` | `price` directives for commodities/currencies. |
| `retained.beancount` | Retained earnings / year-end equity roll-forward entries. |
| `ignored.beancount` | Transactions explicitly excluded from reporting (duplicates, noise). |
| `budget.beancount` | Budget directives (using `custom` directives or fava budget plugin). |

### Tasks
- [ ] Create `firstbean.beancount` with all includes and option directives
- [ ] Create `accounts.beancount` with initial account hierarchy
- [ ] Create stub files for `transactions.beancount`, `journal.beancount`, `prices.beancount`, `retained.beancount`, `ignored.beancount`, `budget.beancount`
- [ ] Validate with `bean-check firstbean.beancount`

---

## Phase 2: Fava Configuration

- [ ] Install Fava (`pip install fava`)
- [ ] Verify `fava firstbean.beancount` launches and loads all files
- [ ] Add any Fava-specific `custom` directives (e.g., `fava-option`, sidebar config)

---

## Phase 3: Plaid Importer

Replace CSV-based importers with Plaid API to get transactions in a consistent schema regardless of bank-side format changes.

### Architecture

```
Plaid API  -->  plaid_importer.py  -->  transactions.beancount
                     |
                     +--> categorizer (rule engine)
                     +--> dedup (avoid re-importing)
```

### 3a: Plaid Setup
- [ ] Create a Plaid developer account (https://dashboard.plaid.com)
- [ ] Obtain `client_id` and `secret` (Sandbox first, then Development)
- [ ] Store credentials securely (env vars or `.env` file, gitignored)
- [ ] Decide which Plaid products to use (`transactions` is primary; optionally `investments` for prices)

### 3b: Plaid Link / Token Exchange
- [ ] Build a small Flask/FastAPI app (or CLI script) to run Plaid Link and exchange a `public_token` for an `access_token`
- [ ] Store `access_token` per institution securely (encrypted file or keyring)
- [ ] Support linking multiple bank accounts

### 3c: Transaction Fetcher
- [ ] Use `plaid.api.PlaidApi.transactions_sync` (preferred) or `transactions_get` to pull transactions
- [ ] Store a sync cursor per account so subsequent runs are incremental
- [ ] Handle pagination (Plaid returns max 500 per page)
- [ ] Save raw Plaid JSON responses to `imports/raw/` for audit trail

### 3d: Beancount Formatter
- [ ] Map Plaid transaction fields to Beancount transaction format:
  - `date` -> transaction date
  - `name` / `merchant_name` -> payee
  - `amount` -> posting amount (note: Plaid uses positive = debit for depository accounts)
  - `account_id` -> map to Beancount account name
  - `personal_finance_category` -> initial Expenses/Income category guess
- [ ] Generate proper two-legged postings (bank account + expense/income account)
- [ ] Handle pending vs posted transactions
- [ ] Write output to `transactions.beancount` (append mode, with date markers)

### 3e: Categorization Engine
- [ ] Build a rules file (`config/categories.yaml`) mapping merchant patterns to accounts
  - Example: `payee ~ "WHOLE FOODS" -> Expenses:Food:Groceries`
- [ ] Use Plaid's `personal_finance_category` as a fallback
- [ ] Flag uncategorized transactions for manual review (add `#needs-review` tag)
- [ ] Support learning: after manual categorization, offer to add new rules

### 3f: Deduplication
- [ ] Track imported transaction IDs (`plaid_transaction_id`) in a state file or metadata
- [ ] On re-import, skip already-imported transactions
- [ ] Handle Plaid's modified/removed transaction updates (via `transactions_sync`)

---

## Phase 4: beancount-import Integration

[jbms/beancount-import](https://github.com/jbms/beancount-import) provides a web UI for
reviewing, matching, and categorizing imported transactions. It has a Source plugin system,
a decision-tree classifier that learns your categorization patterns over time, and
sophisticated duplicate matching.

### Architecture

```
Plaid API  -->  PlaidSource (beancount-import Source plugin)
                     |
                     v
              beancount-import reconciliation engine
                     |
                     +--> matching (finds duplicates against existing journal)
                     +--> classifier (predicts accounts from past decisions)
                     +--> web UI (review, accept, recategorize)
                     |
                     v
              transactions.beancount (accepted entries written here)
```

### 4a: PlaidSource Plugin
- [ ] Create `importer/plaid_source.py` implementing beancount-import's Source interface
- [ ] In `prepare()`, call Plaid `transactions_sync` to fetch pending transactions
- [ ] Format each transaction as a beancount entry with `Expenses:FIXME` for unknown accounts
- [ ] Store `plaid_id` in metadata for deduplication
- [ ] Declare authority over mapped bank accounts (for cleared posting detection)
- [ ] Implement `get_example_key_value_pairs()` to feed the classifier (merchant name, Plaid category, amount)

### 4b: run.py Configuration
- [ ] Create `run.py` that wires up PlaidSource with account mappings from `config/accounts.yaml`
- [ ] Point journal at `firstbean.beancount`
- [ ] Configure data directory for beancount-import state
- [ ] Launch the Tornado web server

### 4c: Workflow
- [ ] `bean-import link` — connect banks via Plaid Link (existing)
- [ ] `bean-import sync` — pull raw transactions from Plaid into `imports/raw/` (existing)
- [ ] `bean-import reconcile` — launch beancount-import web UI to review and accept transactions
- [ ] Accepted transactions are written to the journal with metadata preventing re-import
- [ ] Classifier learns from each acceptance, improving future predictions

---

## Phase 5: CLI / Workflow

- [ ] CLI entry point `bean-import` with commands:
  - `link` — run Plaid Link to connect a new bank
  - `sync` — pull new transactions from Plaid (raw fetch + format)
  - `reconcile` — launch beancount-import web UI for review/categorization
  - `categorize` — quick terminal review of `#needs-review` transactions (fallback)
  - `check` — run `bean-check` on the ledger
  - `accounts` — show linked accounts and mappings

---

## Phase 6: Polish

- [ ] Add `.gitignore` (exclude `.env`, `access_tokens`, `imports/raw/`)
- [ ] Write a `README.md` with setup instructions
- [ ] Add sample category rules
- [ ] Consider: auto-fetch prices via Plaid Investments or `bean-price`

---

## Decisions

- **Beancount v2** — better Fava/plugin ecosystem support
- **Plaid Development tier** — 100 free linked items, sufficient for personal use
- User has existing beancount files to drop in once the scaffolding and importer work
