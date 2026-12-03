"""Turn transcribed bank/card statements (CSV) into Plaid-shaped raw JSON.

For periods Plaid can't reach (older than its history window), transactions are
transcribed from PDF statements into a CSV, then converted here into the same
raw format `bean-import sync` writes under imports/raw/. The reconcile source
(plaid_source.PlaidSource) then offers them as pending entries exactly like
Plaid transactions; nothing is written to the ledger by this step.

CSV columns (header required):
    statement_close  closing date of the statement the row appears on (YYYY-MM-DD)
    trans_date       transaction date (YYYY-MM-DD); used as the entry date
    post_date        posting date (YYYY-MM-DD)
    reference        the statement's reference number; must be unique per account
    description      description as printed
    amount           USD; positive = charge (money out), negative = payment/credit
    fx_amount, fx_currency, fx_rate   optional, for foreign-currency charges

Sign convention matches Plaid: positive amounts leave the account.
"""

import csv
import json
import re
from decimal import Decimal
from pathlib import Path

RAW_DIR = Path("imports/raw")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def csv_to_raw(csv_path: Path, institution: str, account_id: str) -> tuple[Path, int]:
    """Convert a statement CSV into imports/raw/<institution>/statement-<csv stem>.json.

    Transaction IDs are `stmt-<account_id>-<reference>`, so re-running the
    conversion produces the same IDs and reconcile never offers a row twice.
    Returns (output path, number of transactions).
    """
    rows = list(csv.DictReader(csv_path.open(newline="")))
    added, seen = [], set()
    for row in rows:
        ref = row["reference"].strip()
        txn_id = f"stmt-{_slug(account_id).removeprefix('statement-')}-{ref}"
        if txn_id in seen:
            raise ValueError(f"Duplicate reference {ref!r} in {csv_path}")
        seen.add(txn_id)
        txn = {
            "transaction_id": txn_id,
            "account_id": account_id,
            "date": row["trans_date"],
            "authorized_date": row["trans_date"],
            "posted_date": row.get("post_date") or row["trans_date"],
            "amount": float(Decimal(row["amount"])),
            "iso_currency_code": "USD",
            "name": row["description"].strip(),
            "merchant_name": None,
            "pending": False,
            "personal_finance_category": None,
            "source": "statement",
            "statement_close": row.get("statement_close"),
            "reference": ref,
        }
        if row.get("fx_amount"):
            txn["original_amount"] = float(Decimal(row["fx_amount"]))
            txn["original_currency"] = row.get("fx_currency")
            txn["fx_rate"] = row.get("fx_rate")
        added.append(txn)

    inst_dir = RAW_DIR / institution
    inst_dir.mkdir(parents=True, exist_ok=True)
    out_path = inst_dir / f"statement-{csv_path.parent.name}-{csv_path.stem}.json"
    data = {
        "timestamp": None,
        "institution": institution,
        "source": "statement",
        "source_file": str(csv_path),
        "added": added,
        "modified": [],
        "removed": [],
    }
    out_path.write_text(json.dumps(data, indent=2))
    return out_path, len(added)
