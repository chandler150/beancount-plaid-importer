"""Fetch Plaid investment holdings and reconcile against the beancount ledger."""

from __future__ import annotations

import json
import re
import subprocess
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import keyring
import yaml
from plaid.model.accounts_get_request import AccountsGetRequest
from plaid.model.investments_holdings_get_request import InvestmentsHoldingsGetRequest

from .link import SERVICE_NAME, _get_index, get_access_tokens
from .plaid_client import get_plaid_client

PRICES_FILE = Path("ledger/prices.beancount")
BALANCES_FILE = Path("ledger/balances.beancount")
COMMODITIES_FILE = Path("ledger/commodities.beancount")
ACCOUNTS_CONFIG = Path("config/accounts.yaml")


def fetch_all_holdings() -> dict:
    """Pull holdings from every linked institution that supports investments.

    Returns a dict with:
      prices:    {ticker: (date, price)}
      holdings:  list of {institution, account_id, ticker, security_name, ...}
      securities: {ticker: {type, name}} for commodity classification
    """
    client = get_plaid_client()
    prices: dict[str, tuple[str, float]] = {}
    holdings: list[dict] = []
    securities: dict[str, dict] = {}

    for token_data in get_access_tokens():
        token = token_data["access_token"]
        institution = token_data["institution_name"]
        try:
            resp = client.investments_holdings_get(
                InvestmentsHoldingsGetRequest(access_token=token)
            )
        except Exception:
            continue  # institution doesn't support investments

        sec_map = {s.security_id: s for s in resp.securities}
        for s in resp.securities:
            ticker = s.ticker_symbol
            if not ticker or not re.match(r"^[A-Z]{1,8}$", ticker):
                continue
            if ticker not in securities:
                securities[ticker] = {
                    "type": str(s.type) if s.type else None,
                    "name": s.name or "",
                }
            price = float(s.close_price) if s.close_price is not None else None
            as_of = str(s.close_price_as_of) if s.close_price_as_of else None
            if price is None or as_of is None:
                continue
            prev = prices.get(ticker)
            if prev is None or as_of > prev[0]:
                prices[ticker] = (as_of, price)

        for h in resp.holdings:
            sec = sec_map.get(h.security_id)
            if sec is None:
                continue
            holdings.append({
                "institution": institution,
                "account_id": h.account_id,
                "ticker": sec.ticker_symbol,
                "security_name": sec.name,
                "quantity": float(h.quantity),
                "value": float(h.institution_value) if h.institution_value else None,
            })

    return {"prices": prices, "holdings": holdings, "securities": securities}


def fetch_account_balances() -> list[dict]:
    """Pull current balance for every linked deposit/credit/investment account.

    Returns a list of {account_id, account_name, type, subtype, balance, currency}.
    For credit accounts, balance is negated so it lands on the Liabilities side.
    """
    client = get_plaid_client()
    out: list[dict] = []
    for token_data in get_access_tokens():
        token = token_data["access_token"]
        try:
            resp = client.accounts_get(AccountsGetRequest(access_token=token))
        except Exception:
            continue
        for a in resp.accounts:
            current = a.balances.current
            if current is None:
                continue
            balance = float(current)
            atype = str(a.type) if a.type else ""
            # Credit balances are positive in Plaid (amount owed) but should
            # be negative on the Liabilities side in beancount.
            if atype == "credit":
                balance = -balance
            out.append({
                "account_id": a.account_id,
                "account_name": a.name,
                "type": atype,
                "subtype": str(a.subtype) if a.subtype else "",
                "balance": balance,
                "currency": a.balances.iso_currency_code or "USD",
            })
    return out


def _classify_ticker(ticker: str, plaid_type: str | None, name: str) -> str:
    """Best-guess fava-investor asset_allocation_* category for a security.

    Return one of: Equity_US, Equity_International, Bond_US, Bond_Cash, Other.
    """
    name_l = (name or "").lower()
    t = (plaid_type or "").lower()
    # Cash equivalents
    if "cash" in t or "money market" in name_l:
        return "Bond_Cash"
    # Bond/treasury funds
    bond_words = ("bond", "treasury", "aggregate", "fixed income", "fixed-income")
    if "fixed income" in t or any(w in name_l for w in bond_words):
        if "0-3 month" in name_l or "ultra short" in name_l or "money market" in name_l:
            return "Bond_Cash"
        return "Bond_US"
    # International
    intl_words = ("international", "intl", "emerging", "europe", "asia", "world ex",
                  "global ex", "foreign", "ex-u.s.", "ex us")
    if any(w in name_l for w in intl_words):
        return "Equity_International"
    # Foreign-traded individual stocks (CUSIP starts with 'C' for Canada, etc.)
    # Hard to detect without more info; default to US equity
    return "Equity_US"


def upsert_commodities(securities: dict[str, dict]) -> int:
    """For any ticker in securities not already in commodities.beancount, append a
    commodity directive with auto-classified asset_allocation_* metadata.

    Returns count of new commodity directives added.
    """
    if not COMMODITIES_FILE.exists():
        COMMODITIES_FILE.write_text(
            "; ============================================================\n"
            "; Commodity Declarations\n"
            "; ============================================================\n\n"
        )
    text = COMMODITIES_FILE.read_text()
    declared = set(re.findall(r"^\d{4}-\d{2}-\d{2}\s+commodity\s+(\S+)", text, re.MULTILINE))

    today = date.today().isoformat()
    new_lines = []
    for ticker, info in sorted(securities.items()):
        if ticker in declared:
            continue
        cat = _classify_ticker(ticker, info.get("type"), info.get("name", ""))
        block = [f"\n{today} commodity {ticker}"]
        if info.get("name"):
            block.append(f'  name: "{info["name"]}"')
        if info.get("type"):
            block.append(f'  plaid_type: "{info["type"]}"')
        block.append(f"  asset_allocation_{cat}: 100")
        new_lines.append("\n".join(block))

    if not new_lines:
        return 0
    suffix = "" if text.endswith("\n") else "\n"
    COMMODITIES_FILE.write_text(text + suffix + "\n".join(new_lines) + "\n")
    return len(new_lines)


_PRICE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+price\s+(\S+)\s+(\S+)\s+(\S+)\s*$")
_BALANCE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+balance\s+(\S+)\s+(\S+)\s+(\S+)\s*$")


def write_prices(prices: dict[str, tuple[str, float]]) -> int:
    """Append new price directives to prices.beancount, keeping history.

    A new directive is appended only when no entry exists for that exact
    (ticker, date) pair. Returns the number of new lines added.
    """
    existing_keys: set[tuple[str, str]] = set()
    existing_text = PRICES_FILE.read_text() if PRICES_FILE.exists() else ""
    for line in existing_text.splitlines():
        m = _PRICE_RE.match(line.strip())
        if m:
            existing_keys.add((m.group(2), m.group(1)))

    new_lines = []
    for ticker, (as_of, price) in sorted(prices.items()):
        if (ticker, as_of) in existing_keys:
            continue
        new_lines.append(f"{as_of} price {ticker:<8} {price} USD")

    if not new_lines:
        return 0

    if not existing_text.strip():
        header = (
            "; ============================================================\n"
            "; Price directives (auto-generated from Plaid holdings)\n"
            "; ============================================================\n\n"
        )
        PRICES_FILE.write_text(header + "\n".join(new_lines) + "\n")
    else:
        suffix = "" if existing_text.endswith("\n") else "\n"
        PRICES_FILE.write_text(existing_text + suffix + "\n".join(new_lines) + "\n")

    return len(new_lines)


def add_fallback_prices_for_held() -> int:
    """For any commodity held in the journal that has no price directive,
    append a $0 fallback dated today. Lets fava-investor compute totals even
    for stale/expired positions (e.g. options that expired worthless).
    """
    from beancount.loader import load_file
    from beancount.core.data import Transaction

    entries, _, _ = load_file("ledger/firstbean.beancount")
    held: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for entry in entries:
        if not isinstance(entry, Transaction):
            continue
        for p in entry.postings:
            if p.units is None or p.units.currency == "USD":
                continue
            held[p.units.currency] += p.units.number

    priced: set[str] = set()
    existing_text = PRICES_FILE.read_text() if PRICES_FILE.exists() else ""
    for line in existing_text.splitlines():
        m = _PRICE_RE.match(line.strip())
        if m:
            priced.add(m.group(2))

    today = date.today().isoformat()
    new_lines = []
    for commodity, qty in sorted(held.items()):
        if qty == 0 or commodity in priced:
            continue
        new_lines.append(f"{today} price {commodity:<20} 0.00 USD  ; fallback (no market data)")

    if not new_lines:
        return 0

    suffix = "" if existing_text.endswith("\n") else "\n"
    PRICES_FILE.write_text(existing_text + suffix + "\n".join(new_lines) + "\n")
    return len(new_lines)


def write_balance_assertions(holdings: list[dict], account_balances: list[dict] | None = None) -> int:
    """Append new balance directives to balances.beancount, keeping history.

    Includes both investment positions (per-ticker + cash) and non-investment
    account balances (checking/savings/credit) when account_balances is given.
    A directive is appended only when the value has actually changed from the
    most recent prior assertion. Returns the number of new lines added.
    """
    if not ACCOUNTS_CONFIG.exists():
        return 0
    mapping = yaml.safe_load(ACCOUNTS_CONFIG.read_text()).get("accounts", {}) or {}
    assert_date = (date.today() + timedelta(days=1)).isoformat()

    # Aggregate quantity per (account, currency)
    by_key: dict[tuple[str, str], float] = defaultdict(float)
    investment_account_ids = set()
    for h in holdings:
        ticker = h["ticker"]
        base = mapping.get(h["account_id"])
        if not base:
            continue
        investment_account_ids.add(h["account_id"])
        if ticker == "CUR:USD" or (ticker is None):
            account = f"{base}:Cash"
            currency = "USD"
        elif re.match(r"^[A-Z]{1,8}$", ticker or ""):
            account = f"{base}:{ticker}"
            currency = ticker
        else:
            continue
        by_key[(account, currency)] += h["quantity"]

    # Non-investment account balances (depository/credit). Investment accounts
    # are already covered by holdings (CUR:USD entries) so skip them to avoid
    # double-asserting cash on the same Schwab subaccount.
    for ab in (account_balances or []):
        if ab["account_id"] in investment_account_ids:
            continue
        base = mapping.get(ab["account_id"])
        if not base:
            continue
        # For depository/credit, the mapped account IS the asset/liability
        # account directly (no :Cash subaccount needed).
        by_key[(base, ab["currency"])] += ab["balance"]

    # Read existing balance assertions to find latest per (account, currency)
    latest: dict[tuple[str, str], tuple[str, float]] = {}  # (account, currency) -> (date, qty)
    existing_text = BALANCES_FILE.read_text() if BALANCES_FILE.exists() else ""
    for line in existing_text.splitlines():
        m = _BALANCE_RE.match(line.strip())
        if not m:
            continue
        d, account, qty_str, currency = m.groups()
        try:
            qty = float(qty_str)
        except ValueError:
            continue
        prev = latest.get((account, currency))
        if prev is None or d > prev[0]:
            latest[(account, currency)] = (d, qty)

    # Decide which assertions are new/changed
    new_lines = []
    for (account, currency) in sorted(by_key):
        qty = by_key[(account, currency)]
        prev = latest.get((account, currency))
        if prev is not None and abs(prev[1] - qty) < 0.0001:
            continue  # unchanged from last time
        qty_str = f"{qty:.6f}".rstrip("0").rstrip(".") or "0"
        new_lines.append(f"{assert_date} balance {account:<45} {qty_str:>14} {currency}")

    if not new_lines:
        return 0

    if not existing_text.strip():
        header = (
            "; ============================================================\n"
            "; Balance assertions (auto-generated from Plaid holdings)\n"
            "; ============================================================\n"
            "; Each line asserts an account's inventory at start of that date.\n"
            "; New assertions are added only when the value changes vs. the\n"
            "; previous one for the same account.\n\n"
        )
        BALANCES_FILE.write_text(header + "\n".join(new_lines) + "\n")
    else:
        suffix = "" if existing_text.endswith("\n") else "\n"
        BALANCES_FILE.write_text(existing_text + suffix + "\n".join(new_lines) + "\n")

    return len(new_lines)


def run_bean_check() -> list[str]:
    """Run bean-check and return any error lines."""
    result = subprocess.run(
        ["bean-check", "ledger/firstbean.beancount"],
        capture_output=True, text=True
    )
    output = (result.stderr or result.stdout).strip()
    if not output:
        return []
    return output.split("\n")


def reconcile_positions(holdings: list[dict]) -> list[dict]:
    """Compare Plaid-reported holdings against the beancount ledger.

    Returns a list of {ticker, account, plaid_qty, ledger_qty, diff} entries
    for any mismatch. Cash holdings (CUR:USD) are ignored.
    """
    # Aggregate Plaid holdings by (beancount_account, ticker)
    if not ACCOUNTS_CONFIG.exists():
        return []
    mapping = yaml.safe_load(ACCOUNTS_CONFIG.read_text()).get("accounts", {}) or {}

    plaid_by_key: dict[tuple[str, str], float] = defaultdict(float)
    for h in holdings:
        ticker = h["ticker"]
        if not ticker or ":" in ticker or len(ticker) > 8:
            continue  # skip CUR:USD and option contracts
        base = mapping.get(h["account_id"])
        if not base:
            continue
        ticker_account = f"{base}:{ticker}"
        plaid_by_key[(ticker_account, ticker)] += h["quantity"]

    # Walk the journal to compute beancount's current inventory per (account, ticker)
    from beancount.loader import load_file
    entries, _, _ = load_file("ledger/firstbean.beancount")

    ledger_by_key: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    from beancount.core.data import Transaction
    for entry in entries:
        if not isinstance(entry, Transaction):
            continue
        for p in entry.postings:
            if p.units is None:
                continue
            currency = p.units.currency
            if currency == "USD":
                continue
            key = (p.account, currency)
            ledger_by_key[key] += p.units.number

    # Build diff list
    all_keys = set(plaid_by_key) | set(ledger_by_key)
    diffs = []
    for (account, ticker) in sorted(all_keys):
        plaid_qty = float(plaid_by_key.get((account, ticker), 0))
        ledger_qty = float(ledger_by_key.get((account, ticker), Decimal("0")))
        if abs(plaid_qty - ledger_qty) < 0.0001:
            continue
        diffs.append({
            "ticker": ticker,
            "account": account,
            "plaid_qty": plaid_qty,
            "ledger_qty": ledger_qty,
            "diff": plaid_qty - ledger_qty,
        })
    return diffs
