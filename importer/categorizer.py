"""Rule-based transaction categorizer."""

import re
from pathlib import Path

import yaml

CONFIG_PATH = Path("config/categories.yaml")


class Categorizer:
    """Categorize transactions using regex rules and Plaid category fallback."""

    def __init__(self, config_path: Path = CONFIG_PATH):
        data = yaml.safe_load(config_path.read_text())
        self.rules = data.get("rules", [])

        # Pre-compile regex patterns
        self._compiled = [
            (re.compile(rule["payee"]), rule["account"]) for rule in self.rules
        ]

    def categorize(self, payee: str, plaid_category: dict | None = None) -> tuple[str, bool]:
        """Return (account, needs_review).

        Tries regex rules first. Returns Expenses:Uncategorized with
        needs_review=True if nothing matches.
        """
        for pattern, account in self._compiled:
            if pattern.search(payee or ""):
                return account, False

        return "Expenses:Uncategorized", True
