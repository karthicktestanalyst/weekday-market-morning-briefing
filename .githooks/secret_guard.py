#!/usr/bin/env python3
"""
Local Push & Commit Protection Secret Guard.
Scans staged files (pre-commit) or outgoing commits/diff (pre-push) for Telegram tokens,
Telegram supergroup IDs, GitHub PATs, private keys, AWS keys, forbidden secret files,
and live environment credential literals. Exits non-zero to block the commit/push.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

PATTERNS = {
    "github_token": re.compile(r"(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]{20,}"),
    "telegram_bot_token": re.compile(r"\b[0-9]{7,12}:[A-Za-z0-9_-]{30,50}\b"),
    "telegram_supergroup_id": re.compile(r"-100[0-9]{9,14}"),
    "private_key": re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
    "aws_access_key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "generic_bearer_secret": re.compile(r"Authorization:\s*Bearer\s+(?!\$|contract-test-token)[A-Za-z0-9._-]{20,}"),
}

FORBIDDEN_FILENAMES = re.compile(
    r"(^|/)(\.env(\..+)?|\.briefing_config.*|.*\.dpapi|.*\.pem|.*\.key|.*\.p12|.*\.bot-receipt)$",
    re.IGNORECASE,
)
ENV_SECRET_NAMES = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_BOT_ID",
    "NSE_OI_CHAT_ID",
    "NSE_OI_BOT_ID",
    "PUBLICATION_WEBHOOK_TOKEN",
    "BRIEFING_CONFIG_JSON",
    "ALERT_TELEGRAM_BOT_TOKEN",
    "ALERT_TELEGRAM_CHAT_ID",
    "ALERT_TELEGRAM_BOT_ID",
    "EXTRA_PDF_CHAT_IDS",
    "EXTRA_PDF_BOT_TOKEN",
)


def get_env_literals() -> list[tuple[str, str]]:
    out = []
    for k in ENV_SECRET_NAMES:
        v = os.environ.get(k, "").strip()
        if len(v) >= 8:
            out.append((k, v))
    return out


def scan_text(label: str, text: str, env_lits: list[tuple[str, str]]) -> list[str]:
    hits: list[str] = []
    for name, pat in PATTERNS.items():
        if pat.search(text):
            hits.append(f"[{name}] detected in {label}")
    for env_name, lit in env_lits:
        if lit in text:
            hits.append(f"[live_env:{env_name}] literal detected in {label}")
    return hits


def scan_staged() -> list[str]:
    env_lits = get_env_literals()
    files = subprocess.check_output(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        text=True,
    ).splitlines()
    hits: list[str] = []
    for path in files:
        if FORBIDDEN_FILENAMES.search(path):
            hits.append(f"[forbidden_file] {path}")
            continue
        blob = subprocess.check_output(["git", "show", f":{path}"]).decode("utf-8", errors="ignore")
        hits.extend(scan_text(f"staged:{path}", blob, env_lits))
    return hits


def scan_push_refs(stdin_lines: list[str]) -> list[str]:
    env_lits = get_env_literals()
    zero = "0" * 40
    commits: set[str] = set()
    for line in stdin_lines:
        parts = line.strip().split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts
        if local_sha == zero:
            continue
        rev_range = local_sha if remote_sha == zero else f"{remote_sha}..{local_sha}"
        out = subprocess.check_output(["git", "rev-list", rev_range], text=True).splitlines()
        commits.update(out)

    hits: list[str] = []
    for sha in sorted(commits):
        msg = subprocess.check_output(["git", "show", "-s", "--format=%B", sha], text=True)
        hits.extend(scan_text(f"commit_msg:{sha[:8]}", msg, env_lits))
        diff = subprocess.check_output(["git", "diff-tree", "--no-commit-id", "-p", "-r", "--root", sha]).decode("utf-8", errors="ignore")
        added = "\n".join(ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        hits.extend(scan_text(f"commit_diff:{sha[:8]}", added, env_lits))
        files = subprocess.check_output(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha], text=True).splitlines()
        for f in files:
            if FORBIDDEN_FILENAMES.search(f):
                hits.append(f"[forbidden_file] {f} in {sha[:8]}")
    return hits


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "pre-commit"
    if mode == "--self-test":
        # Construct synthetic test token dynamically so static scanners never flag this file.
        sample = "token=" + ("123456789" + ":" + "AA" + "SyntheticPushGuardTest" + "01234567890")
        hits = scan_text("self-test", sample, [])
        if not hits:
            raise SystemExit("Self-test failed: synthetic secret was not caught.")
        print("Local push protection self-test PASSED:", hits[0])
        return
    if mode == "pre-commit":
        hits = scan_staged()
    elif mode == "pre-push":
        hits = scan_push_refs(sys.stdin.read().splitlines())
    else:
        raise SystemExit(f"Unknown mode: {mode}")

    if hits:
        sys.stderr.write("PUSH/COMMIT BLOCKED BY LOCAL SECRET PROTECTION:\n")
        for h in hits:
            sys.stderr.write(f"  - {h}\n")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
