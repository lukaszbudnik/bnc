#!/usr/bin/env python3
"""Safely close a Pull Request rejected by Layer 1 roadmap policy (explicit opt-in only).

Refuses to close unless ALL of these hold:
1. `--allow-close` is explicitly passed.
2. Live PR head SHA matches `--expected-sha` (TOCTOU protection).
3. Live PR does not carry an exempt label (e.g., `roadmap-exempt`, `security`).
"""

import argparse
import json
import shutil
import subprocess
import sys

DEFAULT_EXEMPT_LABELS = ["roadmap-exempt", "dependencies", "security", "release"]


def run_gh_api(args):
    return subprocess.run(["gh", "api"] + args, capture_output=True, text=True, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--pr", type=int, required=True, help="Pull request number")
    parser.add_argument("--expected-sha", required=True, help="Full 40-char audited head SHA (TOCTOU guard)")
    parser.add_argument(
        "--allow-close",
        action="store_true",
        help="Explicit opt-in required to close a PR",
    )
    parser.add_argument(
        "--exempt-label",
        action="append",
        default=[],
        help="Exempt label name (repeatable; defaults include roadmap-exempt, dependencies, security, release)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Run all safety checks without closing the PR")
    args = parser.parse_args()

    if not args.allow_close:
        print(
            json.dumps(
                {
                    "status": "refused",
                    "reason": "Closing PRs requires explicit --allow-close opt-in.",
                    "repo": args.repo,
                    "pr": args.pr,
                }
            )
        )
        return 2

    if not shutil.which("gh"):
        print(json.dumps({"status": "error", "reason": "`gh` CLI is not installed"}))
        return 1

    pr_res = run_gh_api([f"repos/{args.repo}/pulls/{args.pr}"])
    if pr_res.returncode != 0 or not pr_res.stdout.strip():
        print(json.dumps({"status": "error", "reason": pr_res.stderr.strip() or "Failed fetching PR"}))
        return 1

    live_pr = json.loads(pr_res.stdout)
    if live_pr.get("state") == "closed":
        print(
            json.dumps(
                {
                    "status": "already_closed",
                    "repo": args.repo,
                    "pr": args.pr,
                    "sha": ((live_pr.get("head") or {}).get("sha")) or "",
                }
            )
        )
        return 0

    live_sha = ((live_pr.get("head") or {}).get("sha")) or ""
    if live_sha != args.expected_sha:
        print(
            json.dumps(
                {
                    "status": "aborted_toctou",
                    "reason": f"PR #{args.pr} head SHA moved ({args.expected_sha} -> {live_sha})",
                    "repo": args.repo,
                    "pr": args.pr,
                }
            )
        )
        return 2

    exempt_set = {lbl.strip().lower() for lbl in (args.exempt_label or DEFAULT_EXEMPT_LABELS) if lbl.strip()}
    live_labels = {
        str(lbl.get("name") or "").strip().lower()
        for lbl in (live_pr.get("labels") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    }
    matched_exempt = sorted(live_labels & exempt_set)
    if matched_exempt:
        print(
            json.dumps(
                {
                    "status": "aborted_exempt_label",
                    "reason": f"PR #{args.pr} carries exempt label(s): {', '.join(matched_exempt)}",
                    "repo": args.repo,
                    "pr": args.pr,
                }
            )
        )
        return 2

    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry_run_ok",
                    "repo": args.repo,
                    "pr": args.pr,
                    "verified_head_sha": live_sha,
                }
            )
        )
        return 0

    close_res = run_gh_api(["-X", "PATCH", f"repos/{args.repo}/pulls/{args.pr}", "-f", "state=closed"])
    if close_res.returncode != 0:
        print(json.dumps({"status": "error", "reason": close_res.stderr.strip()}))
        return 1

    print(
        json.dumps(
            {
                "status": "closed",
                "repo": args.repo,
                "pr": args.pr,
                "sha": live_sha,
                "url": live_pr.get("html_url"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
