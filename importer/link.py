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
        return render_template_string(LINK_HTML)

    @app.route("/api/create_link_token", methods=["POST"])
    def create_link_token():
        req = LinkTokenCreateRequest(
            products=[Products("transactions")],
            client_name="Beancount Importer",
            country_codes=[CountryCode("US")],
            language="en",
            user=LinkTokenCreateRequestUser(client_user_id="beancount-user"),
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
    <button id="link-btn" onclick="startLink()">Connect Bank Account</button>
    <div id="status"></div>

    <script>
        async function startLink() {
            const statusEl = document.getElementById('status');
            statusEl.textContent = 'Initializing...';

            const resp = await fetch('/api/create_link_token', { method: 'POST' });
            const { link_token } = await resp.json();

            const handler = Plaid.create({
                token: link_token,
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
