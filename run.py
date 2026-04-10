#!/usr/bin/env python3
"""Launch beancount-import reconciliation UI with Plaid source.

Usage:
    python run.py
    # or via CLI:
    bean-import reconcile
"""

import json
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def run():
    project_dir = Path(__file__).parent
    os.chdir(project_dir)

    from beancount_import.webserver import main as webserver_main

    data_sources = json.dumps([{
        "module": "importer.plaid_source",
        "accounts_config": str(project_dir / "config" / "accounts.yaml"),
        "data_dir": str(project_dir / "imports" / "raw"),
    }])

    webserver_main(
        argv=[
            f"--journal_input={project_dir / 'ledger' / 'firstbean.beancount'}",
            f"--ignored_journal={project_dir / 'ledger' / 'ignored.beancount'}",
            f"--default_output={project_dir / 'ledger' / 'transactions.beancount'}",
            f"--data_sources={data_sources}",
            "--port=8101",
        ],
    )


if __name__ == "__main__":
    run()
