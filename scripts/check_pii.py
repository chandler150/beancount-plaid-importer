#!/usr/bin/env python3
"""Block personal financial data from being committed to this (public) repo.

Modes:
  check_pii.py --staged          scan what `git commit` is about to record (pre-commit hook)
  check_pii.py --message FILE    scan a commit message (commit-msg hook)
  check_pii.py --range A..B      scan the diff and commit messages of a range (CI)
  check_pii.py --all             scan every tracked file (one-off audit)

What it flags:
  * paths that hold personal data (ledger, documents, raw imports, statements,
    account mappings, bank exports, secrets), even when force-added;
  * Plaid tokens, Plaid-style IDs, card numbers (Luhn-checked), masked
    account numbers ("ending in NNNN", "...NNNN"), SSNs, phone numbers,
    email addresses;
  * dollar amounts in prose (Markdown files and commit messages);
  * any term in the local, gitignored `.pii-denylist` (your name, address,
    account last-4s, ...), one case-insensitive regex per line.

Findings are printed with the match masked, so CI logs stay clean.
To accept a line that is not personal data, put `pii-allow` on it.
To bypass the local hooks entirely: `git commit --no-verify` (CI still runs).
Standard library only.
"""

import argparse
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True).stdout.strip() or ".")
DENYLIST = ROOT / ".pii-denylist"
ALLOW_MARKER = "pii-allow"

# Paths that must never gain content in a commit.
BLOCKED_PATHS = [
    "ledger/*.beancount",
    "documents/*",
    "imports/raw/*",
    "imports/statements/*",
    "importer_state/*",
    "access_tokens/*",
    "config/accounts.yaml",
    "*.csv", "*.ofx", "*.qfx", "*.qbo", "*.pdf",
    ".env", "*.pem",
    ".pii-denylist",
]

EMAIL_ALLOW = re.compile(
    r"(noreply@anthropic\.com|@users\.noreply\.github\.com|@example\.(com|org|net))$", re.I)

PATTERNS = [
    ("plaid-token", re.compile(
        r"\b(access|public|link|processor)-(sandbox|development|production)-[0-9a-f-]{20,}", re.I)),
    # Plaid account/item/transaction IDs: 35-40 base62 chars mixing cases and digits.
    ("plaid-id", re.compile(r"(?<![A-Za-z0-9_\-/.])(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])"
                            r"(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{35,40}(?![A-Za-z0-9_\-/.])")),
    ("secret-assignment", re.compile(
        r"(?i)\b\w*(secret|api_key|apikey|password|token)\w*\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]")),
    ("card-number", re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")),
    ("masked-account", re.compile(
        r"(?i)(ending(\s+in)?|acct\.?|account|card)\s*(#|no\.?|number)?\s*[:\-]?\s*"
        r"(x+|\*+|\.{2,})?\s*\d{4}\b|(?<![\w.])(\.{3}|x{3,}|\*{3,})\d{4}\b")),
    ("ssn", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\d.])(\+?1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
]
# Only in prose: Markdown files and commit messages.
PROSE_PATTERNS = [
    ("dollar-amount", re.compile(r"\$\s?\d[\d,]*\.\d{2}\b")),
]


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def load_denylist() -> list:
    if not DENYLIST.exists():
        return []
    out = []
    for line in DENYLIST.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(("denylist", re.compile(line, re.I)))
    return out


def mask(s: str) -> str:
    return s[:2] + "*" * max(len(s) - 4, 1) + s[-2:] if len(s) > 4 else "*" * len(s)


def scan_line(text: str, prose: bool, extra: list) -> list:
    if ALLOW_MARKER in text:
        return []
    hits = []
    for name, rx in PATTERNS + (PROSE_PATTERNS if prose else []) + extra:
        for m in rx.finditer(text):
            s = m.group(0)
            if name == "card-number":
                digits = re.sub(r"\D", "", s)
                if not (13 <= len(digits) <= 19 and luhn_ok(digits)) or len(set(digits)) < 3:
                    continue
            if name == "email" and EMAIL_ALLOW.search(s):
                continue
            hits.append((name, mask(s.strip())))
    return hits


def blocked(path: str) -> bool:
    if path == ".env.example":
        return False
    return any(fnmatch.fnmatch(path, pat) for pat in BLOCKED_PATHS)


def git(*args) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=ROOT,
                          check=True).stdout


def scan_diff(diff: str, extra: list) -> list:
    """Scan added lines of a unified diff (-U0). Returns (where, rule, masked) tuples."""
    findings, path, lineno = [], None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
            if path and blocked(path):
                findings.append((path, "blocked-path", "this path holds personal data"))
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
            continue
        if line.startswith("+") and path:
            for rule, s in scan_line(line[1:], path.endswith(".md"), extra):
                findings.append((f"{path}:{lineno}", rule, s))
            lineno += 1
    return findings


def scan_message(text: str, where: str, extra: list) -> list:
    findings = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith("#") or line.lower().startswith("co-authored-by:"):
            continue
        for rule, s in scan_line(line, True, extra):
            findings.append((f"{where}:{i}", rule, s))
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true")
    g.add_argument("--message", metavar="FILE")
    g.add_argument("--range", metavar="A..B")
    g.add_argument("--all", action="store_true")
    args = ap.parse_args()
    extra = load_denylist()

    if args.staged:
        findings = scan_diff(git("diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR"), extra)
    elif args.message:
        findings = scan_message(Path(args.message).read_text(), "commit message", extra)
    elif args.range:
        base, head = args.range.split("..", 1)
        head = head.lstrip(".") or "HEAD"
        # Diff from the merge base, so changes that landed on the base branch
        # after the PR branched off are not attributed to the PR.
        fork = git("merge-base", base, head).strip()
        findings = scan_diff(git("diff", "-U0", "--no-color", "--diff-filter=ACMR", fork, head), extra)
        for sha in git("rev-list", f"{base}..{head}").split():
            findings += scan_message(git("log", "-1", "--format=%B", sha), f"commit {sha[:7]} message", extra)
    else:
        # Audit what is committed (HEAD), not the working tree: skip-worktree
        # placeholders (ledger/*, config/accounts.yaml) hold real data locally.
        findings = []
        placeholders = {l[2:] for l in git("ls-files", "-v").splitlines() if l.startswith("S ")}
        for path in git("ls-files").splitlines():
            if blocked(path) and path not in placeholders:
                findings.append((path, "blocked-path", "tracked file in a personal-data path"))
                continue
            raw = subprocess.run(["git", "show", f"HEAD:{path}"], capture_output=True, cwd=ROOT).stdout
            try:
                text = raw.decode()
            except UnicodeDecodeError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                for rule, s in scan_line(line, path.endswith(".md"), extra):
                    findings.append((f"{path}:{i}", rule, s))

    if not findings:
        return 0
    print("Possible personal data found (matches masked):", file=sys.stderr)
    for where, rule, s in findings:
        print(f"  {where}: [{rule}] {s}", file=sys.stderr)
    print(f"\nRemove it, or add '{ALLOW_MARKER}' to a line that is not personal data.\n"
          "Bypass the local hook with `git commit --no-verify` (CI checks PRs anyway).",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
