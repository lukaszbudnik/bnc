#!/usr/bin/env python3
"""Safely merge a Pull Request that bnc rated MERGE_CANDIDATE (explicit opt-in only).

Refuses to merge unless ALL of these hold:
1. `--allow-merge` is explicitly passed.
2. The PR is open and not a draft.
3. Live PR head SHA matches `--expected-sha` (TOCTOU guard; also sent to the merge API as `sha`).
4. The live PR carries no exempt / do-not-merge label.
5. No check run is failing or still running on the audited SHA.
6. GitHub reports `mergeable_state == "clean"` (branch protection, required reviews and required
   checks are already satisfied). bnc never bypasses protection and never approves reviews.
7. The requested merge method is allowed by the repository settings.

Merge method default is derived from repository settings (`merge` if allowed, else `squash`, else
`rebase`; GitHub exposes only which methods are allowed, not a preferred one). Branch deletion
follows the repository's "automatically delete head branches" setting unless overridden.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time

DEFAULT_EXEMPT_LABELS = ["roadmap-exempt", "dependencies", "security", "release"]
DEFAULT_NO_MERGE_LABELS = ["do-not-merge", "hold", "wip"]
METHOD_SETTING = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}
METHOD_PREFERENCE = ("merge", "squash", "rebase")
OK_CONCLUSIONS = {"success", "neutral", "skipped"}


def run_gh_api(args):
    return subprocess.run(["gh", "api"] + args, capture_output=True, text=True, check=False)


def _emit(payload, code):
    print(json.dumps(payload))
    return code


def derive_merge_method(repo_settings, requested=None):
    """Return (method, source, error). `requested` overrides the derived default but must be allowed."""
    allowed = [m for m in METHOD_PREFERENCE if repo_settings.get(METHOD_SETTING[m])]
    if requested:
        requested = requested.strip().lower()
        if requested not in METHOD_SETTING:
            return None, "override", f"Invalid merge_method '{requested}'. Expected one of: merge, squash, rebase."
        if requested not in allowed:
            return None, "override", (
                f"merge_method '{requested}' is disabled in repository settings (allowed: {', '.join(allowed) or 'none'})."
            )
        return requested, "override", None
    if not allowed:
        return None, "repo_settings", "Repository has no merge method enabled."
    return allowed[0], ("repo_settings" if len(allowed) == 1 else "default_preference"), None


def plan_branch_deletion(repo_delete_on_merge, override):
    """Return (explicit_delete, effective_delete, note).

    GitHub deletes the head branch on API merges when the repo setting is on and the API cannot opt out,
    so `override=False` cannot prevent deletion when the repo setting is enabled.
    """
    repo_flag = bool(repo_delete_on_merge)
    if override is None:
        return False, repo_flag, "repo_setting"
    if override and not repo_flag:
        return True, True, "explicit_delete"
    if override:
        return False, True, "repo_setting"
    if repo_flag:
        return False, True, "cannot_override_repo_setting"
    return False, False, "explicit_keep"


def check_runs_state(repo, sha):
    res = run_gh_api([f"repos/{repo}/commits/{sha}/check-runs", "--paginate", "--jq", ".check_runs[] | [.name, .status, .conclusion] | @tsv"])
    if res.returncode != 0:
        return None, res.stderr.strip() or "Failed fetching check runs"
    problems = []
    for line in res.stdout.splitlines():
        name, status, conclusion = (line.split("\t") + ["", "", ""])[:3]
        if status != "completed":
            problems.append(f"{name}: {status}")
        elif conclusion not in OK_CONCLUSIONS:
            problems.append(f"{name}: {conclusion}")
    return problems, None


def fetch_pr(repo, pr):
    res = run_gh_api([f"repos/{repo}/pulls/{pr}"])
    if res.returncode != 0 or not res.stdout.strip():
        return None, res.stderr.strip() or "Failed fetching PR"
    return json.loads(res.stdout), None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--pr", type=int, required=True, help="Pull request number")
    parser.add_argument("--expected-sha", required=True, help="Full 40-char audited head SHA (TOCTOU guard)")
    parser.add_argument("--allow-merge", action="store_true", help="Explicit opt-in required to merge a PR")
    parser.add_argument("--merge-method", choices=sorted(METHOD_SETTING), help="Override the repo-derived merge method")
    parser.add_argument(
        "--delete-branch",
        choices=["true", "false"],
        help="Override repo 'delete head branch on merge' behaviour (default: follow repo setting)",
    )
    parser.add_argument("--exempt-label", action="append", default=[], help="Blocking exempt label (repeatable)")
    parser.add_argument("--no-merge-label", action="append", default=[], help="Blocking do-not-merge label (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="Run all safety checks without merging")
    args = parser.parse_args()

    base = {"repo": args.repo, "pr": args.pr}
    if not args.allow_merge:
        return _emit({**base, "status": "refused", "reason": "Merging PRs requires explicit --allow-merge opt-in."}, 2)
    if not shutil.which("gh"):
        return _emit({"status": "error", "reason": "`gh` CLI is not installed"}, 1)

    live_pr, err = fetch_pr(args.repo, args.pr)
    if err:
        return _emit({**base, "status": "error", "reason": err}, 1)
    if live_pr.get("merged"):
        return _emit({**base, "status": "already_merged"}, 0)
    if live_pr.get("state") != "open":
        return _emit({**base, "status": "aborted_not_open", "reason": f"PR #{args.pr} is {live_pr.get('state')}"}, 2)
    if live_pr.get("draft"):
        return _emit({**base, "status": "aborted_draft", "reason": f"PR #{args.pr} is a draft"}, 2)

    live_sha = ((live_pr.get("head") or {}).get("sha")) or ""
    if live_sha != args.expected_sha:
        return _emit(
            {**base, "status": "aborted_toctou", "reason": f"PR #{args.pr} head SHA moved ({args.expected_sha} -> {live_sha})"},
            2,
        )

    blocking = {lbl.strip().lower() for lbl in ((args.exempt_label or DEFAULT_EXEMPT_LABELS) + (args.no_merge_label or DEFAULT_NO_MERGE_LABELS)) if lbl.strip()}
    live_labels = {
        str(lbl.get("name") or "").strip().lower()
        for lbl in (live_pr.get("labels") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    }
    matched = sorted(live_labels & blocking)
    if matched:
        return _emit({**base, "status": "aborted_blocking_label", "reason": f"PR #{args.pr} carries blocking label(s): {', '.join(matched)}"}, 2)

    problems, err = check_runs_state(args.repo, live_sha)
    if err:
        return _emit({**base, "status": "error", "reason": err}, 1)
    if problems:
        return _emit({**base, "status": "aborted_ci_not_green", "reason": "; ".join(problems[:5])}, 2)

    repo_res = run_gh_api([f"repos/{args.repo}"])
    if repo_res.returncode != 0 or not repo_res.stdout.strip():
        return _emit({**base, "status": "error", "reason": repo_res.stderr.strip() or "Failed fetching repository settings"}, 1)
    repo_settings = json.loads(repo_res.stdout)

    method, method_source, merr = derive_merge_method(repo_settings, args.merge_method)
    if merr:
        return _emit({**base, "status": "aborted_merge_method", "reason": merr}, 2)
    delete_override = None if args.delete_branch is None else args.delete_branch == "true"
    explicit_delete, effective_delete, delete_note = plan_branch_deletion(repo_settings.get("delete_branch_on_merge"), delete_override)

    state = live_pr.get("mergeable_state")
    for _ in range(4):
        if state not in (None, "unknown"):
            break
        time.sleep(2)
        refreshed, _err = fetch_pr(args.repo, args.pr)
        if refreshed:
            live_pr = refreshed
            state = live_pr.get("mergeable_state")
    if state != "clean":
        return _emit(
            {
                **base,
                "status": "aborted_not_mergeable",
                "reason": f"mergeable_state is '{state}' (branch protection / required reviews / checks not satisfied); bnc never bypasses protection.",
            },
            2,
        )
    if ((live_pr.get("head") or {}).get("sha")) != args.expected_sha:
        return _emit({**base, "status": "aborted_toctou", "reason": f"PR #{args.pr} head SHA moved during checks"}, 2)

    plan = {
        "merge_method": method,
        "merge_method_source": method_source,
        "branch_deleted": effective_delete,
        "branch_delete_source": delete_note,
    }
    if args.dry_run:
        return _emit({**base, "status": "dry_run_ok", "verified_head_sha": live_sha, **plan}, 0)

    merge_res = run_gh_api(
        ["-X", "PUT", f"repos/{args.repo}/pulls/{args.pr}/merge", "-f", f"sha={live_sha}", "-f", f"merge_method={method}"]
    )
    if merge_res.returncode != 0:
        return _emit({**base, "status": "error", "reason": (merge_res.stdout or merge_res.stderr).strip()[:400]}, 1)
    try:
        merge_sha = json.loads(merge_res.stdout).get("sha")
    except ValueError:
        merge_sha = None

    delete_status = delete_note
    head_repo = ((live_pr.get("head") or {}).get("repo") or {}).get("full_name")
    head_ref = (live_pr.get("head") or {}).get("ref")
    if explicit_delete:
        if head_repo != args.repo or not head_ref or head_ref == repo_settings.get("default_branch"):
            delete_status = "skipped_fork_or_default_branch"
            plan["branch_deleted"] = False
        else:
            del_res = run_gh_api(["-X", "DELETE", f"repos/{args.repo}/git/refs/heads/{head_ref}"])
            if del_res.returncode != 0:
                delete_status = "delete_failed"
                plan["branch_deleted"] = False
    plan["branch_delete_source"] = delete_status

    return _emit(
        {**base, "status": "merged", "sha": live_sha, "merge_commit_sha": merge_sha, "url": live_pr.get("html_url"), **plan}, 0
    )


if __name__ == "__main__":
    sys.exit(main())
