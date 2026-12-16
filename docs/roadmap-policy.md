# Roadmap Policy & Escape Hatches

`bnc` (Blessing, Not Curse) enforces `ROADMAP.md` alignment deterministically at Layer 1 before fetching PR diffs, approving CI, or spending LLM tokens.

## `ROADMAP.md` ↔ PR Template Matching

`scripts/collect_pr_signals.py` parses `ROADMAP.md` from the default branch (`origin/<default_branch>`) using `roadmap_heading_regex` plus a built-in fallback for compact backlog items (`- **B1**` bullets or `| B1 |` table rows):

```markdown
### 1.1 ⬜ Structured Configuration File Support
#### Proposal
Load typed YAML/JSON configuration from `--config` with environment-variable overrides.
#### Acceptance Criteria
- [ ] CLI `--config` flag parses valid config files and rejects unknown keys.

## Backlog
- **B1** ⬜ Add CSV output formatter to CLI status command
- **B2** ✅ (2026-11-15) Document release branching workflow
```

Contributors link their PR in `.github/pull_request_template.md`:

```markdown
## Roadmap Item

- **Roadmap Item ID:** 1.1
- **AI Agent / Model Used:** Antigravity / Gemini
```

**Matching order (`match_roadmap_item`):**
1. **PR template field (`Roadmap Item ID:`):** HTML comments are stripped first. If an ID is declared and exists in `ROADMAP.md`, it matches (`template_field`); if the declared ID does not exist in `ROADMAP.md`, it immediately flags `invalid_template_id`.
2. **Fallback scan:** If the template field is blank or absent, `collect_pr_signals.py` scans the PR **title**, then **branch name**, then **PR body** for a valid roadmap item ID.

Status icons recognized on headings: `⬜` (`todo`), `🟨` (`in_progress`), `✅` (`done`), `⏸️` (`parked`). On compact backlog fallback lines (`- **B1**` / `| B1 |`), `✅` maps to `done`, `⏸️` maps to `parked`, and all others default to `todo`.

---

## Policy Modes (`roadmap_policy`)

Configure repository-wide in `.review-roadmap-prs.json` (`roadmap_policy`) or override per run with `--roadmap-policy` / `roadmap_policy`:

| Mode | Unmapped, Invalid ID, Parked (`⏸️`), or Done (`✅`) Open PRs | CI & LLM Cost | Labels & PR State |
| :--- | :--- | ---: | :--- |
| `skip` *(default)* | Unmapped PRs are omitted from batch scans (`skipped_prs`); ad-hoc fixes can still be audited when targeted via `--pr`. *(Open PRs citing already-`✅` items still hard-reject at `layer1_static`.)* | Minimal | None unless targeted |
| `reject` | **Layer 1 fast-path `REJECT` (`0 / 100`)**. Skips `/files`, `/commits`, `/check-runs`, `laya-mlx`, and LLM calls. With `post_comment: true` / `--post-comment`, posts an explanation linking `ROADMAP.md` and `CONTRIBUTING.md`. | **0 CI mins · 0 LLM tokens** | `ai-reviewed`, `ai-review:reject`, `ai-review:off-roadmap` |
| `reject-and-close` | Same as `reject`, plus marks `recommended_action: "close"` and closes the PR after the explanation comment succeeds. **Requires explicit `allow_close: true` / `--allow-close` on that run** (without it, behaves like `reject` as a safe dry-run preview without closing). | **0 CI mins · 0 LLM tokens** | Same + `state=closed` (when `allow_close` is enabled) |

---

## Escape Hatches & Batch vs. Targeted Behavior

> **How legitimate drive-by fixes bypass strict rejection:** When `roadmap_policy` is `reject` or `reject-and-close`, urgent bugfixes, security patches, dependency updates, or documentation fixes that sit outside `ROADMAP.md` can bypass Layer 1 rejection as soon as a maintainer attaches the `roadmap-exempt` label (or `security`, `dependencies`, `release` — configurable via `exempt_labels`).

- **Exempt Labels (`exempt_labels`):** Off-roadmap PRs carrying any configured exempt label are never rejected or closed by Layer 1 policy (`close_pr.py` also re-checks live labels immediately before closing).
- **Maintainer Association Exemption (`exempt_author_associations`):** PRs opened by authors with an exempt GitHub association (default: `OWNER`, `MEMBER`) are exempt from strict Layer 1 off-roadmap rejection regardless of whether the PR is human- or AI-authored. Pass `no_exempt_maintainers: true` / `--no-exempt-maintainers` to test strict rejection on your own PRs.
- **Batch Scan vs. Targeted `--pr`:**
  - **Batch scan (no `--pr`):** Bot PRs (`*[bot]`, `dependabot`), unmapped PRs under `policy: "skip"`, and off-roadmap PRs exempted by `exempt_labels` or `exempt_author_associations` are recorded in `skipped_prs` and skipped.
  - **Targeted review (`--pr <N>` / `pr: <N>`):** Non-bot PRs that evaluate to `skip` (including exempt off-roadmap PRs) are **not** skipped — they proceed into Layers 1B–4 for full review. *(Bot PRs are always skipped.)*
  - PRs that *do* map to a valid open roadmap item have no policy violation and are audited normally in both batch and targeted runs (including `OWNER` / `MEMBER` PRs).
- **Base-Branch Pinning:** `ROADMAP.md`, `.github/pull_request_template.md`, and `.review-roadmap-prs.json` are read from `origin/<default_branch>` via `git show`, so a PR cannot edit `ROADMAP.md` or config files on its branch to approve itself.

---

## Sample Automated Off-Roadmap Rejection Comment

Rendered by [`scripts/comment_renderer.py`](../scripts/comment_renderer.py) when `--post-comment` / `post_comment: true` is enabled under `roadmap_policy: reject`:

```markdown
<!-- review-roadmap-prs:sha=abc123... -->
### 🚧 Automated Roadmap Policy Gate — `REJECT` (`0 / 100`)

| Field | Value |
|---|---|
| **Audited Commit** | `abc123def456` (head SHA verified) |
| **Roadmap Item** | `UNMAPPED` *(no matching roadmap item)* |
| **Roadmap Policy Mode** | `reject` |
| **Contributor** | `@contributor` (`NONE`) |
| **Review Pipeline** | `review-roadmap-prs` (Layer 1 Roadmap Policy Gate) |

#### Defense & CI Gates
- **Layer 1 (Roadmap Policy):** ❌ Blocked — PR does not reference any item in ROADMAP.md (strict roadmap policy active).
- **Layer 2 (`laya-mlx` Guardrail):** ⏭️ Skipped *(zero compute spent on off-roadmap PR)*
- **Layer 3 (GitHub Actions CI):** ⏭️ Skipped *(no CI workflows approved or awaited)*
- **Layer 4 (System 2 LLM Review):** ⏭️ Skipped *(0 LLM tokens spent)*
```

The rendered comment concludes with instructions to add `- **Roadmap Item ID:** <item-id>` from `ROADMAP.md` or request an exempt label (`roadmap-exempt`, `dependencies`, `security`, `release`), followed by a collapsible telemetry table.
