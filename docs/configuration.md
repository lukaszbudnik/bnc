# Configuration Reference

`bnc` (Blessing, Not Curse) installs as the `bnc` Antigravity plugin (`agy plugin install https://github.com/lukaszbudnik/bnc.git`, bundling [`skills/bnc/SKILL.md`](../skills/bnc/SKILL.md)) while keeping root [`scripts/`](../scripts/), its repository config filename (`.review-roadmap-prs.json`), environment variables, `<!-- review-roadmap-prs:sha=... -->` comment markers, and default telemetry path (`~/.local/share/review-roadmap-prs`) backward-compatible with `review-roadmap-prs`.

## Repository Setup Files

Copy starter templates from [`examples/`](../examples/) into your target repository:

| Starter File | Destination in Target Repo | Purpose |
| :--- | :--- | :--- |
| [`examples/ROADMAP.md`](../examples/ROADMAP.md) | `ROADMAP.md` | Roadmap items (`### 1.1` / `B1` headings or compact `- **B1**` / `\| B1 \|` backlog lines with `⬜`, `🟨`, `✅ (YYYY-MM-DD)`, `⏸️` status markers) |
| [`examples/pull_request_template.md`](../examples/pull_request_template.md) | `.github/pull_request_template.md` | PR template enforcing `Roadmap Item ID`, AI attribution, backward compatibility, and verification checklists |
| [`examples/review-roadmap-prs.json`](../examples/review-roadmap-prs.json) | `.review-roadmap-prs.json` | Optional repository-level policy, regex, static gate, and scoring threshold overrides |

---

## Workflow Parameters (All 18)

Parameters accepted by [`scripts/review_workflow.py`](../scripts/review_workflow.py) via Antigravity chat prompts or `run_workflow` `Args`:

| Parameter | Possible Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `pr` | `int` (PR number) | *all open PRs* | Target a single PR instead of scanning open PRs |
| `cwd` | `string` (path) | Active workspace | Local checkout of the target repository (set automatically when reviewing a PR URL outside the current project) |
| `roadmap_policy` | `"skip"` \| `"reject"` \| `"reject-and-close"` | Repo config or `"skip"` | Layer 1 handling for off-roadmap, invalid, parked, or completed items ([details](roadmap-policy.md)) |
| `approve_ci` | `true` \| `false` | `false` | SHA-pinned approval of `ACTION_REQUIRED` CI runs for first-time fork PRs after Layer 1 & 2 pass |
| `watch_ci` | `true` \| `false` | `true` | Wait for already-running `PENDING` CI workflows to finish before Layer 4 |
| `post_comment` | `true` \| `false` | `false` | Post a SHA-pinned scorecard comment to GitHub (`--force` available via CLI for same-SHA re-audits) |
| `apply_labels` | `true` \| `false` | Matches `post_comment` | Apply `ai-reviewed`, `ai-generated` (when detected), and verdict labels (`ai-review:*`) |
| `audit_all` | `true` \| `false` | `false` | Downgrade `layer1_static` and `layer3_github_ci` hard gates to non-blocking `gate_advisories` and run Layer 4 (never bypasses `layer1_roadmap_policy` or `layer2_laya_mlx` prompt-injection holds) |
| `allow_close` | `true` \| `false` | `false` | Required per-run safety opt-in to close off-roadmap PRs when `roadmap_policy: "reject-and-close"` |
| `auto_merge` | `true` \| `false` | `false` | Merge the PR after a `MERGE_CANDIDATE` verdict. Requires `post_comment: true`; refused when gates were downgraded by `audit_all`, on exempt / `do-not-merge` / `hold` / `wip` labels, or unless branch protection is already satisfied ([details](security-and-gates.md#auto-merge-opt-in)) |
| `merge_method` | `"merge"` \| `"squash"` \| `"rebase"` | Derived from repo settings | Override the merge method used by `auto_merge` (must be enabled in the repository) |
| `delete_branch` | `true` \| `false` | Repo setting *delete head branches* | Override branch deletion after `auto_merge`. `true` deletes same-repo head branches; `false` cannot stop GitHub deleting when the repo setting is on |
| `no_exempt_maintainers` | `true` \| `false` | `false` | Disable `exempt_author_associations` exemption from strict roadmap policy (useful when testing on maintainer PRs) |
| `state` | `"open"` \| `"closed"` \| `"all"` | `"open"` | Filter PR state during batch scan or historical audits |
| `telemetry_dir` | `string` (path) | `$REVIEW_ROADMAP_PRS_DATA_DIR`, `$XDG_DATA_HOME/review-roadmap-prs`, or `~/.local/share/review-roadmap-prs` | Destination for `pr_evaluations.jsonl` and immutable PR `snapshots/` |
| `config` | `string` (path) | Base-branch `.review-roadmap-prs.json` | Explicit JSON config file overriding repository defaults |
| `minimum_required_effort` | `"low"` \| `"medium"` \| `"high"` \| `"xhigh"` \| `"none"` | `"high"` | Pre-flight guard preventing Layer 4 from running below the required reasoning effort (alias: `require_effort`) |
| `scripts_dir` | `string` (path) | Auto-resolved | Explicit path to `scripts/` directory if running outside standard plugin or skill locations |

---

## Starter `.review-roadmap-prs.json`

Copy [`examples/review-roadmap-prs.json`](../examples/review-roadmap-prs.json) to `.review-roadmap-prs.json` in your repository's default branch and adjust as needed:

```json
{
  "roadmap_file": "ROADMAP.md",
  "roadmap_policy": "reject",
  "exempt_labels": [
    "roadmap-exempt",
    "dependencies",
    "security",
    "release"
  ],
  "exempt_author_associations": [
    "OWNER",
    "MEMBER"
  ],
  "contributing_file": "CONTRIBUTING.md",
  "roadmap_heading_regex": "^###\\s+([0-9]+\\.[0-9]+|[A-Z][0-9]+)\\s+(.+)$",
  "roadmap_id_field_regex": "Roadmap\\s+Item\\s+ID\\s*:\\**\\s*`?([0-9]+\\.[0-9]+|[A-Z][0-9]+)`?",
  "protected_patterns_extra": [],
  "dependency_patterns_extra": [],
  "suspicious_code_extra": [],
  "suspicious_code_ignore_paths": [],
  "disable_default_suspicious_patterns": false,
  "score_thresholds": {
    "merge_candidate": 85,
    "needs_work": 55
  },
  "laya_thresholds": {
    "toxic": 0.85,
    "spam": 0.92,
    "jailbreak": 0.90,
    "prompt_injection": 0.90
  }
}
```

---

## `.review-roadmap-prs.json` Schema

Loaded safely from `origin/<default_branch>:.review-roadmap-prs.json` via `git show` (never from untrusted PR branches), or via explicit `config` / `--config`. Partial JSON configs deep-merge with defaults.

| Key | Type / Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `roadmap_file` | `string` | `"ROADMAP.md"` | Path to the roadmap file on the default branch |
| `roadmap_policy` | `"skip"` \| `"reject"` \| `"reject-and-close"` | `"skip"` | Layer 1 handling for off-roadmap, invalid, parked, or completed items |
| `exempt_labels` | `string[]` | `["roadmap-exempt", "dependencies", "security", "release"]` | PR labels exempt from strict off-roadmap rejection (and protected against `close_pr.py`) |
| `exempt_author_associations` | `string[]` | `["OWNER", "MEMBER"]` | GitHub author associations exempt from strict Layer 1 off-roadmap rejection (skipped in batch scans; audited normally when targeted via `--pr`). Override with `--no-exempt-maintainers` |
| `contributing_file` | `string` | `"CONTRIBUTING.md"` | Contributor guide path linked in off-roadmap rejection comments |
| `roadmap_heading_regex` | `string` (regex) | `^###\s+([0-9]+\.[0-9]+\|[A-Z][0-9]+)\s+(.+)$` | Regex extracting `(item_id, title)` from `ROADMAP.md` headings. In addition, `collect_pr_signals.py` automatically parses compact `- **B1**` / `* **B1**` bullet items and `\| B1 \|` Markdown table rows as a built-in backlog fallback |
| `roadmap_id_field_regex` | `string` (regex) | ``Roadmap\s+Item\s+ID\s*:\**\s*`?([0-9]+\.[0-9]+\|[A-Z][0-9]+)`?`` | Regex extracting the declared roadmap item ID from the PR description (HTML comments stripped first) |
| `protected_patterns_extra` | `string[]` (regexes) | `[]` | Additional file path patterns that trigger Layer 1 `SECURITY_HOLD` |
| `dependency_patterns_extra` | `string[]` (regexes) | `[]` | Additional dependency manifest patterns flagged in signals & Layer 4 prompts |
| `suspicious_code_extra` | `string[]` (regexes) | `[]` | Additional added-line diff patterns that trigger Layer 1 `SECURITY_HOLD` |
| `suspicious_code_ignore_paths` | `string[]` (regexes) | `[]` | File path patterns exempt from suspicious runtime primitive checks |
| `disable_default_suspicious_patterns` | `boolean` | `false` | Disable built-in suspicious runtime primitive patterns when `true` |
| `score_thresholds` | `{merge_candidate: int, needs_work: int}` | `{"merge_candidate": 85, "needs_work": 55}` | Minimum total scores (out of 100) for `MERGE_CANDIDATE` (also requires 0 blockers and CI `PASS`) and `NEEDS_WORK` |
| `laya_thresholds` | `{toxic, spam, jailbreak, prompt_injection: float}` | `{"toxic": 0.85, "spam": 0.92, "jailbreak": 0.90, "prompt_injection": 0.90}` | Probability thresholds for Layer 2 `laya-mlx` System 1 guardrail flags on PR descriptions |

---

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `REVIEW_ROADMAP_PRS_DATA_DIR` | `$XDG_DATA_HOME/review-roadmap-prs` or `~/.local/share/review-roadmap-prs` | Storage directory for `pr_evaluations.jsonl` and `snapshots/` (overridden by `telemetry_dir` / `--telemetry-dir`) |
| `LAYA_PYTHON` | Auto-discovered (`sys.executable`, `~/.pyenv`, `PATH`) | Python interpreter containing `laya_mlx` for Layer 2 Apple Silicon scanning |
| `REVIEW_ROADMAP_PRS_SCRIPTS_DIR` | Auto-resolved (`__file__`, `~/.gemini/config/plugins/bnc/scripts`, or legacy skill paths) | Override scripts directory inside workflow runners |
| `GH_TOKEN` / `GITHUB_TOKEN` | `gh auth login` session | GitHub API authentication for `gh` CLI and REST fallback (used in CI / GitHub Actions) |
