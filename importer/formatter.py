"""Format Plaid transactions as Beancount entries and write to the ledger."""

import json

from pathlib import Path

import yaml

from .categorizer import Categorizer

TRANSACTIONS_FILE = Path("ledger/transactions.beancount")
ACCOUNTS_CONFIG = Path("config/accounts.yaml")
DEDUP_FILE = Path("importer_state/imported_ids.json")


class Formatter:
    """Convert Plaid transaction dicts to Beancount text and append to ledger."""

    def __init__(self):
        self.categorizer = Categorizer()
        self.account_map = self._load_account_map()
        self.imported_ids = self._load_imported_ids()

    def process_sync_results(self, results: list[dict]) -> dict:
        """Process sync results from all institutions.

        Returns a summary dict with counts.
        """
        total_added = 0
        total_skipped = 0
        total_review = 0
        entries = []

        for result in results:
            for txn in result["added"]:
                txn_id = txn["transaction_id"]

                # Dedup: skip already-imported transactions
                if txn_id in self.imported_ids:
                    total_skipped += 1
                    continue

                # Skip pending transactions
                if txn.get("pending", False):
                    total_skipped += 1
                    continue

                entry, needs_review = self._format_transaction(txn)
                entries.append(entry)
                self.imported_ids.add(txn_id)
                total_added += 1
                if needs_review:
                    total_review += 1

        if entries:
            self._append_to_ledger(entries)
            self._save_imported_ids()

        return {
            "added": total_added,
            "skipped": total_skipped,
            "needs_review": total_review,
        }

    def _format_transaction(self, txn: dict) -> tuple[str, bool]:
        """Format a single Plaid transaction as a Beancount entry.

        Returns (beancount_entry_string, needs_review).
        """
        txn_date = txn["date"]
        payee = txn.get("merchant_name") or txn.get("name", "Unknown")
        narration = txn.get("name", "")
        amount = txn["amount"]
        currency = txn.get("iso_currency_code", "USD") or "USD"
        account_id = txn.get("account_id", "")
        plaid_category = txn.get("personal_finance_category")
        txn_id = txn["transaction_id"]

        # Map Plaid account to Beancount account
        bank_account = self.account_map.get(account_id, "Assets:Bank:Unknown")

        # Categorize the expense/income side
        expense_account, needs_review = self.categorizer.categorize(payee, plaid_category)

        # Plaid: positive amount = money leaving the account (expense)
        #         negative amount = money entering the account (income)
        if amount > 0:
            # Expense: money left the bank
            posting_amount = f"{amount:.2f} {currency}"
            lines = [
                f'  {expense_account}  {posting_amount}',
                f'  {bank_account}',
            ]
        else:
            # Income: money entered the bank
            posting_amount = f"{abs(amount):.2f} {currency}"
            lines = [
                f'  {bank_account}  {posting_amount}',
                f'  {expense_account}',
            ]

        # Build tags
        tags = ""
        if needs_review:
            tags += " #needs-review"

        # Clean payee/narration for beancount (escape quotes)
        payee_clean = payee.replace('"', '\\"')
        narration_clean = narration.replace('"', '\\"')

        header = f'{txn_date} * "{payee_clean}" "{narration_clean}"{tags}'
        metadata = f'  plaid-id: "{txn_id}"'

        entry = "\n".join([header, metadata] + lines) + "\n"
        return entry, needs_review

    def rebuild_from_raw(self, raw_dir: Path = Path("imports/raw")) -> dict:
        """Rebuild transactions.beancount from all local raw JSON files.

        Deduplicates by transaction_id and sorts chronologically.
        Updates imported_ids.json to match.
        """
        seen_ids: set[str] = set()
        all_txns: list[dict] = []

        for raw_file in sorted(raw_dir.glob("**/*.json")):
            try:
                data = json.loads(raw_file.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            for txn in data.get("added", []):
                txn_id = txn["transaction_id"]
                if txn_id not in seen_ids and not txn.get("pending", False):
                    seen_ids.add(txn_id)
                    all_txns.append(txn)

        all_txns.sort(key=lambda t: t["date"])

        entries = []
        needs_review_count = 0
        for txn in all_txns:
            entry, needs_review = self._format_transaction(txn)
            entries.append(entry)
            if needs_review:
                needs_review_count += 1

        header = (
            "; ============================================================\n"
            "; Imported Transactions (managed by Plaid importer)\n"
            "; ============================================================\n"
            "; Do not edit manually — this file is written by the importer.\n"
            "; Use journal.beancount for manual entries.\n"
        )
        with open(TRANSACTIONS_FILE, "w", encoding="utf-8") as f:
            f.write(header)
            for entry in entries:
                f.write("\n")
                f.write(entry)

        self.imported_ids = seen_ids
        self._save_imported_ids()

        return {"total": len(all_txns), "needs_review": needs_review_count}

    def _append_to_ledger(self, entries: list[str]) -> None:
        """Append formatted entries to transactions.beancount."""
        with open(TRANSACTIONS_FILE, "a", encoding="utf-8") as f:
            f.write("\n")
            for entry in entries:
                f.write(entry)
                f.write("\n")

    def _load_account_map(self) -> dict:
        """Load Plaid account ID -> Beancount account name mapping."""
        if not ACCOUNTS_CONFIG.exists():
            return {}
        data = yaml.safe_load(ACCOUNTS_CONFIG.read_text())
        return data.get("accounts", {}) or {}

    def _load_imported_ids(self) -> set:
        """Load set of already-imported transaction IDs."""
        if not DEDUP_FILE.exists():
            return set()
        data = json.loads(DEDUP_FILE.read_text())
        return set(data)

    def _save_imported_ids(self) -> None:
        """Persist imported transaction IDs."""
        DEDUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        DEDUP_FILE.write_text(json.dumps(sorted(self.imported_ids), indent=2))
