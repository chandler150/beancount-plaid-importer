"""Plaid Link flow — small Flask app to connect bank accounts.

Access tokens are stored in the OS keyring (GNOME Keyring on Linux,
Keychain on macOS) rather than plaintext files.
"""

import json

import keyring
from flask import Flask, jsonify, render_template_string, request
from plaid.model.country_code import CountryCode
from plaid.model.item_public_token_exchange_request import (
    ItemPublicTokenExchangeRequest,
)
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.products import Products

from .plaid_client import get_plaid_client

SERVICE_NAME = "beancount-plaid-importer"
INDEX_KEY = "_institutions"


def create_link_app() -> Flask:
    """Create a Flask app that serves the Plaid Link UI."""
    app = Flask(__name__)
    client = get_plaid_client()

    @app.route("/")
    def index():
        return render_template_string(DASHBOARD_HTML)

    @app.route("/link")
    def link_page():
        return render_template_string(LINK_HTML)

    @app.route("/api/sync", methods=["POST"])
    def api_sync():
        from .fetcher import sync_all
        results = sync_all()
        summary = []
        for r in results:
            kind = "investments" if r.get("is_investments") else "transactions"
            summary.append({
                "institution": r.get("institution", "?"),
                "kind": kind,
                "added": len(r.get("added", [])),
            })
        return jsonify({"results": summary})

    @app.route("/api/holdings", methods=["POST"])
    def api_holdings():
        from .holdings import (
            fetch_all_holdings, fetch_account_balances, write_prices,
            add_fallback_prices_for_held, upsert_commodities,
            write_balance_assertions, reconcile_positions, run_bean_check,
        )
        data = fetch_all_holdings()
        balances = fetch_account_balances()
        n_comm = upsert_commodities(data.get("securities", {}))
        n_prices = write_prices(data["prices"])
        n_fallback = add_fallback_prices_for_held()
        n_bals = write_balance_assertions(data["holdings"], balances)
        diffs = reconcile_positions(data["holdings"])
        check_errors = run_bean_check()
        return jsonify({
            "commodities_added": n_comm,
            "prices_written": n_prices,
            "fallback_prices_written": n_fallback,
            "balances_written": n_bals,
            "diffs": diffs,
            "bean_check_errors": check_errors[:50],
        })

    @app.route("/api/create_link_token", methods=["POST"])
    def create_link_token():
        # Allow caller to override product set for retirement-only institutions
        # (Voya, Fidelity NetBenefits, etc.) that don't expose transactions.
        mode = (request.json or {}).get("mode") if request.is_json else None
        if mode == "investments":
            kwargs = dict(products=[Products("investments")])
        else:
            kwargs = dict(
                products=[Products("transactions")],
                optional_products=[Products("investments")],
                transactions=LinkTokenTransactions(days_requested=730),
            )
        req = LinkTokenCreateRequest(
            client_name="Beancount Importer",
            country_codes=[CountryCode("US")],
            language="en",
            user=LinkTokenCreateRequestUser(client_user_id="beancount-user"),
            **kwargs,
        )
        response = client.link_token_create(req)
        return jsonify({"link_token": response.link_token})

    @app.route("/api/exchange_token", methods=["POST"])
    def exchange_token():
        public_token = request.json["public_token"]
        institution_name = request.json.get("institution_name", "unknown")

        exchange_req = ItemPublicTokenExchangeRequest(
            public_token=public_token,
        )
        response = client.item_public_token_exchange(exchange_req)

        access_token = response.access_token
        item_id = response.item_id

        # Store token in OS keyring
        safe_name = _safe_key(institution_name)
        token_data = {
            "access_token": access_token,
            "item_id": item_id,
            "institution_name": institution_name,
        }
        keyring.set_password(SERVICE_NAME, safe_name, json.dumps(token_data))

        # Update the institution index
        _add_to_index(safe_name)

        return jsonify({
            "status": "ok",
            "institution": institution_name,
            "item_id": item_id,
        })

    return app


def _safe_key(name: str) -> str:
    """Sanitize an institution name for use as a keyring key."""
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_")


def _add_to_index(institution_key: str) -> None:
    """Add an institution key to the index stored in keyring."""
    institutions = _get_index()
    if institution_key not in institutions:
        institutions.append(institution_key)
        keyring.set_password(SERVICE_NAME, INDEX_KEY, json.dumps(institutions))


def _get_index() -> list[str]:
    """Get the list of stored institution keys from keyring."""
    raw = keyring.get_password(SERVICE_NAME, INDEX_KEY)
    if raw is None:
        return []
    return json.loads(raw)


def get_access_tokens() -> list[dict]:
    """Load all saved access tokens from the OS keyring."""
    tokens = []
    for key in _get_index():
        raw = keyring.get_password(SERVICE_NAME, key)
        if raw is not None:
            tokens.append(json.loads(raw))
    return tokens


LINK_HTML = """\
<!DOCTYPE html>
<html>
<head>
    <title>Beancount — Link Bank Account</title>
    <script src="https://cdn.plaid.com/link/v2/stable/link-initialize.js"></script>
    <style>
        body { font-family: system-ui, sans-serif; max-width: 600px; margin: 80px auto; text-align: center; }
        button { padding: 12px 24px; font-size: 16px; cursor: pointer; border: none;
                 background: #0a85ea; color: white; border-radius: 6px; }
        button:hover { background: #0770c7; }
        #status { margin-top: 24px; color: #555; }
    </style>
</head>
<body>
    <h1>Beancount Importer</h1>
    <p>Connect your bank account via Plaid.</p>
    <button id="link-btn" onclick="startLink()">Connect Bank / Credit Card</button>
    <button id="link-inv-btn" onclick="startLink('investments')" style="margin-left: 8px; background: #555;">Connect 401k / Brokerage</button>
    <div id="status"></div>

    <script>
        async function startLink(mode) {
            const statusEl = document.getElementById('status');
            statusEl.textContent = 'Initializing...';

            const resp = await fetch('/api/create_link_token', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(mode ? { mode } : {}),
            });
            const { link_token } = await resp.json();

            const handler = Plaid.create({
                token: link_token,
                onEvent: (eventName, metadata) => {
                    console.log('[Plaid Link]', eventName, metadata);
                },
                onSuccess: async (public_token, metadata) => {
                    statusEl.textContent = 'Exchanging token...';
                    const exchResp = await fetch('/api/exchange_token', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            public_token: public_token,
                            institution_name: metadata.institution.name,
                        }),
                    });
                    const result = await exchResp.json();
                    statusEl.textContent = '';
                    const strong = document.createElement('strong');
                    strong.textContent = 'Connected: ' + result.institution;
                    statusEl.appendChild(strong);
                    statusEl.appendChild(document.createElement('br'));
                    statusEl.appendChild(document.createTextNode('You can close this window and run '));
                    const code = document.createElement('code');
                    code.textContent = 'bean-import sync';
                    statusEl.appendChild(code);
                    document.getElementById('link-btn').textContent = 'Connect Another Account';
                },
                onExit: (err) => {
                    if (err) statusEl.textContent = 'Error: ' + err.display_message;
                },
            });
            handler.open();
        }
    </script>
</body>
</html>
"""




DASHBOARD_HTML = """\
<!DOCTYPE html>
<html>
<head>
    <title>Beancount Dashboard</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: system-ui, sans-serif; height: 100vh; display: flex; flex-direction: column; }
        nav {
            display: flex; align-items: center; gap: 4px;
            padding: 8px 12px; background: #1d2733; color: #fff;
            border-bottom: 1px solid #0a1018;
        }
        nav h1 { font-size: 16px; font-weight: 600; margin-right: 16px; }
        nav button {
            background: transparent; color: #c8d3e0; border: 1px solid transparent;
            padding: 6px 14px; border-radius: 4px; cursor: pointer; font-size: 14px;
        }
        nav button:hover { background: #2b3a4f; color: #fff; }
        nav button.active { background: #0a85ea; color: #fff; }
        nav .spacer { flex: 1; }
        nav #sync-status { font-size: 13px; color: #8aa2bd; margin-right: 8px; min-width: 0; }
        main { flex: 1; position: relative; }
        iframe {
            position: absolute; inset: 0; width: 100%; height: 100%;
            border: none; background: #fff;
        }
        #sync-pane {
            position: absolute; inset: 0; padding: 24px; overflow: auto;
            background: #f7f9fc; display: none;
        }
        #sync-pane.visible { display: block; }
        #sync-pane h2 { font-size: 18px; margin-bottom: 12px; }
        #sync-pane button {
            padding: 10px 22px; font-size: 15px; cursor: pointer;
            background: #0a85ea; color: #fff; border: none; border-radius: 4px;
        }
        #sync-pane button:disabled { background: #8aa2bd; cursor: wait; }
        #sync-output {
            margin-top: 16px; padding: 12px 16px; background: #fff;
            border: 1px solid #d8e0eb; border-radius: 4px; font-family: ui-monospace, monospace;
            font-size: 13px; white-space: pre-wrap; min-height: 1em;
        }
    </style>
</head>
<body>
    <nav>
        <h1>Beancount</h1>
        <button data-tab="link" class="active">Link</button>
        <button data-tab="sync">Sync</button>
        <button data-tab="reconcile">Reconcile</button>
        <button data-tab="fava">Fava</button>
        <span class="spacer"></span>
        <span id="sync-status"></span>
    </nav>
    <main>
        <iframe id="frame" src="/link"></iframe>
        <div id="sync-pane">
            <h2>Pull data from Plaid</h2>
            <button id="sync-btn" onclick="runSync()">Sync Transactions</button>
            <button id="holdings-btn" onclick="runHoldings()" style="margin-left: 8px; background: #2b9c5b;">Refresh Prices &amp; Holdings</button>
            <div id="sync-output"></div>
        </div>
    </main>
    <script>
        const frame = document.getElementById('frame');
        const syncPane = document.getElementById('sync-pane');
        const syncBtn = document.getElementById('sync-btn');
        const syncOutput = document.getElementById('sync-output');
        const tabUrls = {
            link: '/link',
            reconcile: 'http://localhost:8101/',
            fava: 'http://localhost:5050/',
        };

        function showTab(name) {
            for (const b of document.querySelectorAll('nav button')) {
                b.classList.toggle('active', b.dataset.tab === name);
            }
            if (name === 'sync') {
                frame.style.display = 'none';
                syncPane.classList.add('visible');
            } else {
                syncPane.classList.remove('visible');
                frame.style.display = 'block';
                frame.src = tabUrls[name];
            }
        }

        for (const b of document.querySelectorAll('nav button')) {
            b.addEventListener('click', () => showTab(b.dataset.tab));
        }

        const holdingsBtn = document.getElementById('holdings-btn');

        async function runHoldings() {
            holdingsBtn.disabled = true;
            syncOutput.textContent = 'Fetching holdings...';
            try {
                const resp = await fetch('/api/holdings', { method: 'POST' });
                const data = await resp.json();
                let out = `Added ${data.commodities_added || 0} commodity declarations, ${data.prices_written} prices, ${data.balances_written} balance assertions.\\n\\n`;
                if (!data.diffs.length) {
                    out += '✓ All Plaid positions match the ledger.\\n';
                } else {
                    out += `${data.diffs.length} position discrepancies:\\n\\n`;
                    out += '  Ticker   Account                                  Plaid       Ledger        Diff\\n';
                    for (const d of data.diffs) {
                        out += `  ${d.ticker.padEnd(8)} ${d.account.padEnd(40)} ${d.plaid_qty.toFixed(4).padStart(10)} ${d.ledger_qty.toFixed(4).padStart(12)} ${(d.diff>=0?'+':'')}${d.diff.toFixed(4).padStart(10)}\\n`;
                    }
                }
                if (data.bean_check_errors && data.bean_check_errors.length) {
                    out += `\\nbean-check issues (first ${data.bean_check_errors.length} line(s)):\\n`;
                    out += data.bean_check_errors.join('\\n');
                } else {
                    out += '\\nbean-check is clean.';
                }
                syncOutput.textContent = out;
            } catch (e) {
                syncOutput.textContent = 'Error: ' + e.message;
            } finally {
                holdingsBtn.disabled = false;
            }
        }

        async function runSync() {
            syncBtn.disabled = true;
            syncOutput.textContent = 'Syncing...';
            try {
                const resp = await fetch('/api/sync', { method: 'POST' });
                const { results } = await resp.json();
                if (!results.length) {
                    syncOutput.textContent = 'No linked institutions yet. Use the Link tab.';
                } else {
                    syncOutput.textContent = results
                        .map(r => `  ${r.institution} (${r.kind}): ${r.added} new`)
                        .join('\\n')
                        + '\\n\\nDone — switch to Reconcile to review.';
                }
            } catch (e) {
                syncOutput.textContent = 'Error: ' + e.message;
            } finally {
                syncBtn.disabled = false;
            }
        }
    </script>
</body>
</html>
"""
