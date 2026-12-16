#!/usr/bin/env python3
"""Ensure and apply review-roadmap-prs verdict labels to a GitHub Pull Request.

Automatically creates any missing labels in the target repository with consistent
colors and descriptions, attaches the umbrella `ai-reviewed` label, swaps mutually
exclusive `ai-review:*` verdict labels, and reconciles `ai-review:off-roadmap` and
`ai-generated` provenance labels.
"""

import argparse
import json
import shutil
import subprocess
import sys
import urllib.parse

UMBRELLA_LABEL = "ai-reviewed"
AI_GENERATED_LABEL = "ai-generated"
OFF_ROADMAP_LABEL = "ai-review:off-roadmap"

DECISION_TO_LABEL = {
    "MERGE_CANDIDATE": "ai-review:merge-candidate",
    "NEEDS_WORK": "ai-review:needs-work",
    "REJECT": "ai-review:reject",
    "SECURITY_HOLD": "ai-review:security-hold",
}

LABEL_SPECS = {
    AI_GENERATED_LABEL: {
        "color": "1D76DB",
        "description": "Pull request generated or primarily authored by an AI coding agent",
    },
    UMBRELLA_LABEL: {
        "color": "5319E7",
        "description": "Audited by the automated Dual-Process PR review pipeline",
    },
    "ai-review:merge-candidate": {
        "color": "0E8A16",
        "description": "Automated review: MERGE_CANDIDATE (score >= 85, 0 blockers, CI passing)",
    },
    "ai-review:needs-work": {
        "color": "FBCA04",
        "description": "Automated review: NEEDS_WORK (score 55-84 or blocking fixes required)",
    },
    "ai-review:reject": {
        "color": "D93F0B",
        "description": "Automated review: REJECT (score < 55, critical defects, CI failure, or off-roadmap)",
    },
    "ai-review:security-hold": {
        "color": "B60205",
        "description": "Automated review: SECURITY_HOLD (held by security gate or awaiting CI approval)",
    },
    OFF_ROADMAP_LABEL: {
        "color": "E99695",
        "description": "Automated review: PR does not map to an open ROADMAP.md item",
    },
}

ALL_VERDICT_LABELS = set(DECISION_TO_LABEL.values())


def run_gh_api(args, input_obj=None):
    cmd = ["gh", "api"] + args
    stdin_text = None
    if input_obj is not None:
        cmd.extend(["--input", "-"])
        stdin_text = json.dumps(input_obj)
    return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, check=False)


def ensure_repo_labels(repo, needed_labels, sync_specs=False):
    """Ensure required labels exist on the repo; create missing ones with colors/descriptions."""
    res = run_gh_api([f"repos/{repo}/labels?per_page=100", "--paginate"])
    existing = {}
    if res.returncode == 0 and res.stdout.strip():
        dec = json.JSONDecoder()
        raw = res.stdout.strip()
        pos = 0
        while pos < len(raw):
            while pos < len(raw) and raw[pos].isspace():
                pos += 1
            if pos >= len(raw):
                break
            chunk, end = dec.raw_decode(raw, pos)
            pos = end
            if isinstance(chunk, list):
                for lbl in chunk:
                    if isinstance(lbl, dict) and lbl.get("name"):
                        existing[lbl["name"].lower()] = lbl["name"]

    created = []
    updated = []
    for name in needed_labels:
        spec = LABEL_SPECS[name]
        if name.lower() not in existing:
            c_res = run_gh_api(
                ["-X", "POST", f"repos/{repo}/labels"],
                input_obj={
                    "name": name,
                    "color": spec["color"],
                    "description": spec["description"],
                },
            )
            if c_res.returncode == 0:
                created.append(name)
            elif "already_exists" not in (c_res.stderr + c_res.stdout):
                raise RuntimeError(f"Failed creating label '{name}': {c_res.stderr.strip()}")
        elif sync_specs:
            encoded = urllib.parse.quote(name, safe="")
            u_res = run_gh_api(
                ["-X", "PATCH", f"repos/{repo}/labels/{encoded}"],
                input_obj={
                    "new_name": name,
                    "color": spec["color"],
                    "description": spec["description"],
                },
            )
            if u_res.returncode == 0:
                updated.append(name)
    return created, updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--pr", type=int, help="Pull request number (required unless --ensure-all-only)")
    parser.add_argument(
        "--decision",
        choices=sorted(DECISION_TO_LABEL.keys()),
        help="Pipeline decision verdict (required unless --ensure-all-only)",
    )
    parser.add_argument(
        "--ensure-all-only",
        action="store_true",
        help="Ensure all review/provenance labels exist on the repo without editing a PR",
    )
    parser.add_argument(
        "--ai-generated",
        action="store_true",
        help="Also reconcile and attach the `ai-generated` provenance label",
    )
    parser.add_argument(
        "--off-roadmap",
        action="store_true",
        help="Attach `ai-review:off-roadmap` alongside the verdict label (removed automatically when omitted)",
    )
    parser.add_argument(
        "--sync-specs",
        action="store_true",
        help="Also update color/description on already-existing review labels",
    )
    args = parser.parse_args()

    if not shutil.which("gh"):
        print(json.dumps({"status": "error", "reason": "`gh` CLI is not installed"}))
        return 1

    try:
        if args.ensure_all_only:
            created, updated = ensure_repo_labels(
                args.repo, list(LABEL_SPECS.keys()), sync_specs=args.sync_specs
            )
            print(
                json.dumps(
                    {
                        "status": "ensured",
                        "repo": args.repo,
                        "created_repo_labels": created,
                        "updated_repo_labels": updated,
                    }
                )
            )
            return 0

        if not args.pr or not args.decision:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "reason": "--pr and --decision are required unless --ensure-all-only is set",
                    }
                )
            )
            return 1

        verdict_label = DECISION_TO_LABEL[args.decision]
        desired = [UMBRELLA_LABEL, verdict_label]
        if args.ai_generated:
            desired.append(AI_GENERATED_LABEL)
        if args.off_roadmap:
            desired.append(OFF_ROADMAP_LABEL)
        created, updated = ensure_repo_labels(args.repo, desired, sync_specs=args.sync_specs)

        cur_res = run_gh_api([f"repos/{args.repo}/issues/{args.pr}/labels?per_page=100"])
        if cur_res.returncode != 0:
            print(json.dumps({"status": "error", "reason": cur_res.stderr.strip()}))
            return 1
        current_labels = {
            lbl["name"]
            for lbl in (json.loads(cur_res.stdout) if cur_res.stdout.strip() else [])
            if isinstance(lbl, dict) and lbl.get("name")
        }

        stale_labels = set((current_labels & ALL_VERDICT_LABELS) - {verdict_label})
        if not args.off_roadmap and OFF_ROADMAP_LABEL in current_labels:
            stale_labels.add(OFF_ROADMAP_LABEL)
        stale_sorted = sorted(stale_labels)
        to_add = [lbl for lbl in desired if lbl not in current_labels]

        removed = []
        for stale in stale_sorted:
            encoded = urllib.parse.quote(stale, safe="")
            del_res = run_gh_api(["-X", "DELETE", f"repos/{args.repo}/issues/{args.pr}/labels/{encoded}"])
            if del_res.returncode != 0 and "404" not in (del_res.stderr + del_res.stdout):
                print(
                    json.dumps(
                        {
                            "status": "error",
                            "reason": f"Failed removing stale label '{stale}': {del_res.stderr.strip()}",
                        }
                    )
                )
                return 1
            removed.append(stale)

        added = []
        if to_add:
            add_res = run_gh_api(
                ["-X", "POST", f"repos/{args.repo}/issues/{args.pr}/labels"],
                input_obj={"labels": to_add},
            )
            if add_res.returncode != 0:
                print(
                    json.dumps(
                        {
                            "status": "error",
                            "reason": f"Failed adding labels {to_add}: {add_res.stderr.strip()}",
                        }
                    )
                )
                return 1
            added = to_add

        final_labels = sorted((current_labels - set(removed)) | set(added))
        print(
            json.dumps(
                {
                    "status": "applied" if (added or removed) else "unchanged",
                    "repo": args.repo,
                    "pr": args.pr,
                    "decision": args.decision,
                    "created_repo_labels": created,
                    "updated_repo_labels": updated,
                    "added": added,
                    "removed": removed,
                    "final_labels": final_labels,
                }
            )
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "reason": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
