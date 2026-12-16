#!/usr/bin/env python3
"""Post a SHA-pinned review-roadmap-prs report comment to a GitHub Pull Request.

Preserves full chronological history across commits (new commit SHA -> new PR comment)
while skipping duplicate comments if the exact same full head SHA already has a report.
"""

import argparse
import json
import pathlib
import shutil
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--pr", type=int, required=True, help="Pull request number")
    parser.add_argument("--sha", required=True, help="Full 40-char audited head SHA")
    parser.add_argument("--body-file", required=True, help="Path to Markdown comment file")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Post even if a comment for this exact SHA already exists",
    )
    args = parser.parse_args()

    if not shutil.which("gh"):
        print(json.dumps({"status": "error", "reason": "`gh` CLI is not installed"}))
        return 1

    body = pathlib.Path(args.body_file).read_text(encoding="utf-8")
    marker = f"<!-- review-roadmap-prs:sha={args.sha} -->"
    if marker not in body:
        body = f"{marker}\n{body}"

    if not args.force:
        list_res = subprocess.run(
            ["gh", "api", f"repos/{args.repo}/issues/{args.pr}/comments?per_page=100", "--paginate"],
            capture_output=True,
            text=True,
            check=False,
        )
        if list_res.returncode == 0 and list_res.stdout.strip():
            dec = json.JSONDecoder()
            raw = list_res.stdout.strip()
            pos = 0
            while pos < len(raw):
                while pos < len(raw) and raw[pos].isspace():
                    pos += 1
                if pos >= len(raw):
                    break
                chunk, pos = dec.raw_decode(raw, pos)
                if isinstance(chunk, list):
                    for c in chunk:
                        if marker in (c.get("body") or ""):
                            print(
                                json.dumps(
                                    {
                                        "status": "skipped_duplicate_sha",
                                        "repo": args.repo,
                                        "pr": args.pr,
                                        "sha": args.sha,
                                        "existing_comment_url": c.get("html_url"),
                                    }
                                )
                            )
                            return 0

    post_res = subprocess.run(
        [
            "gh",
            "api",
            "-X",
            "POST",
            f"repos/{args.repo}/issues/{args.pr}/comments",
            "-f",
            f"body={body}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if post_res.returncode != 0:
        print(json.dumps({"status": "error", "reason": post_res.stderr.strip()}))
        return 1

    created = json.loads(post_res.stdout) if post_res.stdout.strip() else {}
    print(
        json.dumps(
            {
                "status": "posted",
                "repo": args.repo,
                "pr": args.pr,
                "sha": args.sha,
                "comment_id": created.get("id"),
                "comment_url": created.get("html_url"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
