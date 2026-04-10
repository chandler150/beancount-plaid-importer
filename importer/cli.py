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
def link(port: int):
    """Open Plaid Link to connect a bank account."""
    from .link import create_link_app

    app = create_link_app()
    click.echo(f"Starting Plaid Link server on http://localhost:{port}")
    click.echo("Open that URL in your browser to connect a bank account.")
    click.echo("Press Ctrl+C when done.")
    app.run(host="127.0.0.1", port=port, debug=False)


@cli.command()
def sync():
    """Pull new transactions from all linked banks and write to the ledger."""
    from .fetcher import sync_all
    from .formatter import Formatter
    from .link import get_access_tokens

    tokens = get_access_tokens()
    if not tokens:
        click.echo("No linked bank accounts found. Run `bean-import link` first.")
        sys.exit(1)

    click.echo(f"Syncing {len(tokens)} institution(s)...")
    results = sync_all()

    formatter = Formatter()
    summary = formatter.process_sync_results(results)

    click.echo(f"Added:        {summary['added']} transactions")
    click.echo(f"Skipped:      {summary['skipped']} (duplicates/pending)")
    click.echo(f"Needs review: {summary['needs_review']} (tagged #needs-review)")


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
    from pathlib import Path
    from dotenv import load_dotenv

    load_dotenv()
    project_dir = Path(__file__).parent.parent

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
    from .link import get_access_tokens
    from .formatter import Formatter

    tokens = get_access_tokens()
    if not tokens:
        click.echo("No linked accounts. Run `bean-import link` first.")
        return

    formatter = Formatter()
    click.echo("Linked institutions:")
    for t in tokens:
        click.echo(f"  - {t['institution_name']} (item: {t['item_id'][:12]}...)")

    click.echo("\nAccount mappings (config/accounts.yaml):")
    if formatter.account_map:
        for plaid_id, bc_account in formatter.account_map.items():
            click.echo(f"  {plaid_id} -> {bc_account}")
    else:
        click.echo("  (none configured — add mappings to config/accounts.yaml)")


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
