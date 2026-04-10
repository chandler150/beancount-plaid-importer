"""Fetch transactions from Plaid using transactions_sync."""

import json
from datetime import datetime
from pathlib import Path

from plaid.model.transactions_sync_request import TransactionsSyncRequest

from .plaid_client import get_plaid_client

STATE_DIR = Path("importer_state")
RAW_DIR = Path("imports/raw")


def _safe_name(name: str) -> str:
    """Sanitize a string for safe use in file paths."""
    return "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip("_")


def sync_transactions(access_token: str, institution_name: str) -> dict:
    """Pull new transactions for a single institution.

    Uses Plaid's transactions/sync endpoint for incremental updates.
    Returns a dict with 'added', 'modified', and 'removed' transaction lists.
    """
    client = get_plaid_client()
    cursor = _load_cursor(institution_name)

    added = []
    modified = []
    removed = []
    has_more = True

    while has_more:
        req = TransactionsSyncRequest(
            access_token=access_token,
            cursor=cursor or "",
        )
        response = client.transactions_sync(req)

        added.extend(response.added)
        modified.extend(response.modified)
        removed.extend(response.removed)

        cursor = response.next_cursor
        has_more = response.has_more

    # Save the cursor for next sync
    _save_cursor(institution_name, cursor)

    # Save raw response for audit
    _save_raw(institution_name, added, modified, removed)

    return {
        "added": added,
        "modified": modified,
        "removed": removed,
    }


def sync_all() -> list[dict]:
    """Sync transactions for all linked institutions.

    Returns a list of results, one per institution.
    """
    from .link import get_access_tokens

    results = []
    tokens = get_access_tokens()
    if not tokens:
        return results

    for token_data in tokens:
        result = sync_transactions(
            access_token=token_data["access_token"],
            institution_name=token_data["institution_name"],
        )
        result["institution"] = token_data["institution_name"]
        results.append(result)

    return results


def _load_cursor(institution_name: str) -> str | None:
    """Load the sync cursor for an institution."""
    cursor_file = STATE_DIR / f"{_safe_name(institution_name)}_cursor.txt"
    if cursor_file.exists():
        return cursor_file.read_text().strip()
    return None


def _save_cursor(institution_name: str, cursor: str) -> None:
    """Persist the sync cursor for next run."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    cursor_file = STATE_DIR / f"{_safe_name(institution_name)}_cursor.txt"
    cursor_file.write_text(cursor)


def _save_raw(
    institution_name: str,
    added: list,
    modified: list,
    removed: list,
) -> None:
    """Save raw Plaid responses to imports/raw/ for audit trail."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{_safe_name(institution_name)}_{timestamp}.json"

    # Convert Plaid model objects to dicts for JSON serialization
    data = {
        "timestamp": timestamp,
        "institution": institution_name,
        "added": [_txn_to_dict(t) for t in added],
        "modified": [_txn_to_dict(t) for t in modified],
        "removed": [{"transaction_id": r.transaction_id} for r in removed],
    }
    (RAW_DIR / filename).write_text(json.dumps(data, indent=2, default=str))


def _txn_to_dict(txn) -> dict:
    """Convert a Plaid Transaction object to a plain dict."""
    return {
        "transaction_id": txn.transaction_id,
        "account_id": txn.account_id,
        "date": str(txn.date),
        "name": txn.name,
        "merchant_name": getattr(txn, "merchant_name", None),
        "amount": float(txn.amount),
        "iso_currency_code": txn.iso_currency_code,
        "pending": txn.pending,
        "category": txn.category,
        "personal_finance_category": (
            {
                "primary": txn.personal_finance_category.primary,
                "detailed": txn.personal_finance_category.detailed,
            }
            if txn.personal_finance_category
            else None
        ),
    }
