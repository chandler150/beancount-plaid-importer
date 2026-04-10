"""Plaid Source plugin for beancount-import.

Provides pending Plaid transactions to beancount-import's reconciliation
engine, which handles matching, classification, and the review UI.
"""

import collections
import hashlib
import json
from datetime import date, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Optional

from beancount.core.amount import Amount
from beancount.core.data import Transaction, TxnPosting, new_metadata
from beancount.core.number import D

from beancount_import.source import AssociatedData, ImportResult, SourceResults, Source

from .fetcher import sync_transactions, _txn_to_dict
from .link import get_access_tokens

import yaml


PlaidTransaction = collections.namedtuple(
    "PlaidTransaction",
    [
        "plaid_id",
        "account_id",
        "date",
        "amount",
        "currency",
        "name",
        "merchant_name",
        "pending",
        "plaid_category_primary",
        "plaid_category_detailed",
    ],
)


class PlaidSource(Source):
    """beancount-import Source that fetches transactions from Plaid.

    Parameters
    ----------
    access_tokens_dir : str
        Path to directory containing Plaid access token JSON files.
    account_mapping : dict
        Mapping of Plaid account_id -> Beancount account name.
    data_dir : str
        Path to directory for storing raw Plaid data and sync state.
    """

    def __init__(
        self,
        account_mapping: Optional[dict] = None,
        data_dir: str = "imports/raw",
        log_status=None,
    ):
        super().__init__(log_status=log_status or (lambda x: None))
        self.data_dir = Path(data_dir)
        self.account_mapping = account_mapping or {}
        self._raw_by_plaid_id: dict[str, dict] = {}  # plaid_id -> raw transaction dict

    @property
    def name(self) -> str:
        return "plaid"

    def get_associated_data(self, entry):
        """Return formatted Plaid transaction details for the Source Data tab."""
        if not isinstance(entry, Transaction):
            return None

        # Check both underscore and hyphen variants
        plaid_id = entry.meta.get("plaid_id") or entry.meta.get("plaid-id")

        # Also check posting metadata
        if not plaid_id and entry.postings:
            for p in entry.postings:
                if p.meta:
                    plaid_id = p.meta.get("plaid_id") or p.meta.get("plaid-id")
                    if plaid_id:
                        break

        if not plaid_id:
            return None

        raw = self._raw_by_plaid_id.get(plaid_id)
        if raw is None:
            return None

        merchant = raw.get("merchant_name") or ""
        name = raw.get("name", "N/A")
        amount = abs(raw.get("amount", 0))
        direction = "Outflow (expense)" if raw.get("amount", 0) > 0 else "Inflow (income/credit)"
        currency = raw.get("iso_currency_code", "USD")
        pending = raw.get("pending", False)
        acct_id = raw.get("account_id", "")
        bc_account = self.account_mapping.get(acct_id, "unmapped")

        esc = html_escape
        rows = [
            ("Date", esc(str(raw.get("date", "N/A")))),
            ("Name", esc(name)),
        ]
        if merchant:
            rows.append(("Merchant", esc(merchant)))
        rows.append(("Amount", f"${amount:.2f} {esc(currency)}"))
        rows.append(("Direction", direction))
        rows.append(("Status", "Pending" if pending else "Posted"))

        pfc = raw.get("personal_finance_category")
        if pfc:
            rows.append(("Category", esc(pfc.get("primary", "N/A"))))
            rows.append(("Subcategory", esc(pfc.get("detailed", "N/A"))))

        legacy_cat = raw.get("category")
        if legacy_cat:
            rows.append(("Legacy Category", " &gt; ".join(esc(c) for c in legacy_cat)))

        rows.append(("Bank Account", esc(bc_account)))
        rows.append(("Plaid ID", esc(plaid_id)))

        table_rows = "\n".join(
            f"<tr><td style='padding:4px 12px 4px 0;font-weight:600;color:#555;'>{k}</td>"
            f"<td style='padding:4px 0;'>{v}</td></tr>"
            for k, v in rows
        )

        heading = esc(merchant or name)
        html = f"""<!DOCTYPE html>
<html><head><style>
body {{ font-family: system-ui, sans-serif; padding: 16px; margin: 0; background: #fafafa; }}
h2 {{ margin: 0 0 12px; font-size: 18px; }}
table {{ border-collapse: collapse; }}
</style></head><body>
<h2>{heading}</h2>
<table>{table_rows}</table>
</body></html>"""

        detail_dir = self.data_dir / "details"
        detail_dir.mkdir(parents=True, exist_ok=True)
        detail_path = detail_dir / f"{plaid_id}.html"
        detail_path.write_text(html)

        return [
            AssociatedData(
                description=f"{merchant or name} — ${amount:.2f}",
                type="text/html",
                path=str(detail_path),
                meta=("plaid_id", plaid_id),
            )
        ]

    def get_example_key_value_pairs(self, transaction, posting):
        """Extract key-value pairs for the classifier.

        The classifier uses these to learn patterns like:
        'merchant_name=STARBUCKS -> Expenses:Food:Restaurants'
        """
        result = dict()
        meta = transaction.meta
        if "plaid_name" in meta:
            result["plaid_name"] = meta["plaid_name"]
        if "plaid_merchant" in meta:
            result["plaid_merchant"] = meta["plaid_merchant"]
        if "plaid_category" in meta:
            result["plaid_category"] = meta["plaid_category"]
        if "filename" in meta:
            result["filename"] = meta["filename"]
        return result

    def is_posting_cleared(self, posting) -> bool:
        """A posting is cleared if it has a plaid_id (confirmed by Plaid)."""
        meta = posting.meta if hasattr(posting, 'meta') else None
        if meta and "plaid_id" in meta:
            return True
        return False

    def prepare(self, journal, results: SourceResults):
        """Fetch transactions from Plaid and add them as pending entries.

        This is called by beancount-import's reconciler when starting up.
        """
        # Declare which accounts we're authoritative for
        for beancount_account in self.account_mapping.values():
            results.add_account(beancount_account)

        # Load pending transactions from raw JSON files
        pending_txns = self._load_pending_transactions()

        for txn in pending_txns:
            if txn.pending:
                continue  # Skip pending (unconfirmed) transactions

            result = self._make_import_result(txn)
            if result is not None:
                results.add_pending_entry(result)

    def _load_pending_transactions(self) -> list[PlaidTransaction]:
        """Load transactions from raw JSON files in the data directory.

        Reads the most recent sync file per institution. The user should
        run `bean-import sync` before `bean-import reconcile` to refresh.
        """
        txns = []
        if not self.data_dir.exists():
            return txns

        for raw_file in sorted(self.data_dir.glob("*.json")):
            try:
                data = json.loads(raw_file.read_text())
            except (json.JSONDecodeError, OSError):
                continue

            for t in data.get("added", []):
                self._raw_by_plaid_id[t["transaction_id"]] = t
                txns.append(
                    PlaidTransaction(
                        plaid_id=t["transaction_id"],
                        account_id=t["account_id"],
                        date=date.fromisoformat(t["date"]),
                        amount=t["amount"],
                        currency=t.get("iso_currency_code", "USD") or "USD",
                        name=t.get("name", ""),
                        merchant_name=t.get("merchant_name"),
                        pending=t.get("pending", False),
                        plaid_category_primary=(
                            t["personal_finance_category"]["primary"]
                            if t.get("personal_finance_category")
                            else None
                        ),
                        plaid_category_detailed=(
                            t["personal_finance_category"]["detailed"]
                            if t.get("personal_finance_category")
                            else None
                        ),
                    )
                )
        return txns

    def _make_import_result(self, txn: PlaidTransaction) -> Optional[ImportResult]:
        """Convert a PlaidTransaction into a beancount-import ImportResult."""
        bank_account = self.account_mapping.get(txn.account_id)
        if bank_account is None:
            # Unmapped account — skip, or use a fallback
            bank_account = "Assets:Bank:Unknown"

        payee = txn.merchant_name or txn.name or "Unknown"
        narration = txn.name or ""

        # Build metadata
        meta = new_metadata("<plaid>", 0)
        meta["plaid_id"] = txn.plaid_id
        meta["plaid_name"] = txn.name
        if txn.merchant_name:
            meta["plaid_merchant"] = txn.merchant_name
        if txn.plaid_category_primary:
            meta["plaid_category"] = txn.plaid_category_primary
        meta["filename"] = "<plaid>"
        meta["lineno"] = 0

        # Plaid: positive = money leaving account (expense)
        #        negative = money entering account (income)
        amount_val = D(str(txn.amount))
        currency = txn.currency

        if txn.amount > 0:
            # Expense
            postings = [
                self._make_posting("Expenses:FIXME", Amount(amount_val, currency), meta=None),
                self._make_posting(bank_account, Amount(-amount_val, currency), meta={"plaid_id": txn.plaid_id}),
            ]
        else:
            # Income
            postings = [
                self._make_posting(bank_account, Amount(-amount_val, currency), meta={"plaid_id": txn.plaid_id}),
                self._make_posting("Income:FIXME", Amount(amount_val, currency), meta=None),
            ]

        transaction = Transaction(
            meta=meta,
            date=txn.date,
            flag="*",
            payee=payee,
            narration=narration,
            tags=frozenset(),
            links=frozenset(),
            postings=postings,
        )

        return ImportResult(
            date=txn.date,
            entries=[transaction],
            info={"type": "text/plain", "filename": f"plaid:{txn.plaid_id}"},
        )

    def _make_posting(self, account, amount, meta=None):
        """Create a beancount Posting."""
        from beancount.core.data import Posting

        return Posting(
            account=account,
            units=amount,
            cost=None,
            price=None,
            flag=None,
            meta=meta or {},
        )


def load(spec: dict = None, log_status=None, **kwargs) -> PlaidSource:
    """Factory function to create a PlaidSource.

    Called by beancount-import's load_source (via data_sources JSON spec)
    or directly from run.py/CLI.

    Spec keys (all optional):
        accounts_config: path to accounts.yaml (default: config/accounts.yaml)
        data_dir: path to raw JSON directory (default: imports/raw)
    """
    if spec is None:
        spec = {}
    accounts_config = spec.get("accounts_config", kwargs.get("accounts_config", "config/accounts.yaml"))
    data_dir = spec.get("data_dir", kwargs.get("data_dir", "imports/raw"))

    account_mapping = {}
    config_path = Path(accounts_config)
    if config_path.exists():
        data = yaml.safe_load(config_path.read_text())
        account_mapping = data.get("accounts", {}) or {}

    return PlaidSource(
        account_mapping=account_mapping,
        data_dir=data_dir,
        log_status=log_status,
    )
