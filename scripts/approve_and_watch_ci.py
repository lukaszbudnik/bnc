#!/usr/bin/env python3
"""TOCTOU-safe GitHub Actions workflow approver & watcher for external PRs.

1. Runs collect_pr_signals.py --pr <N> (or verifies provided --expected-sha) and refuses
   to approve CI if ANY static security gate, test-tampering gate, roadmap policy gate,
   or laya-mlx gate fired.
2. Re-fetches the live PR head SHA immediately before approving to block TOCTOU commit swaps.
3. Approves only `action_required` workflow runs matching that exact full `head_sha`.
4. Polls check-runs until all checks complete (or timeout), recording exact CI wait & per-job
   execution durations into pr_evaluations.jsonl for scientific benchmarking.
"""

import argparse
import datetime as dt
import json
import pathlib
import shutil
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from config_loader import resolve_telemetry_dir  # noqa: E402

COLLECTOR = SCRIPT_DIR / "collect_pr_signals.py"


def gh_api(endpoint: str, method: str = "GET") -> Any:
    cmd = ["gh", "api", "-X", method, endpoint]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"`{' '.join(cmd)}` failed: {res.stderr.strip()}")
    return json.loads(res.stdout) if res.stdout.strip() else {}


def ensure_gh_authenticated() -> None:
    if not shutil.which("gh"):
        raise RuntimeError(
            "`gh` CLI is not installed. Install GitHub CLI from https://cli.github.com/ and run `gh auth login`."
        )
    res = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError("`gh` CLI is not authenticated. Run `gh auth login` first.")


def compute_job_durations_ms(runs: List[Dict[str, Any]]) -> Dict[str, float]:
    durations: Dict[str, float] = {}
    for r in runs:
        name = r.get("name") or "unknown"
        s, c = r.get("started_at"), r.get("completed_at")
        if s and c:
            try:
                t_s = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
                t_c = dt.datetime.fromisoformat(c.replace("Z", "+00:00"))
                durations[name] = round(max(0.0, (t_c - t_s).total_seconds() * 1000.0), 1)
            except ValueError:
                pass
    return durations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int, required=True, help="Pull request number")
    parser.add_argument("--cwd", default=".", help="Repository root")
    parser.add_argument("--repo", help="Optional owner/repo override")
    parser.add_argument("--expected-sha", help="Optional full 40-char head SHA already audited")
    parser.add_argument("--config", help="Optional explicit path to .review-roadmap-prs.json")
    parser.add_argument("--timeout-sec", type=int, default=900, help="Max seconds to wait for CI completion")
    parser.add_argument("--poll-sec", type=int, default=10, help="Seconds between check-run status polls")
    parser.add_argument(
        "--telemetry-dir",
        default=None,
        help="Experiment telemetry directory (default: $REVIEW_ROADMAP_PRS_DATA_DIR or ~/.local/share/review-roadmap-prs)",
    )
    parser.add_argument(
        "--watch-only",
        action="store_true",
        help="Wait for already-running checks without approving action_required runs",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify gates & TOCTOU SHA without POSTing approval",
    )
    args = parser.parse_args()

    telemetry_dir = resolve_telemetry_dir(args.telemetry_dir)
    t_start = time.perf_counter_ns()
    if not args.dry_run:
        ensure_gh_authenticated()

    cmd = [
        sys.executable,
        str(COLLECTOR),
        "--cwd",
        args.cwd,
        "--pr",
        str(args.pr),
        "--telemetry-dir",
        str(telemetry_dir),
        "--no-telemetry",
        "--format",
        "json",
    ]
    if args.repo:
        cmd.extend(["--repo", args.repo])
    if args.config:
        cmd.extend(["--config", args.config])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    report = json.loads(proc.stdout)
    repo = report["repo"]
    if not report.get("candidates"):
        print(json.dumps({"status": "refused", "reason": "PR not eligible or skipped (bot/exempt)"}))
        return 1

    cand = report["candidates"][0]
    audited_sha = cand["head_sha_full"]
    if args.expected_sha and args.expected_sha != audited_sha:
        print(
            json.dumps(
                {
                    "status": "aborted_toctou",
                    "reason": f"Expected SHA {args.expected_sha} != current PR SHA {audited_sha}",
                }
            )
        )
        return 2

    signals = cand["signals"]
    non_ci_blocks = [
        r for r in signals.get("hard_gate_reasons", []) if "action_required" not in r.lower()
    ]
    roadmap_item = cand.get("roadmap_item")
    bad_status = (roadmap_item or {}).get("status") in ("invalid", "done", "parked")
    if non_ci_blocks or not roadmap_item or bad_status:
        reasons = list(non_ci_blocks)
        if not roadmap_item:
            reasons.append("PR does not map to a valid ROADMAP.md item")
        elif bad_status:
            reasons.append(
                f"Roadmap item {roadmap_item.get('id')} has non-open status '{roadmap_item.get('status')}'"
            )
        print(
            json.dumps(
                {
                    "status": "refused_unsafe",
                    "pr": args.pr,
                    "head_sha": audited_sha,
                    "reasons": reasons,
                },
                indent=2,
            )
        )
        return 1

    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry_run_ok",
                    "repo": repo,
                    "pr": args.pr,
                    "verified_head_sha": audited_sha,
                    "current_ci": cand["ci"]["overall"],
                },
                indent=2,
            )
        )
        return 0

    current_ci = cand["ci"]["overall"]
    if current_ci == "PASS":
        t_total_ms = round((time.perf_counter_ns() - t_start) / 1e6, 3)
        event = {
            "run_id": str(uuid.uuid4()),
            "evaluated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "stage": "ci_approval_and_watch",
            "ci_mode": "already_passed",
            "repo": repo,
            "pr_number": args.pr,
            "head_sha": audited_sha,
            "approved_workflow_run_ids": [],
            "ci_overall": "PASS",
            "ci_job_durations_ms": {
                r["name"]: r["duration_ms"]
                for r in cand["ci"].get("runs", [])
                if r.get("name") and r.get("duration_ms") is not None
            },
            "timings_ms": {
                "t_ci_approval_and_wait_ms": 0.0,
                "t_total_command_ms": t_total_ms,
            },
        }
        print(json.dumps(event, indent=2))
        return 0

    live_pr = gh_api(f"repos/{repo}/pulls/{args.pr}")
    live_sha = ((live_pr.get("head") or {}).get("sha")) or ""
    if live_sha != audited_sha:
        print(
            json.dumps(
                {
                    "status": "aborted_toctou",
                    "reason": f"PR #{args.pr} head moved during audit ({audited_sha} -> {live_sha})",
                }
            )
        )
        return 2

    approved_run_ids: List[int] = []
    if not args.watch_only:
        runs_resp = gh_api(f"repos/{repo}/actions/runs?head_sha={audited_sha}&per_page=50")
        for run in runs_resp.get("workflow_runs") or []:
            if run.get("head_sha") == audited_sha and (
                run.get("status") == "action_required" or run.get("conclusion") == "action_required"
            ):
                run_id = int(run["id"])
                gh_api(f"repos/{repo}/actions/runs/{run_id}/approve", method="POST")
                approved_run_ids.append(run_id)

    ci_mode = "approved_and_watched" if approved_run_ids else "watched_existing"

    t_wait0 = time.perf_counter_ns()
    deadline = time.monotonic() + args.timeout_sec
    final_overall = "UNKNOWN"
    final_runs: List[Dict[str, Any]] = []

    while time.monotonic() < deadline:
        cr_data = gh_api(f"repos/{repo}/commits/{audited_sha}/check-runs?per_page=100")
        final_runs = cr_data.get("check_runs") or []
        wf_data = gh_api(f"repos/{repo}/actions/runs?head_sha={audited_sha}&per_page=50")
        wf_runs = [
            w
            for w in (wf_data.get("workflow_runs") or [])
            if w.get("head_sha") == audited_sha and w.get("event") == "pull_request"
        ]

        wf_still_running = any(
            w.get("status") in ("queued", "in_progress", "waiting", "requested", "pending")
            for w in wf_runs
        )
        if final_runs and not wf_still_running and all(r.get("status") == "completed" for r in final_runs):
            conclusions = {r.get("conclusion") for r in final_runs}
            if conclusions & {"failure", "timed_out", "cancelled", "startup_failure", "action_required"}:
                final_overall = "FAIL"
            else:
                final_overall = "PASS"
            break
        final_overall = "PENDING"
        time.sleep(args.poll_sec)

    t_ci_wait_ms = round((time.perf_counter_ns() - t_wait0) / 1e6, 3)
    t_total_ms = round((time.perf_counter_ns() - t_start) / 1e6, 3)
    job_durations_ms = compute_job_durations_ms(final_runs)

    telemetry_dir.mkdir(parents=True, exist_ok=True)
    event = {
        "run_id": str(uuid.uuid4()),
        "evaluated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "stage": "ci_approval_and_watch",
        "ci_mode": ci_mode,
        "repo": repo,
        "pr_number": args.pr,
        "head_sha": audited_sha,
        "approved_workflow_run_ids": approved_run_ids,
        "ci_overall": final_overall,
        "ci_job_durations_ms": job_durations_ms,
        "timings_ms": {
            "t_ci_approval_and_wait_ms": t_ci_wait_ms,
            "t_total_command_ms": t_total_ms,
        },
    }
    with open(telemetry_dir / "pr_evaluations.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")

    print(json.dumps(event, indent=2))
    return 0 if final_overall == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
