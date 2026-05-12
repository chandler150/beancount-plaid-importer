"""CLI entry point for the Beancount Plaid importer."""

import subprocess
import sys

import click


@click.group()
def cli():
    """Beancount Plaid Importer — manage bank connections and sync transactions."""
    pass


@cli.command()
@click.option("--port", default=5123, help="Port for the Plaid Link server.")
@click.option("--debug", is_flag=True, help="Enable Flask debug mode (auto-reload + tracebacks in browser).")
def link(port: int, debug: bool):
    """Open Plaid Link to connect a bank account."""
    from .link import create_link_app

    app = create_link_app()
    click.echo(f"Starting Plaid Link server on http://localhost:{port}")
    click.echo("Open that URL in your browser to connect a bank account.")
    click.echo("Press Ctrl+C when done.")
    app.run(host="127.0.0.1", port=port, debug=debug)


@cli.command()
@click.option("--port", default=5123, help="Dashboard port (Plaid Link + nav).")
def dashboard(port: int):
    """Launch a single-page dashboard with Link, Sync, Reconcile, and Fava tabs.

    Spawns Fava on :5000 and beancount-import reconcile on :8101 as
    subprocesses, then serves the dashboard at the given port.
    """
    import atexit
    import signal as _signal
    from pathlib import Path
    from .link import create_link_app

    project_dir = Path(__file__).parent.parent
    ledger = project_dir / "ledger" / "firstbean.beancount"

    procs = []

    def _spawn(name, args):
        click.echo(f"Starting {name}...")
        return subprocess.Popen(args, cwd=str(project_dir))

    procs.append(_spawn("Fava (port 5050)", [
        sys.executable, "-m", "fava.cli", str(ledger), "--port", "5050",
    ]))
    procs.append(_spawn("Reconcile (port 8101)", [
        sys.executable, "-m", "importer.cli", "reconcile", "--port", "8101",
    ]))

    def _cleanup():
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    atexit.register(_cleanup)
    _signal.signal(_signal.SIGINT, lambda *a: (_cleanup(), sys.exit(0)))
    _signal.signal(_signal.SIGTERM, lambda *a: (_cleanup(), sys.exit(0)))

    click.echo(f"\nDashboard ready at http://localhost:{port}")
    click.echo("Tabs: Link, Sync, Reconcile, Fava — Ctrl+C to stop everything.\n")

    app = create_link_app()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)


@cli.command()
def holdings():
    """Refresh prices.beancount + balances.beancount from Plaid; report mismatches."""
    from .holdings import (
        fetch_all_holdings, fetch_account_balances, write_prices,
        add_fallback_prices_for_held, upsert_commodities,
        write_balance_assertions, reconcile_positions, run_bean_check,
    )

    click.echo("Fetching holdings + balances from linked institutions...")
    data = fetch_all_holdings()
    balances = fetch_account_balances()

    n_comm = upsert_commodities(data.get("securities", {}))
    if n_comm:
        click.echo(f"Added {n_comm} new commodity declarations (review classifications in commodities.beancount).")

    n_prices = write_prices(data["prices"])
    n_fallback = add_fallback_prices_for_held()
    click.echo(f"Wrote {n_prices} new price directives ({n_fallback} fallback $0).")

    n_bals = write_balance_assertions(data["holdings"], balances)
    click.echo(f"Wrote {n_bals} new balance assertions across {len(balances)} accounts.")

    diffs = reconcile_positions(data["holdings"])
    if diffs:
        click.echo(f"\n{len(diffs)} position discrepancies vs ledger:")
        click.echo(f"  {'Ticker':<8} {'Account':<40} {'Plaid':>12} {'Ledger':>12} {'Diff':>12}")
        for d in diffs:
            click.echo(f"  {d['ticker']:<8} {d['account']:<40} {d['plaid_qty']:>12.4f} {d['ledger_qty']:>12.4f} {d['diff']:>+12.4f}")
    else:
        click.echo("All positions match the ledger.")

    errors = run_bean_check()
    if errors:
        click.echo(f"\nbean-check reports {len(errors)} line(s) of issues — first 10:")
        for line in errors[:10]:
            click.echo(f"  {line}")
    else:
        click.echo("\nbean-check is clean.")


@cli.command()
def sync():
    """Pull new transactions from all linked banks into imports/raw/.

    Saves raw JSON for reconcile to consume. Does not write to the ledger
    directly — run `bean-import reconcile` to categorize and import.
    """
    from .fetcher import sync_all
    from .link import get_access_tokens

    tokens = get_access_tokens()
    if not tokens:
        click.echo("No linked bank accounts found. Run `bean-import link` first.")
        sys.exit(1)

    click.echo(f"Syncing {len(tokens)} institution(s)...")
    results = sync_all()

    for r in results:
        kind = "investments" if r.get("is_investments") else "transactions"
        added = len(r.get("added", []))
        click.echo(f"  {r['institution']} ({kind}): {added} new")

    click.echo("\nRun `bean-import reconcile` to review and import.")


@cli.command()
def categorize():
    """Interactively review and categorize #needs-review transactions."""
    import readline
    from pathlib import Path

    txn_file = Path("ledger/transactions.beancount")
    content = txn_file.read_text()

    if "#needs-review" not in content:
        click.echo("No transactions need review. All categorized!")
        return

    # Load account names for tab completion
    accounts = _load_account_names()
    if accounts:
        completer = _AccountCompleter(accounts)
        readline.set_completer(completer.complete)
        readline.set_completer_delims("")
        readline.parse_and_bind("tab: complete")

    lines = content.split("\n")
    review_indices = [
        i for i, line in enumerate(lines) if "#needs-review" in line
    ]

    click.echo(f"Found {len(review_indices)} transaction(s) needing review.")
    click.echo("Tab completion is available for account names.\n")

    for idx in review_indices:
        # Show the transaction (header + next few lines)
        txn_lines = []
        txn_lines.append(lines[idx])
        j = idx + 1
        while j < len(lines) and (lines[j].startswith("  ") or not lines[j].strip()):
            if lines[j].strip():
                txn_lines.append(lines[j])
            j += 1

        click.echo("─" * 60)
        for line in txn_lines:
            click.echo(line)
        click.echo()

        try:
            new_account = input("Enter account (or 's' to skip, 'q' to quit) [s]: ").strip()
        except EOFError:
            break

        if not new_account or new_account == "s":
            continue
        if new_account == "q":
            break

        # Replace Expenses:Uncategorized with the new account and remove tag
        for k in range(idx, j):
            lines[k] = lines[k].replace("Expenses:Uncategorized", new_account)
        lines[idx] = lines[idx].replace(" #needs-review", "")

    txn_file.write_text("\n".join(lines))
    click.echo("\nUpdated transactions.beancount.")


@cli.command()
@click.option("--port", default=8101, help="Port for the reconciliation UI.")
def reconcile(port: int):
    """Launch beancount-import web UI for transaction reconciliation.

    This opens a browser-based interface where you can review imported
    transactions, match them against existing entries, and categorize
    them. The classifier learns from your decisions over time.

    Run `bean-import sync` first to pull fresh data from Plaid.
    """
    from .link import get_access_tokens

    tokens = get_access_tokens()
    if not tokens:
        click.echo("No linked bank accounts found. Run `bean-import link` first.")
        sys.exit(1)

    click.echo(f"Starting beancount-import reconciliation UI on port {port}...")
    click.echo("Run `bean-import sync` first if you haven't already.")

    import json
    from datetime import date as date_cls
    from pathlib import Path
    from dotenv import load_dotenv

    load_dotenv()
    project_dir = Path(__file__).parent.parent

    # Patch beancount-import to date all auto-generated `open` directives at
    # 2000-01-01 instead of the transaction date. Otherwise confirming a recent
    # transaction first would block earlier ones with the same account.
    import beancount_import.reconcile as bi_reconcile
    from beancount.core.data import Open

    def _stage_missing_accounts_early(stage, entry_file_selector, account_map=None):
        for account, _txn_date, currencies in stage.get_missing_accounts(
                account_map=account_map):
            open_entry = Open(
                date=date_cls(2000, 1, 1),
                account=account,
                currencies=sorted(list(currencies)),
                meta=None,
                booking=None,
            )
            stage.add_entry(open_entry, entry_file_selector(open_entry))

    bi_reconcile.stage_missing_accounts = _stage_missing_accounts_early

    # Patch beancount-import's static handler to inject custom keybindings:
    #   'l' → triggers Link (forwards to existing '^' shortcut)
    #   't' → triggers Tag  (forwards to existing '#' shortcut, overriding Retrain)
    # Listens in capture phase so it fires before beancount-import's own handler.
    import beancount_import.webserver as bi_webserver
    import pkg_resources
    _original_static_get = bi_webserver.StaticHandler.get

    KEYBIND_SCRIPT = b"""
<script>
(function () {
  function isTyping(el) {
    if (!el) return false;
    var tag = (el.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'BUTTON' || el.isContentEditable;
  }
  window.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (isTyping(e.target)) return;
    var remap = null;
    if (e.key === 'l') remap = '^';
    else if (e.key === 't') remap = '#';
    if (!remap) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    var ev = new KeyboardEvent('keydown', { key: remap, bubbles: true, cancelable: true });
    window.dispatchEvent(ev);
  }, true);
})();
</script>
"""

    def _patched_static_get(self, name):
        if name == '' or name == 'index.html':
            self.set_header('Content-Type', 'text/html')
            contents = pkg_resources.resource_string('beancount_import', 'frontend_dist/index.html')
            contents = contents.replace(b'</body>', KEYBIND_SCRIPT + b'</body>')
            self.write(contents)
            return
        return _original_static_get(self, name)

    bi_webserver.StaticHandler.get = _patched_static_get

    from beancount_import.webserver import main as webserver_main

    data_sources = json.dumps([{
        "module": "importer.plaid_source",
        "accounts_config": str(project_dir / "config" / "accounts.yaml"),
        "data_dir": str(project_dir / "imports" / "raw"),
    }])

    details_dir = project_dir / "imports" / "raw" / "details"
    try:
        webserver_main(
            argv=[
                f"--journal_input={project_dir / 'ledger' / 'firstbean.beancount'}",
                f"--ignored_journal={project_dir / 'ledger' / 'ignored.beancount'}",
                f"--default_output={project_dir / 'ledger' / 'transactions.beancount'}",
                f"--data_sources={data_sources}",
                f"--port={port}",
            ],
        )
    finally:
        import shutil
        if details_dir.exists():
            shutil.rmtree(details_dir)
            click.echo("Cleaned up source data cache.")


@cli.command()
def rebuild():
    """Rebuild transactions.beancount from local raw JSON files.

    Reads all files under imports/raw/, deduplicates by transaction ID,
    and rewrites the ledger with correct account names from accounts.yaml.
    Run this after updating account mappings or to recover the ledger file.
    """
    from .formatter import Formatter

    click.echo("Rebuilding transactions.beancount from raw JSON files...")
    formatter = Formatter()
    summary = formatter.rebuild_from_raw()
    click.echo(f"Done. {summary['total']} transactions written, {summary['needs_review']} need review.")


@cli.command()
def check():
    """Run bean-check on the ledger."""
    result = subprocess.run(
        ["bean-check", "ledger/firstbean.beancount"],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        click.echo("Ledger is clean — no errors.")
    else:
        click.echo("Errors found:")
        click.echo(result.stderr or result.stdout)
        sys.exit(1)


@cli.command()
def accounts():
    """List linked Plaid accounts and their mappings."""
    import yaml
    from pathlib import Path
    from plaid.model.accounts_get_request import AccountsGetRequest
    from .link import get_access_tokens
    from .plaid_client import get_plaid_client

    tokens = get_access_tokens()
    if not tokens:
        click.echo("No linked accounts. Run `bean-import link` first.")
        return

    config_path = Path("config/accounts.yaml")
    account_map = {}
    if config_path.exists():
        data = yaml.safe_load(config_path.read_text())
        account_map = data.get("accounts", {}) or {}

    client = get_plaid_client()

    for t in tokens:
        click.echo(f"\n{t['institution_name']}")
        try:
            resp = client.accounts_get(AccountsGetRequest(access_token=t["access_token"]))
            for acct in resp.accounts:
                acct_id = acct.account_id
                mapped = account_map.get(acct_id, "(not mapped)")
                mask = f"...{acct.mask}" if acct.mask else ""
                click.echo(f"  {acct.name} {mask} [{acct.type.value}/{acct.subtype.value}]")
                click.echo(f"    account_id: {acct_id}")
                click.echo(f"    beancount:  {mapped}")
        except Exception as e:
            click.echo(f"  Error fetching accounts: {e}")


def _load_account_names() -> list[str]:
    """Parse account names from accounts.beancount for tab completion."""
    import re
    from pathlib import Path

    accounts_file = Path("ledger/accounts.beancount")
    if not accounts_file.exists():
        return []
    accounts = []
    for line in accounts_file.read_text().splitlines():
        m = re.match(r"\d{4}-\d{2}-\d{2}\s+open\s+(\S+)", line)
        if m:
            accounts.append(m.group(1))
    return sorted(accounts)


class _AccountCompleter:
    """Readline tab completer for beancount account names."""

    def __init__(self, accounts: list[str]):
        self.accounts = accounts
        self.matches: list[str] = []

    def complete(self, text: str, state: int) -> str | None:
        if state == 0:
            self.matches = [a for a in self.accounts if a.lower().startswith(text.lower())]
        if state < len(self.matches):
            return self.matches[state]
        return None

if __name__ == "__main__":
    cli()
