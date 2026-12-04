"""Plaid Source plugin for beancount-import.

Provides pending Plaid transactions to beancount-import's reconciliation
engine, which handles matching, classification, and the review UI.
"""

import collections
import json
import re
from datetime import date
from html import escape as html_escape
from pathlib import Path
from typing import Optional

import yaml
from beancount.core.amount import Amount
from beancount.core.data import Cost, Transaction, new_metadata
from beancount.core.number import D, MISSING
from beancount_import.source import AssociatedData, ImportResult, SourceResults, Source

from .classifier import example_features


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

        Pulls features from the cleared posting's metadata first (where Plaid
        info now lives), falling back to transaction-level metadata for
        backward compatibility with older entries.

        Useful patterns: plaid_name=... -> Expenses:..., or for investments,
        plaid_subtype=interest -> Income:Interest:Schwab.
        """
        plaid_meta = dict()
        # Find the cleared (Plaid-anchored) posting on the same transaction.
        # That's where the Plaid metadata lives in the new format.
        cleared_posting = None
        cleared_posting_meta = {}
        for p in transaction.postings:
            pm = getattr(p, "meta", None) or {}
            if "plaid_id" in pm:
                cleared_posting = p
                cleared_posting_meta = pm
                break

        # Try posting-level first, then transaction-level (legacy)
        for source_meta in (cleared_posting_meta, transaction.meta or {}):
            for key in ("plaid_name", "plaid_merchant", "plaid_category",
                        "plaid_type", "plaid_subtype", "ticker"):
                if key in source_meta and key not in plaid_meta:
                    plaid_meta[key] = source_meta[key]

        # Normalized description, payee and amount (see importer/classifier.py).
        # Older statement imports have no plaid_name; their narration is used.
        result = example_features(transaction, cleared_posting or posting, plaid_meta)
        if not result:
            return result

        # Include the cleared posting's account as a feature so the classifier
        # can learn account-specific routing (e.g. dividends in Brokerage cash
        # → Income:Schwab:Brokerage; dividends in RothIRA cash → :RothIRA).
        if cleared_posting is not None:
            result["cleared_account"] = cleared_posting.account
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
        # Declare which accounts we're authoritative for. Include base accounts
        # AND `:Cash` subaccounts so the classifier can train on cash-side
        # transactions (dividends, interest, fees). Per-ticker subaccounts are
        # intentionally NOT registered — every buy/sell would contribute a
        # cleared→cleared training pair that biases the classifier toward
        # predicting Cash for unrelated transactions.
        base_accounts = set(self.account_mapping.values())
        for beancount_account in base_accounts:
            results.add_account(beancount_account)
            results.add_account(f"{beancount_account}:Cash")

        # Collect plaid_ids already in the journal so we don't re-offer them.
        already_imported: set[str] = set()
        for entry in journal.all_entries:
            if not isinstance(entry, Transaction):
                continue
            txn_id = entry.meta.get("plaid_id") if entry.meta else None
            if txn_id:
                already_imported.add(txn_id)
            for p in entry.postings:
                pid = p.meta.get("plaid_id") if p.meta else None
                if pid:
                    already_imported.add(pid)

        # Load pending transactions from raw JSON files
        pending_txns = self._load_pending_transactions()

        for txn in pending_txns:
            if txn.pending:
                continue  # Skip pending (unconfirmed) transactions
            if txn.plaid_id in already_imported:
                continue  # Already in the journal

            raw = self._raw_by_plaid_id.get(txn.plaid_id, {})
            if raw.get("investment_transaction_id"):
                result = self._make_investment_import_result(txn, raw)
            else:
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

        for raw_file in sorted(self.data_dir.glob("**/*.json")):
            try:
                data = json.loads(raw_file.read_text())
            except (json.JSONDecodeError, OSError):
                continue

            is_investments = data.get("kind") == "investments"
            securities_by_id = {
                s["security_id"]: s for s in data.get("securities", [])
            } if is_investments else {}
            for t in data.get("added", []):
                if is_investments:
                    plaid_id = t["investment_transaction_id"]
                    sec = securities_by_id.get(t.get("security_id")) or {}
                    ticker = sec.get("ticker_symbol")
                    # Prepend ticker to the name so it shows in the reconcile UI
                    base_name = t.get("name", "")
                    display_name = f"[{ticker}] {base_name}" if ticker else base_name
                    # Stash a normalized dict so get_associated_data can render it
                    self._raw_by_plaid_id[plaid_id] = {
                        **t,
                        "transaction_id": plaid_id,
                        "merchant_name": ticker,
                        "name": display_name,
                        "pending": False,
                        "ticker_symbol": ticker,
                        "security": sec,
                        "personal_finance_category": {
                            "primary": (t.get("type") or "").upper(),
                            "detailed": (t.get("subtype") or "").upper(),
                        },
                    }
                    txns.append(
                        PlaidTransaction(
                            plaid_id=plaid_id,
                            account_id=t["account_id"],
                            date=date.fromisoformat(t["date"]),
                            amount=t["amount"],
                            currency=t.get("iso_currency_code", "USD") or "USD",
                            name=display_name,
                            merchant_name=ticker,
                            pending=False,
                            plaid_category_primary=(t.get("type") or "").upper(),
                            plaid_category_detailed=(t.get("subtype") or "").upper(),
                        )
                    )
                else:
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
        # Within a single date, position-reducing activity (sells AND option
        # expirations) must come after buys so the cost lot exists before it's
        # reduced — otherwise a `{}` reduction has no lot to match (booking
        # errors). Expirations are type "transfer", not "sell", so check the
        # name too. Stable sort preserves file order for everything else.
        def _reduces_position(x: "PlaidTransaction") -> int:
            if x.plaid_category_primary == "SELL":
                return 1
            if "OPTIONEXPIRATION" in (x.name or "").upper():
                return 1
            return 0

        txns.sort(key=lambda x: (x.date, _reduces_position(x)))
        return txns

    def _make_import_result(self, txn: PlaidTransaction) -> Optional[ImportResult]:
        """Convert a PlaidTransaction into a beancount-import ImportResult."""
        bank_account = self.account_mapping.get(txn.account_id)
        if bank_account is None:
            # Unmapped account — skip, or use a fallback
            bank_account = "Assets:Bank:Unknown"

        # Prefer high-confidence Plaid counterparty, then merchant_name, then raw name
        raw = self._raw_by_plaid_id.get(txn.plaid_id, {})
        counterparties = raw.get("counterparties") or []
        high_conf = [
            c for c in counterparties
            if c.get("confidence_level") in ("VERY_HIGH", "HIGH")
        ]
        if high_conf:
            payee = high_conf[0]["name"]
        else:
            payee = txn.merchant_name or txn.name or "Unknown"

        narration = txn.name or ""
        # Strip embedded quotes (Plaid sometimes wraps tokens in escaped quotes)
        payee = payee.replace('"', "")
        narration = narration.replace('"', "")
        # Drop narration when it duplicates payee
        if narration == payee:
            narration = ""

        # Transaction-level meta intentionally minimal — Plaid-specific keys live on the
        # cleared posting so transaction merging (e.g. transfer pairs) isn't blocked by
        # conflicting transaction metadata.
        meta = new_metadata("<plaid>", 0)
        meta["filename"] = "<plaid>"
        meta["lineno"] = 0

        # Plaid: positive = money leaving account (expense)
        #        negative = money entering account (income)
        amount_val = D(str(txn.amount))
        currency = txn.currency

        bank_meta: dict = {"plaid_id": txn.plaid_id}
        if txn.name:
            bank_meta["plaid_name"] = txn.name
        if txn.merchant_name:
            bank_meta["plaid_merchant"] = txn.merchant_name
        if txn.plaid_category_primary:
            bank_meta["plaid_category"] = txn.plaid_category_primary

        # Use Expenses:FIXME for both directions — beancount-import's UI only
        # recognizes this exact account as the editable placeholder.
        if txn.amount > 0:
            postings = [
                self._make_posting("Expenses:FIXME", Amount(amount_val, currency), meta=None),
                self._make_posting(bank_account, Amount(-amount_val, currency), meta=bank_meta),
            ]
        else:
            postings = [
                self._make_posting(bank_account, Amount(-amount_val, currency), meta=bank_meta),
                self._make_posting("Expenses:FIXME", Amount(amount_val, currency), meta=None),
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

    def _make_investment_import_result(self, txn: PlaidTransaction, raw: dict) -> Optional[ImportResult]:
        """Build a Transaction for an investment activity (buy, sell, dividend, etc).

        For buy/sell, generates per-ticker subaccount postings with cost basis.
        For cash activities (dividend/interest/fee/transfer), generates a cash
        posting plus an Expenses:FIXME placeholder for reconcile.
        """
        from beancount.core.data import CostSpec

        base = self.account_mapping.get(txn.account_id)
        if base is None:
            return None  # Unmapped — skip

        cash_account = f"{base}:Cash"
        ticker = raw.get("ticker_symbol")
        qty = raw.get("quantity")
        price = raw.get("price")
        amount = raw.get("amount")
        currency = txn.currency
        txn_type = (raw.get("type") or "").lower()

        # Transaction-level meta minimal so transaction merging isn't blocked.
        # Plaid-specific keys go on the cleared posting below.
        meta = new_metadata("<plaid>", 0)
        meta["filename"] = "<plaid>"
        meta["lineno"] = 0

        cleared_meta: dict = {"plaid_id": txn.plaid_id}
        if raw.get("name"):
            cleared_meta["plaid_name"] = raw["name"]
        if ticker:
            cleared_meta["ticker"] = ticker
        cleared_meta["plaid_type"] = txn_type
        cleared_meta["plaid_subtype"] = (raw.get("subtype") or "").lower()

        amount_d = D(str(amount)) if amount is not None else D("0")
        # Plaid reports commissions/fees separately. `amount` already includes
        # them (buy: cash = security cost + fees; sell: proceeds = gross - fees),
        # so we break the fee out to its own leg and keep cost basis fee-free.
        fee_d = D(str(raw["fees"])) if raw.get("fees") else D("0")
        # Fee account follows the institution (2nd segment of the mapped base
        # account), e.g. Assets:Schwab:RothIRA -> Expenses:Financial:Schwab:Fees.
        _institution = base.split(":")[1] if base.count(":") >= 1 else "Investments"
        fee_account = f"Expenses:Financial:{_institution}:Fees"

        def _fee_posting():
            return self._make_posting(
                fee_account, Amount(fee_d, currency), meta=cleared_meta
            )

        # Detect option contracts: ticker like AAPL240614C00220000 (root + YYMMDD + C/P + strike)
        is_option = bool(ticker and re.match(r"^[A-Z]+\d{6}[CP]\d+$", ticker))
        cap_gains = (
            "Income:Capital-Gains:Schwab:Options" if is_option
            else "Income:Capital-Gains:Schwab"
        )

        postings: list = []
        if txn_type == "buy" and ticker and qty:
            ticker_account = f"{base}:{ticker}"
            qty_d = D(str(qty))
            if is_option:
                # Use total-cost lot syntax {# total USD, date} so the contract
                # multiplier (100 shares per contract) is captured implicitly.
                # Cost basis excludes fees (booked to their own leg below).
                postings = [
                    self._make_posting(
                        ticker_account,
                        Amount(qty_d, ticker),
                        cost=CostSpec(MISSING, amount_d - fee_d, currency, txn.date, None, False),
                        meta=cleared_meta,
                    ),
                    self._make_posting(
                        cash_account,
                        Amount(-amount_d, currency),
                        meta=cleared_meta,
                    ),
                ]
            else:
                # Per-share basis excludes fees; derive from net cost when price absent.
                net_d = amount_d - fee_d
                price_d = D(str(price)) if price else (net_d / qty_d if qty_d else D("0"))
                postings = [
                    self._make_posting(
                        ticker_account,
                        Amount(qty_d, ticker),
                        cost=Cost(price_d, currency, txn.date, None),
                        meta=cleared_meta,
                    ),
                    self._make_posting(
                        cash_account,
                        Amount(-amount_d, currency),
                        meta=cleared_meta,
                    ),
                ]
            if fee_d:
                postings.append(_fee_posting())
        elif txn_type == "sell" and ticker and qty:
            ticker_account = f"{base}:{ticker}"
            qty_d = D(str(qty))
            sell_qty = -abs(qty_d)
            # For options: per-unit sale price = total proceeds / contracts so the
            # @ price is per-contract, matching the per-contract cost basis.
            if is_option:
                sale_per_unit = abs(amount_d) / abs(qty_d) if qty_d else None
            else:
                sale_per_unit = D(str(price)) if price else None
            postings = [
                self._make_posting(
                    ticker_account,
                    Amount(sell_qty, ticker),
                    cost=CostSpec(None, None, currency, None, None, None),
                    price=Amount(sale_per_unit, currency) if sale_per_unit else None,
                    meta=cleared_meta,
                ),
                self._make_posting(
                    cash_account,
                    Amount(-amount_d, currency),
                    meta=cleared_meta,
                ),
                # Auto-balance into capital gains (rename to short/long-term as needed)
                self._make_posting(cap_gains, None, meta=None),
            ]
            if fee_d:
                # Insert the fee before the free cap-gains leg so it stays last.
                postings.insert(-1, _fee_posting())
        elif (
            txn_type == "transfer" and is_option and qty
            and abs(amount_d) < D("0.01")
        ):
            # OPTIONEXPIRATION — close the position with no cash movement;
            # cost basis becomes a realized loss against capital gains.
            ticker_account = f"{base}:{ticker}"
            qty_d = D(str(qty))
            postings = [
                self._make_posting(
                    ticker_account,
                    Amount(-abs(qty_d), ticker),
                    cost=CostSpec(None, None, currency, None, None, None),
                    price=Amount(D("0"), currency),
                    meta=cleared_meta,
                ),
                self._make_posting(cap_gains, None, meta=None),
            ]
        else:
            # Cash activity: dividend, interest, fee, transfer, etc.
            # Plaid: positive amount = money leaving cash; negative = money entering.
            name_upper = (raw.get("name") or "").upper()
            is_futures_sweep = "SWEEP" in name_upper and "FUTURES" in name_upper
            other_account = (
                "Assets:Schwab:Futures" if is_futures_sweep else "Expenses:FIXME"
            )
            other_meta = cleared_meta if is_futures_sweep else None
            postings = [
                self._make_posting(
                    cash_account,
                    Amount(-amount_d, currency),
                    meta=cleared_meta,
                ),
                self._make_posting(
                    other_account, Amount(amount_d, currency), meta=other_meta
                ),
            ]

        payee = ticker or "Schwab"
        narration = raw.get("name", "") or ""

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

    def _make_posting(self, account, amount, cost=None, price=None, meta=None):
        """Create a beancount Posting.

        An elided amount must be the MISSING sentinel, not None: beancount-import's
        matcher guards with `units is not MISSING` and does `-units`, so a None
        here crashes reconcile (TypeError on -None) when matching this posting.
        """
        from beancount.core.data import Posting

        return Posting(
            account=account,
            units=MISSING if amount is None else amount,
            cost=cost,
            price=price,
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
