"""Fetch transactions from Plaid using transactions_sync."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from plaid.model.investments_transactions_get_request import (
    InvestmentsTransactionsGetRequest,
)
from plaid.model.investments_transactions_get_request_options import (
    InvestmentsTransactionsGetRequestOptions,
)
from plaid.model.item_get_request import ItemGetRequest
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

    # Save raw response for audit (skip if nothing changed)
    if added or modified or removed:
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
        name = token_data["institution_name"]
        # One institution failing (expired login, outage) must not stop the
        # others from syncing: record the error and move on.
        try:
            result = sync_transactions(
                access_token=token_data["access_token"],
                institution_name=name,
            )
            result["institution"] = name
            results.append(result)

            if _has_investments_product(token_data["access_token"]):
                inv_result = fetch_investments(
                    access_token=token_data["access_token"],
                    institution_name=name,
                )
                inv_result["institution"] = name
                results.append(inv_result)
        except Exception as e:  # noqa: BLE001 — reported per institution
            results.append({"institution": name, **plaid_error_info(e)})

    return results


# Plaid error codes fixed by re-authenticating through Link update mode.
RELINK_ERROR_CODES = {
    "ITEM_LOGIN_REQUIRED",
    "PENDING_EXPIRATION",
    "PENDING_DISCONNECT",
    "INVALID_UPDATED_USERNAME",
    "ACCESS_NOT_GRANTED",
    "NO_ACCOUNTS",
}


def plaid_error_info(e: Exception) -> dict:
    """Summarize an exception (usually a Plaid ApiException) for display.

    Returns {"error_code", "error": message, "needs_relink": bool}.
    """
    code, message = None, str(e)
    body = getattr(e, "body", None)
    if body:
        try:
            data = json.loads(body)
            code = data.get("error_code")
            message = data.get("display_message") or data.get("error_message") or message
        except (ValueError, TypeError):
            pass
    return {
        "error_code": code or type(e).__name__,
        "error": message,
        "needs_relink": code in RELINK_ERROR_CODES,
    }


def _has_investments_product(access_token: str) -> bool:
    """Check whether the linked item has consented to the investments product."""
    client = get_plaid_client()
    resp = client.item_get(ItemGetRequest(access_token=access_token))
    products = [str(p) for p in (resp.item.products or [])]
    return "investments" in products


def fetch_investments(access_token: str, institution_name: str) -> dict:
    """Fetch investment transactions via investments/transactions/get.

    Plaid's transactions/sync does not return investment activity (trades,
    dividends, capital gains). This walks the date-range endpoint instead,
    persisting a 'last fetched through' marker per institution.
    """
    client = get_plaid_client()
    end = date.today()
    start = _load_investment_marker(institution_name) or (end - timedelta(days=730))

    transactions = []
    accounts = []
    securities_by_id: dict = {}
    offset = 0
    page_size = 500

    while True:
        req = InvestmentsTransactionsGetRequest(
            access_token=access_token,
            start_date=start,
            end_date=end,
            options=InvestmentsTransactionsGetRequestOptions(
                count=page_size,
                offset=offset,
            ),
        )
        response = client.investments_transactions_get(req)
        transactions.extend(response.investment_transactions)
        if not accounts:
            accounts = response.accounts
        for s in response.securities:
            securities_by_id[s.security_id] = s
        total = response.total_investment_transactions
        offset += len(response.investment_transactions)
        if offset >= total or not response.investment_transactions:
            break

    # Investment endpoint also returns linked depository/credit accounts —
    # those are already covered by transactions/sync, so drop them.
    non_investment_ids = {
        a.account_id for a in accounts
        if str(a.type) in ("depository", "credit")
    }
    transactions = [t for t in transactions if t.account_id not in non_investment_ids]

    if transactions:
        _save_raw_investments(
            institution_name, transactions, accounts, list(securities_by_id.values()), start, end
        )
    _save_investment_marker(institution_name, end)

    return {
        "added": transactions,
        "modified": [],
        "removed": [],
        "is_investments": True,
    }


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


def _load_investment_marker(institution_name: str) -> date | None:
    """Load the last-fetched date for an investment account."""
    marker = STATE_DIR / f"{_safe_name(institution_name)}_investments.txt"
    if marker.exists():
        return date.fromisoformat(marker.read_text().strip())
    return None


def _save_investment_marker(institution_name: str, end_date: date) -> None:
    """Persist the last-fetched date for investment transactions."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    marker = STATE_DIR / f"{_safe_name(institution_name)}_investments.txt"
    marker.write_text(end_date.isoformat())


def _save_raw_investments(
    institution_name: str,
    transactions: list,
    accounts: list,
    securities: list,
    start: date,
    end: date,
) -> None:
    """Save raw investment transaction data for audit and rebuild."""
    today = datetime.now().strftime("%Y-%m-%d")
    inst_dir = RAW_DIR / _safe_name(institution_name)
    inst_dir.mkdir(parents=True, exist_ok=True)

    out_path = inst_dir / f"{today}_investments.json"
    counter = 1
    while out_path.exists():
        counter += 1
        out_path = inst_dir / f"{today}_investments_{counter}.json"

    data = {
        "timestamp": today,
        "institution": institution_name,
        "kind": "investments",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "accounts": [
            {"account_id": a.account_id, "name": a.name, "type": str(a.type), "subtype": str(a.subtype)}
            for a in accounts
        ],
        "securities": [_security_to_dict(s) for s in securities],
        "added": [_inv_txn_to_dict(t) for t in transactions],
    }
    out_path.write_text(json.dumps(data, indent=2, default=str))


def _security_to_dict(sec) -> dict:
    """Convert a Plaid Security to a plain dict, including option contracts."""
    out = {
        "security_id": sec.security_id,
        "ticker_symbol": getattr(sec, "ticker_symbol", None),
        "name": getattr(sec, "name", None),
        "type": str(getattr(sec, "type", "")) or None,
        "cusip": getattr(sec, "cusip", None),
        "isin": getattr(sec, "isin", None),
        "iso_currency_code": getattr(sec, "iso_currency_code", None),
        "is_cash_equivalent": getattr(sec, "is_cash_equivalent", None),
        "close_price": float(sec.close_price) if getattr(sec, "close_price", None) is not None else None,
        "close_price_as_of": str(sec.close_price_as_of) if getattr(sec, "close_price_as_of", None) else None,
        "sector": getattr(sec, "sector", None),
        "industry": getattr(sec, "industry", None),
    }
    option = getattr(sec, "option_contract", None)
    if option is not None:
        out["option_contract"] = {
            "contract_type": str(getattr(option, "contract_type", "")) or None,
            "expiration_date": str(option.expiration_date) if getattr(option, "expiration_date", None) else None,
            "strike_price": float(option.strike_price) if getattr(option, "strike_price", None) is not None else None,
            "underlying_security_id": getattr(option, "underlying_security_id", None),
        }
    return out


def _inv_txn_to_dict(txn) -> dict:
    """Convert a Plaid InvestmentTransaction to a plain dict."""
    return {
        "investment_transaction_id": txn.investment_transaction_id,
        "account_id": txn.account_id,
        "security_id": txn.security_id,
        "date": str(txn.date),
        "name": txn.name,
        "quantity": float(txn.quantity) if txn.quantity is not None else None,
        "amount": float(txn.amount) if txn.amount is not None else None,
        "price": float(txn.price) if txn.price is not None else None,
        "fees": float(txn.fees) if txn.fees is not None else None,
        "type": str(txn.type),
        "subtype": str(txn.subtype),
        "iso_currency_code": txn.iso_currency_code,
    }


def _save_raw(
    institution_name: str,
    added: list,
    modified: list,
    removed: list,
) -> None:
    """Save raw Plaid responses to imports/raw/<institution>/<date>.json."""
    today = datetime.now().strftime("%Y-%m-%d")
    inst_dir = RAW_DIR / _safe_name(institution_name)
    inst_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{today}.json"

    # If multiple syncs on the same day, append a counter
    out_path = inst_dir / filename
    counter = 1
    while out_path.exists():
        counter += 1
        out_path = inst_dir / f"{today}_{counter}.json"

    # Convert Plaid model objects to dicts for JSON serialization
    data = {
        "timestamp": today,
        "institution": institution_name,
        "added": [_txn_to_dict(t) for t in added],
        "modified": [_txn_to_dict(t) for t in modified],
        "removed": [{"transaction_id": r.transaction_id} for r in removed],
    }
    out_path.write_text(json.dumps(data, indent=2, default=str))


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
        "counterparties": [
            {
                "name": c.name,
                "type": str(c.type) if c.type else None,
                "confidence_level": str(c.confidence_level) if c.confidence_level else None,
                "entity_id": c.entity_id,
                "website": c.website,
            }
            for c in (getattr(txn, "counterparties", None) or [])
        ],
    }
