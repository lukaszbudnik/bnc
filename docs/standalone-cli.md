# Standalone CLI & GitHub Actions (Layers 1–3)

`bnc` (Blessing, Not Curse) runs **Layers 1–3** anywhere as zero-dependency Python **3.9+** CLIs — local terminal, cron, or GitHub Actions — with **0 LLM tokens**. Layer 4 parallel adversarial review uses Antigravity's `run_workflow` runtime primitives (`agent`, `parallel`, `pipeline`, `phase`, top-level `await`) and cannot be executed directly via `python3 scripts/review_workflow.py`.

## Runtime & Compatibility Matrix

| Component | Runtime Requirement | OS / Environment |
| :--- | :--- | :--- |
| **Layer 1 Collector & Static Gates** (`scripts/collect_pr_signals.py`) | Python 3.9+ stdlib + `gh` CLI (or `GITHUB_TOKEN`) | macOS, Linux, Windows, GitHub Actions, cron |
| **Standalone Roadmap Enforcer** (`scripts/enforce_roadmap_policy.py`) | Python 3.9+ stdlib + `gh` CLI | macOS, Linux, GitHub Actions, cron |
| **TOCTOU CI Approver & Watcher** (`scripts/approve_and_watch_ci.py`) | Python 3.9+ stdlib + authenticated `gh` CLI | macOS, Linux, GitHub Actions |
| **Commenter, Labeler, Closer & Merger** (`post_pr_comment.py`, `apply_pr_labels.py`, `close_pr.py`, `merge_pr.py`) | Python 3.9+ stdlib + authenticated `gh` CLI | macOS, Linux, GitHub Actions |
| **Layer 2 System 1 Guardrail** (`scripts/laya_guard_helper.py`) | Optional `laya-mlx` (`aac6fef/laya-mlx`) | Apple Silicon macOS (degrades cleanly elsewhere) |
| **Layer 4 Parallel System 2 Review** (`scripts/review_workflow.py`) | Antigravity `run_workflow` + `bnc` plugin (`plugin.json` + `skills/bnc/SKILL.md`) | Antigravity App / IDE / CLI |

---

## GitHub Actions Automation (Layer 1 Roadmap Gate)

Drop this workflow into `.github/workflows/roadmap-gate.yml` in your target repository to automatically triage incoming pull requests against `ROADMAP.md` for **$0** (0 LLM tokens, 0 untrusted code execution):

```yaml
name: Roadmap PR Gate (bnc Layer 1)

on:
  pull_request_target:
    types: [opened, edited, reopened, synchronize, labeled]

permissions:
  contents: read
  issues: write
  pull-requests: write

concurrency:
  group: roadmap-gate-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  roadmap-policy:
    runs-on: ubuntu-latest
    steps:
      # Safe pull_request_target pattern: check out ONLY the trusted default branch,
      # NEVER the untrusted PR head ref.
      - name: Checkout trusted default branch
        uses: actions/checkout@v4
        with:
          ref: ${{ github.event.repository.default_branch }}

      # Pin `ref:` to a release tag or full commit SHA in production.
      - name: Checkout bnc scripts
        uses: actions/checkout@v4
        with:
          repository: lukaszbudnik/bnc
          ref: main
          path: bnc

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Enforce Layer 1 roadmap policy
        env:
          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: |
          python3 -B bnc/scripts/enforce_roadmap_policy.py \
            --cwd . \
            --pr "${{ github.event.pull_request.number }}" \
            --roadmap-policy reject \
            --post-comment \
            --no-telemetry \
            --format summary
```

> **Why `pull_request_target` is safe here:** This workflow **never** checks out or executes untrusted PR code. `actions/checkout` checks out only `github.event.repository.default_branch` so `ROADMAP.md`, `.github/pull_request_template.md`, and `.review-roadmap-prs.json` come strictly from your trusted base branch, while `enforce_roadmap_policy.py` reads PR metadata solely through the GitHub REST API. To auto-close off-roadmap PRs instead of only commenting/labeling, change `--roadmap-policy reject` to `--roadmap-policy reject-and-close --allow-close`.

---

## Local Terminal & Cron Usage

All scripts stay at the repository root and run identically from a git checkout (`scripts/...`) or an `agy` plugin install (`~/.gemini/config/plugins/bnc/scripts/...`).

### Layer 1 & Layer 2 — Read-Only Signal Triage

```bash
# Default mode (skips non-roadmap PRs in batch scans):
python3 -B scripts/collect_pr_signals.py --cwd /path/to/your/repo --format summary

# Strict roadmap-only preview (marks unmapped/invalid/done/parked PRs REJECT at Layer 1):
python3 -B scripts/collect_pr_signals.py --cwd /path/to/your/repo --roadmap-policy reject --format summary
```

### Layer 1 — Strict Off-Roadmap Policy Enforcer

```bash
# 1. Dry-run across all open PRs (zero GitHub writes):
python3 -B scripts/enforce_roadmap_policy.py \
  --cwd /path/to/your/repo \
  --roadmap-policy reject \
  --format summary

# 2. Post SHA-pinned explanation comments & apply labels:
python3 -B scripts/enforce_roadmap_policy.py \
  --cwd /path/to/your/repo \
  --roadmap-policy reject \
  --post-comment \
  --format summary

# 3. Close off-roadmap PRs after commenting (explicit opt-in):
python3 -B scripts/enforce_roadmap_policy.py \
  --cwd /path/to/your/repo \
  --roadmap-policy reject-and-close \
  --post-comment \
  --allow-close \
  --format summary
```

Pass `--pr <N> --state all --no-exempt-maintainers --no-telemetry` to test safely against a historical maintainer PR without writing telemetry.

### Layer 3 — TOCTOU SHA-Pinned CI Watch / First-Time Fork Approval

```bash
# Dry-run safety check:
python3 -B scripts/approve_and_watch_ci.py --cwd /path/to/your/repo --pr 123 --dry-run

# Watch in-flight CI or approve action_required runs pinned to the audited head SHA:
python3 -B scripts/approve_and_watch_ci.py --cwd /path/to/your/repo --pr 123
```

Standalone write helpers [`scripts/post_pr_comment.py`](../scripts/post_pr_comment.py), [`scripts/apply_pr_labels.py`](../scripts/apply_pr_labels.py), and [`scripts/close_pr.py`](../scripts/close_pr.py) can also be run independently for manual snapshot publishing.

---

## Manual Install

The recommended install is `agy plugin install https://github.com/lukaszbudnik/bnc.git` (verify with `agy plugin list --json`; inside a running `agy` session, `/skills reload` reloads skills from disk).

```bash
# Manual plugin symlink:
git clone https://github.com/lukaszbudnik/bnc.git ~/projects/bnc
ln -s ~/projects/bnc ~/.gemini/config/plugins/bnc

# Or a standalone skill symlink (the skill path moved from the repo root to skills/bnc):
ln -s ~/projects/bnc/skills/bnc ~/.gemini/config/skills/bnc
```
