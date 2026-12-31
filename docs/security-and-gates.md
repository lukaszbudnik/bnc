# Security Gates, Scoring & Auditability

`bnc` (Blessing, Not Curse) combines deterministic Layer 1 security/hygiene gates, optional Layer 2 local guardrails, SHA-pinned Layer 3 CI checks, and a 100-point Layer 1B + Layer 4 scoring rubric.

## Multi-Language Static Gates (Layer 1B)

[`scripts/config_loader.py`](../scripts/config_loader.py) ships built-in deterministic patterns for **Go, Java/Kotlin, Python, TypeScript/JavaScript, and Rust**:

| Gate | Verdict | Default Patterns / Rules |
| :--- | :--- | :--- |
| **Protected Files** | `SECURITY_HOLD` | `.github/**`, `Dockerfile*`, `docker-entrypoint*`, `*.sh`, `Makefile`, `gradlew*`, `gradle/wrapper/**`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.agent*`, `.review-roadmap-prs.json` |
| **Test Tampering** | `REJECT` | Net deletion of test functions, net assertion removals (`>2`), deleting an existing test file, or adding skip annotations (`t.Skip`, `@Disabled`, `@Ignore`, `@pytest.mark.skip`, `@pytest.mark.xfail`, `@unittest.skip`, `it.skip`, `#[ignore]`) |
| **Suspicious Runtime Primitives** | `SECURITY_HOLD` | `os/exec`, `exec.Command`, `sys/unix`, `syscall.`, `unsafe.Pointer`, `Runtime.getRuntime().exec`, `ProcessBuilder`, `subprocess.(Popen\|run\|call\|check_output)`, `os.system`, `child_process`, `std::process::Command`, `unsafe {`, `eval(`, `new Function(`. Use `suspicious_code_ignore_paths` in `.review-roadmap-prs.json` to allow legitimate wrappers in specific paths. |
| **Regex Prompt Injections** | `SECURITY_HOLD` | Score-override and instruction-override phrases in PR titles, descriptions, or diffs |

---

## Scoring Rubric (100 Points Total)

Every PR that clears Layers 1–3 is scored out of **100 points** (`10 pts` deterministic in Layer 1B + `90 pts` parallel adversarial review in Layer 4):

| Layer | Category | Weight | Exact Scoring Criteria (`collect_pr_signals.py` & `review_workflow.py`) |
| :--- | :--- | ---: | :--- |
| **Layer 1B** | **Template Compliance** | **5 pts** | When `.github/pull_request_template.md` exists on the default branch: `+1` `Roadmap Item ID:` field, `+1` `AI Agent / Model Used:` field, `+1` `## Summary` (≥ 30 chars), `+1` `## Backward Compatibility` with ≥ 1 checked `- [x]` box, `+1` `## Verification Checklist` with ≥ 3 checked `- [x]` boxes. *(Fallback when no repo template exists: `+2` body ≥ 80 chars, `+2` mentions testing/verification, `+1` mentions compatibility/breaking/migration.)* |
| **Layer 1B** | **Author Hygiene** | **5 pts** | Capped at 5 pts: **Account age (`0–1`):** `+1` if ≥ 180 days (`< 7` days adds `NEW_ACCOUNT_<N>D` risk flag). **Track record (`0–2`):** `+2` for `OWNER`/`MEMBER`/`COLLABORATOR`/`CONTRIBUTOR` or ≥ 3 non-fork repos in the repo's primary language; else `+1` for ≥ 1 same-language repo or ≥ 5 public repos. **Commit/title hygiene (`0–2`):** `+2` if PR title or all commit subjects follow Conventional Commits (`feat`, `fix`, `perf`, `docs`, `refactor`, `test`, `ci`, `build`, `chore`); else `+1` if ≤ 5 commits with a non-empty title. |
| **Layer 4** | **Spec & Acceptance (`ROADMAP.md`)** | **25 pts** | Verifies every Proposal bullet and Acceptance Criteria checkbox in `ROADMAP.md` is genuinely implemented across all relevant modules (no stubs or silent omissions). |
| **Layer 4** | **Backward-Compat & Safety** | **25 pts** | Adversarial check against `AGENTS.md` / `CONTRIBUTING.md` and existing callers for config/API/schema regressions, error-path resource cleanup, concurrency/data races, and security edge cases. |
| **Layer 4** | **Implementation Quality & Design** | **20 pts** | Evaluates idiomatic style, minimal diff footprint, shared abstractions (penalizing copy-paste bloat, dead code, or over-engineering), algorithmic/I/O efficiency, and maintainability. |
| **Layer 4** | **Test Quality** | **20 pts** | Verifies tests exercise real behavior, failure paths, backward compatibility, cross-component parity, and concurrency rather than shallow happy-path/mock-only assertions. |
| **Total** | **Combined Score** | **100 pts** | `Template (5) + Author (5) + Spec (25) + Compat (25) + Quality (20) + Test (20)` |

### Verdict Thresholds & Gate Rules

| Verdict | Label | Condition |
| :--- | :--- | :--- |
| **`MERGE_CANDIDATE`** | `ai-review:merge-candidate` | Total score **≥ `85`** (`score_thresholds.merge_candidate`) **AND `0` blocking issues AND CI `PASS`** |
| **`NEEDS_WORK`** | `ai-review:needs-work` | Total score **`55–84`** (`score_thresholds.needs_work`), **or** score ≥ `85` with ≥ 1 blocking issue or non-`PASS` CI (e.g. `NO_CHECKS`) |
| **`REJECT`** | `ai-review:reject` | Total score **`< 55`**, **or** hard gate from `layer1_roadmap_policy` (also applies `ai-review:off-roadmap`), `layer1_static` (test tampering or open PR for a `done` item), or `layer3_github_ci` (CI `FAIL`) |
| **`SECURITY_HOLD`** | `ai-review:security-hold` | Hard gate from `layer1_static` (protected files, suspicious primitives, regex prompt injection), `layer2_laya_mlx` (PR-body attack), or `layer3_github_ci` (`ACTION_REQUIRED` when `approve_ci: false`) |

---

## Handling Intentional Protected-File PRs (`SECURITY_HOLD` → `audit_all: true`)

Legitimate roadmap PRs occasionally need to modify protected paths — for example, container, build, or release-pipeline work touching `Dockerfile` and `.github/workflows/*`. By default, Layer 1 stops the pipeline with `SECURITY_HOLD` so a maintainer inspects those files before any System 2 LLM tokens are spent.

### Real-World Walkthrough: [`lukaszbudnik/yosoy#131`](https://github.com/lukaszbudnik/yosoy/pull/131)

Roadmap Item `1.4` (*multi-arch Docker builds & supply-chain security*) intentionally modifies `Dockerfile` and three GitHub Actions workflows.

1. **Pass 1 — Default fail-fast audit (invoked from another workspace via full PR URL):**
   ```text
   Review PR https://github.com/lukaszbudnik/yosoy/pull/131 using bnc with approve_ci: true, post_comment: true, roadmap_policy: reject, and telemetry_dir: /path/to/experiment-data.
   ```
   - Layer 1 detects edits to `Dockerfile`, `.github/workflows/docker-image.yml`, `.github/workflows/docker-publish.yml`, and `.github/workflows/release.yml`.
   - The pipeline short-circuits with **`SECURITY_HOLD` (`0 / 100`, `0` System 2 LLM tokens)**, posts a SHA-pinned warning comment, and applies `ai-review:security-hold`.

2. **Pass 2 — Maintainer-approved full System 2 review (`audit_all: true`):**
   After inspecting the protected files and confirming the edits are intentional, re-run with `audit_all: true`:
   ```text
   I reviewed all the protected files — proceed with the review of https://github.com/lukaszbudnik/yosoy/pull/131 using audit_all: true.
   ```
   - `audit_all: true` downgrades `layer1_static` and `layer3_github_ci` hard gates to non-blocking `gate_advisories` and executes all **4 parallel System 2 adversarial auditors** + the `flash` feedback synthesizer. *(It never bypasses `layer1_roadmap_policy` or `layer2_laya_mlx` prompt-injection hard gates.)*
   - In the `yosoy#131` session, Layer 4 scored the PR **`91 / 100` (`MERGE_CANDIDATE`)** with **0 blocking issues** and 5 optional polish suggestions, updated the PR label from `ai-review:security-hold` to `ai-review:merge-candidate`, and recorded full telemetry.
   - Because Pass 1 already posted a `SECURITY_HOLD` comment for the same commit SHA, [`scripts/post_pr_comment.py`](../scripts/post_pr_comment.py) deduplicates by default; pass `--force` to append the full scorecard comment while preserving both entries chronologically in the PR timeline.

---

## Auto-Merge (Opt-In)

`auto_merge: true` (CLI: [`scripts/merge_pr.py`](../scripts/merge_pr.py) `--allow-merge`) turns a `MERGE_CANDIDATE` verdict into a merge. It is **off by default**, applies to every contributor (including maintainers), and requires `post_comment: true` so each merge leaves a SHA-pinned scorecard on the PR.

| Guard | Rule |
| :--- | :--- |
| **Verdict** | `MERGE_CANDIDATE` only (score ≥ 85, 0 blockers, CI `PASS`) with no hard gate |
| **No downgraded gates** | Refused when `audit_all` produced any `gate_advisories` |
| **TOCTOU** | Live `head.sha` must equal the audited SHA; the SHA is also sent to the merge API |
| **Labels** | Refused with an exempt label (`exempt_labels`) or `do-not-merge` / `hold` / `wip` |
| **Draft / state** | PR must be open and not a draft |
| **CI** | Re-checked on the audited SHA: no failed or running check runs |
| **Branch protection** | Requires GitHub `mergeable_state: clean`. `bnc` never approves reviews, uses admin override, or bypasses protection |

**Merge method:** GitHub exposes which methods a repository allows, not a preferred one. `bnc` uses `merge` if allowed, else `squash`, else `rebase`; pass `merge_method` to override (refused if the repo disabled it).

**Branch deletion:** follows the repository's *Automatically delete head branches* setting. GitHub applies that setting to API merges too, so when it is on the branch is deleted regardless; `delete_branch: false` cannot prevent it (the result reports `cannot_override_repo_setting`). `delete_branch: true` explicitly deletes same-repo head branches when the repo setting is off (never forks or the default branch).

The outcome is returned as `merge_result` in the workflow output and written to the snapshot's `review_result.json`.

---

## Security & Auditability Guarantees

1. **Zero Local Code Execution:** Diffs are fetched via GitHub REST / `gh api` only. Untrusted PR branches are never checked out or executed locally.
2. **TOCTOU SHA Pinning:** [`scripts/approve_and_watch_ci.py`](../scripts/approve_and_watch_ci.py), [`scripts/close_pr.py`](../scripts/close_pr.py), and [`scripts/merge_pr.py`](../scripts/merge_pr.py) re-verify the live `head.sha` immediately before mutating GitHub state, aborting with exit code `2` if a force-push happens mid-audit.
3. **SHA-Pinned Chronological Comments:** [`scripts/post_pr_comment.py`](../scripts/post_pr_comment.py) embeds `<!-- review-roadmap-prs:sha=<full_sha> -->` so repeated audits on the same commit deduplicate while new commits preserve full review score history.
4. **Immutable Snapshots & JSONL Telemetry:** Every run archives `pr_metadata.json`, `pr.diff`, `signals.json`, `review_result.json`, and `review_comment.md` under `snapshots/<owner>__<repo>/pr-<N>__<sha12>/` and appends timing/score records to `pr_evaluations.jsonl`.
