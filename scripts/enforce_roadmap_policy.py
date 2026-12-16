#!/usr/bin/env python3
"""Standalone Layer 1 strict roadmap-policy enforcer (zero LLM tokens, zero CI minutes).

Designed for maintainers flooded with off-roadmap PRs: scans open PRs against the
target repository's ROADMAP.md, renders deterministic explanation comments for any
off-roadmap/invalid/parked/already-done PR, and (when explicitly opted in) posts
SHA-pinned comments, applies `ai-reviewed` + `ai-review:reject` +
`ai-review:off-roadmap` labels, and optionally closes off-roadmap PRs.
"""

import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import tempfile

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from collect_pr_signals import is_ai_generated_pr  # noqa: E402
from comment_renderer import render_pr_comment  # noqa: E402
from config_loader import resolve_telemetry_dir  # noqa: E402

COLLECTOR = SCRIPT_DIR / "collect_pr_signals.py"
COMMENT_POSTER = SCRIPT_DIR / "post_pr_comment.py"
LABEL_APPLIER = SCRIPT_DIR / "apply_pr_labels.py"
PR_CLOSER = SCRIPT_DIR / "close_pr.py"


def build_layer1_policy_result(cand):
    signals = cand["signals"]
    item = cand.get("roadmap_item") or {"id": "UNMAPPED", "title": "Unmapped"}
    timings = dict(cand.get("timings_ms") or {})
    timings.setdefault("t_ci_approval_and_wait_ms", 0.0)
    timings.setdefault("t_llm_adversarial_review_ms", 0.0)
    timings["t_total_pipeline_ms"] = timings.get("t_total_stage1_ms", 0.0)
    return {
        "number": cand["number"],
        "author": cand["author_hygiene"]["login"],
        "roadmap_id": item["id"],
        "ai_used": cand.get("ai_model_used") or "unspecified",
        "ci": cand["ci"]["overall"],
        "ci_mode": "skipped_off_roadmap",
        "template_score": cand["template_compliance"]["score"],
        "author_score": cand["author_hygiene"]["score"],
        "spec_score": 0,
        "compat_score": 0,
        "code_quality_score": 0,
        "test_score": 0,
        "total_score": 0,
        "hard_gate_layer": signals.get("hard_gate_layer", "layer1_roadmap_policy"),
        "decision": "REJECT",
        "blocking_issues": list(signals.get("hard_gate_reasons") or []),
        "optimization_suggestions": [],
        "gate_advisories": [],
        "category_notes": {
            "spec": "Skipped (Layer 1 roadmap policy gate)",
            "compat": "Skipped (Layer 1 roadmap policy gate)",
            "code_quality": "Skipped (Layer 1 roadmap policy gate)",
            "test": "Skipped (Layer 1 roadmap policy gate)",
        },
        "notes": (cand["template_compliance"].get("notes") or []) + (cand["author_hygiene"].get("notes") or []),
        "timings_ms": timings,
    }


def _run_json_cli(cmd):
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.stdout.strip():
        try:
            return json.loads(res.stdout)
        except json.JSONDecodeError:
            pass
    return {"status": "error", "returncode": res.returncode, "reason": res.stderr.strip()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", default=".", help="Local repository root containing ROADMAP.md")
    parser.add_argument("--repo", help="GitHub owner/repo (default: auto-detected from origin remote)")
    parser.add_argument("--pr", type=int, help="Enforce policy on a specific PR number")
    parser.add_argument("--state", choices=["open", "closed", "all"], default="open", help="PR state filter")
    parser.add_argument("--limit", type=int, default=30, help="Max PRs to scan when --pr is not set")
    parser.add_argument(
        "--roadmap-policy",
        choices=["reject", "reject-and-close"],
        default="reject",
        help="Strict enforcement mode (default: reject)",
    )
    parser.add_argument("--config", help="Optional explicit path to .review-roadmap-prs.json")
    parser.add_argument(
        "--telemetry-dir",
        default=None,
        help="Telemetry/snapshot directory (default: $REVIEW_ROADMAP_PRS_DATA_DIR or ~/.local/share/review-roadmap-prs)",
    )
    parser.add_argument("--no-telemetry", action="store_true", help="Skip appending to pr_evaluations.jsonl")
    parser.add_argument(
        "--exempt-label",
        action="append",
        default=[],
        help="Extra PR label exempt from strict roadmap policy (repeatable)",
    )
    parser.add_argument(
        "--no-exempt-maintainers",
        action="store_true",
        help="Do not auto-exempt OWNER/MEMBER PRs",
    )
    parser.add_argument(
        "--post-comment",
        action="store_true",
        help="Post SHA-pinned rejection comment to GitHub (default: dry-run only)",
    )
    parser.add_argument(
        "--apply-labels",
        action="store_true",
        help="Apply verdict labels even if --post-comment is not set",
    )
    parser.add_argument(
        "--no-labels",
        action="store_true",
        help="Do not apply labels even when --post-comment is set",
    )
    parser.add_argument(
        "--allow-close",
        action="store_true",
        help="Explicit opt-in required when --roadmap-policy=reject-and-close should actually close PRs",
    )
    parser.add_argument("--format", choices=["summary", "json"], default="summary", help="Output format")
    args = parser.parse_args()

    telemetry_dir = resolve_telemetry_dir(args.telemetry_dir)
    cmd = [
        sys.executable,
        str(COLLECTOR),
        "--cwd",
        args.cwd,
        "--roadmap-policy",
        args.roadmap_policy,
        "--telemetry-dir",
        str(telemetry_dir),
        "--no-laya",
        "--format",
        "json",
    ]
    if args.repo:
        cmd.extend(["--repo", args.repo])
    if args.pr:
        cmd.extend(["--pr", str(args.pr)])
    if args.state:
        cmd.extend(["--state", args.state])
    if args.limit:
        cmd.extend(["--limit", str(args.limit)])
    if args.config:
        cmd.extend(["--config", args.config])
    if args.no_telemetry:
        cmd.append("--no-telemetry")
    if args.no_exempt_maintainers:
        cmd.append("--no-exempt-maintainers")
    for lbl in args.exempt_label:
        cmd.extend(["--exempt-label", lbl])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    report = json.loads(proc.stdout)

    should_label = (args.post_comment or args.apply_labels) and not args.no_labels
    rejected_prs = []
    valid_prs = []

    for cand in report.get("candidates") or []:
        if cand["signals"].get("hard_gate_layer") != "layer1_roadmap_policy":
            valid_prs.append(
                {
                    "number": cand["number"],
                    "title": cand["title"],
                    "roadmap_id": (cand.get("roadmap_item") or {}).get("id", "NONE"),
                    "ci": cand["ci"]["overall"],
                }
            )
            continue

        out = build_layer1_policy_result(cand)
        comment_md = render_pr_comment(cand, out, run_id=report["run_id"])
        snap_dir = cand.get("snapshot_dir")
        comment_path = None
        if snap_dir and os.path.isdir(snap_dir):
            pathlib.Path(snap_dir, "review_result.json").write_text(
                json.dumps(out, indent=2), encoding="utf-8"
            )
            cpath = pathlib.Path(snap_dir) / "review_comment.md"
            cpath.write_text(comment_md, encoding="utf-8")
            comment_path = str(cpath)

        post_res = {"status": "dry_run"}
        if args.post_comment:
            tmp_path = None
            body_file = comment_path
            if not body_file:
                fd, tmp_path = tempfile.mkstemp(prefix="rrp-policy-comment-", suffix=".md")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(comment_md)
                body_file = tmp_path
            try:
                post_res = _run_json_cli(
                    [
                        sys.executable,
                        str(COMMENT_POSTER),
                        "--repo",
                        report["repo"],
                        "--pr",
                        str(cand["number"]),
                        "--sha",
                        cand["head_sha_full"],
                        "--body-file",
                        body_file,
                    ]
                )
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    os.remove(tmp_path)

        label_res = {"status": "dry_run"}
        if should_label:
            lcmd = [
                sys.executable,
                str(LABEL_APPLIER),
                "--repo",
                report["repo"],
                "--pr",
                str(cand["number"]),
                "--decision",
                "REJECT",
                "--off-roadmap",
            ]
            if is_ai_generated_pr(cand):
                lcmd.append("--ai-generated")
            label_res = _run_json_cli(lcmd)

        close_res = {"status": "not_requested"}
        if args.roadmap_policy == "reject-and-close" and args.allow_close:
            if args.post_comment and post_res.get("status") not in ("posted", "skipped_duplicate_sha"):
                close_res = {
                    "status": "skipped_comment_failed",
                    "reason": f"Refused to close before explanation comment succeeded: {post_res}",
                }
            else:
                ccmd = [
                    sys.executable,
                    str(PR_CLOSER),
                    "--repo",
                    report["repo"],
                    "--pr",
                    str(cand["number"]),
                    "--expected-sha",
                    cand["head_sha_full"],
                    "--allow-close",
                ]
                for lbl in cand.get("exempt_labels_configured") or []:
                    ccmd.extend(["--exempt-label", lbl])
                close_res = _run_json_cli(ccmd)

        if not args.no_telemetry:
            telemetry_dir.mkdir(parents=True, exist_ok=True)
            row = {
                "run_id": report["run_id"],
                "evaluated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "stage": "layer1_roadmap_policy_enforcement",
                "repo": report["repo"],
                "pr_number": cand["number"],
                "head_sha": cand["head_sha_full"],
                "roadmap_policy": args.roadmap_policy,
                "roadmap_violation_code": cand.get("roadmap_violation_code"),
                "pipeline_decision": "REJECT",
                "comment_post_status": post_res.get("status"),
                "close_status": close_res.get("status"),
            }
            with open(telemetry_dir / "pr_evaluations.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")

        rejected_prs.append(
            {
                "number": cand["number"],
                "title": cand["title"],
                "author": cand["author_hygiene"]["login"],
                "violation_code": cand.get("roadmap_violation_code"),
                "reasons": out["blocking_issues"],
                "snapshot_dir": snap_dir,
                "comment_post_result": post_res,
                "label_apply_result": label_res,
                "close_result": close_res,
                "pr_comment_markdown": comment_md,
            }
        )

    summary = {
        "run_id": report["run_id"],
        "repo": report["repo"],
        "roadmap_policy": args.roadmap_policy,
        "dry_run": not args.post_comment,
        "skipped_prs": report.get("skipped_prs") or [],
        "rejected_off_roadmap_prs": rejected_prs,
        "eligible_roadmap_prs": valid_prs,
    }

    if args.format == "json":
        print(json.dumps(summary, indent=2))
    else:
        mode_note = "LIVE" if args.post_comment else "DRY-RUN (pass --post-comment to write to GitHub)"
        print(
            f"Repo: {report['repo']} | Policy: {args.roadmap_policy} | Mode: {mode_note}\n"
            f"Off-roadmap REJECT: {len(rejected_prs)} | Eligible roadmap PRs: {len(valid_prs)} | "
            f"Skipped/Exempt: {len(summary['skipped_prs'])}"
        )
        for r in rejected_prs:
            print(
                f"  REJECT PR #{r['number']} (@{r['author']}): {r['violation_code']} — "
                f"{'; '.join(r['reasons'])} | comment={r['comment_post_result'].get('status')} | "
                f"labels={r['label_apply_result'].get('status')} | close={r['close_result'].get('status')}"
            )
        for v in valid_prs:
            print(f"  ELIGIBLE PR #{v['number']} [{v['roadmap_id']}]: CI={v['ci']} — {v['title']}")
        for s in summary["skipped_prs"]:
            print(f"  SKIP PR #{s['number']} (@{s['author']}): {s['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
