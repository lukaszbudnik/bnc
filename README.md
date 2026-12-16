# bnc — Blessing, Not Curse

**Turn the flood of AI-generated pull requests from a maintainer burden into free engineering power.**

Many open-source maintainers call AI-generated PRs a curse. If you're one of them, you're looking at it from the wrong angle. The problem isn't the flood of PRs — it's the review process.

Other engineers are spending *their* tokens to implement *your* `ROADMAP.md`. Use it to your advantage.

`bnc` is a 4-layer dual-process PR triage and adversarial review pipeline that lets you accept the blessing and filter the noise for **$0**:

* **Filter noise in milliseconds ($0 cost):** Off-roadmap PRs, deleted or skipped tests, suspicious `exec`/`eval` primitives, and prompt injections stop deterministically at Layer 1 — **0 CI minutes, 0 LLM tokens**.
* **Zero-trust by design:** Untrusted PR branches are never checked out locally. `ROADMAP.md` and `.review-roadmap-prs.json` are pinned to `origin/<default_branch>` (so a PR cannot edit the roadmap to approve itself), and CI approvals are TOCTOU SHA-pinned against force-push attacks.
* **Save deep review for PRs that earn it:** Only contributions that clear static gates and GitHub Actions CI reach Layer 4, where four specialized adversarial auditors inspect the diff in parallel and post a scored, SHA-pinned verdict.

---

## Quick Start

> **Two ways to run:** **Layers 1–3** run anywhere as zero-dependency Python 3.9+ CLIs (terminal, cron, or GitHub Actions) with **0 LLM tokens** — see [Standalone CLI & GitHub Actions](docs/standalone-cli.md). **Layer 4** parallel adversarial review uses Antigravity primitives and needs to be run as an Antigravity skill below (support for other AI frameworks planned for the future - contributions most welcomed).

**Prerequisites:** Python **3.9+**, authenticated [GitHub CLI (`gh`)](https://cli.github.com/), and Antigravity (reasoning effort set to **High** or **Extra High**) for Layer 4.

1. **Install `bnc` as a global Antigravity skill:**
   ```bash
   git clone https://github.com/lukaszbudnik/bnc.git ~/projects/bnc
   ln -s ~/projects/bnc ~/.gemini/config/skills/bnc
   ```

2. **Run a safe, read-only dry run** (inside your target repo, or pass any full GitHub PR URL):
   ```text
   Review PR #123 using bnc with roadmap_policy: reject.
   ```
   *Comments, labels, PR closing, and fork CI approvals are **off by default**. When you're ready to go live, add `approve_ci: true, post_comment: true`.*

Starter templates (`ROADMAP.md`, `.github/pull_request_template.md`, `.review-roadmap-prs.json`) are ready to copy from [`examples/`](examples/).

---

## How It Works: Dual-Process PR Triage

Modeled on dual-process cognition (**System 1** fast screening vs. **System 2** deliberative reasoning), `bnc` separates cheap deterministic verification from CI execution and multi-agent LLM review:

* **System 1 (Layers 1–2 · 0 CI mins · 0 LLM tokens):** Enforces `ROADMAP.md` alignment, runs multi-language static anti-tamper checks (Go, Java/Kotlin, Python, JS/TS, Rust), scores PR template compliance and author hygiene (**10 pts**), and optionally runs a local Apple Silicon `laya-mlx` prompt-injection guardrail.
* **System 2 (Layers 3–4 · 90 pts):** Reserved strictly for PRs that clear System 1 — SHA-pinned GitHub Actions CI followed by **4 parallel adversarial auditors** (Spec, Compat & Safety, Code Quality, Tests) and a feedback synthesizer combining Layer 1B + Layer 4 into a **100-point** verdict.

```mermaid
flowchart TD
    PR(["Incoming Pull Request"]) --> Bot{"Bot, Exempt Label,<br/>or Maintainer?"}
    Bot -- Yes --> Skip(["SKIP<br/>(or normal review if targeted)"])
    Bot -- No --> L1A

    subgraph S1 ["System 1: Fast-Fail Gates (0 CI mins · 0 LLM tokens)"]
        direction TB
        L1A{"Layer 1A: Roadmap Policy<br/>Valid open ROADMAP.md item on base branch?"}
        L1B{"Layer 1B: Static Anti-Tamper & Hygiene (10 pts)<br/>Protected paths · test weakening · exec/unsafe · regex<br/>Scores: Template (5) + Author (5)"}
        L2{"Layer 2: laya-mlx Guardrail (Optional, Apple Silicon)<br/>0-generation jailbreak / injection / toxic / spam scan"}
        L1A -- "Valid Open Item" --> L1B
        L1B -- Clean --> L2
    end

    L1A -- "Off-roadmap / Invalid / Parked / Done" --> Rej1(["REJECT (0 / 100)<br/>Comment · Labels · Optional Close"])
    L1B -- Hit --> Hold1(["SECURITY_HOLD / REJECT (0 / 100)"])
    L2 -- "High-confidence Attack" --> Hold2(["SECURITY_HOLD (0 / 100)"])

    L2 -- "Clean / Unavailable" --> L3{"Layer 3: SHA-Pinned GitHub Actions CI<br/>PASS · watch PENDING · approve ACTION_REQUIRED"}
    L3 -- Fail --> RejCI(["REJECT (0 / 100)"])

    subgraph L4 ["Layer 4: System 2 Parallel Adversarial Review (90 pts)"]
        direction TB
        FanOut(("Parallel<br/>Dispatch"))
        A1["Spec Auditor<br/>(25 pts)"]
        A2["Compat & Safety Breaker<br/>(25 pts)"]
        A3["Code Quality Auditor<br/>(20 pts)"]
        A4["Test Auditor<br/>(20 pts)"]
        Synth["Feedback Synthesizer<br/>Deduplicates findings & combines 10 + 90 pts"]

        FanOut --> A1
        FanOut --> A2
        FanOut --> A3
        FanOut --> A4
        A1 --> Synth
        A2 --> Synth
        A3 --> Synth
        A4 --> Synth
    end

    L3 -- PASS --> FanOut
    Synth --> Verdict(["Total Score (100 pts)<br/>MERGE_CANDIDATE ≥ 85 (0 blockers, CI PASS) · NEEDS_WORK 55–84 · REJECT &lt; 55"])
```

---

## What Maintainers Actually See

<details>
<summary><strong>Example 1: Layer 1 Off-Roadmap Rejection Comment (0 CI mins · 0 LLM tokens)</strong></summary>

Posted automatically under `roadmap_policy: reject` with `post_comment: true` (deduplicated per commit SHA via an embedded HTML marker):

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

*Legitimate bug fixes or docs PRs can bypass strict roadmap rejection via the `roadmap-exempt` label — see [Roadmap Policy & Escape Hatches](docs/roadmap-policy.md).*

</details>

<details>
<summary><strong>Example 2: Protected-File Hold → Full Parallel Audit (<code>lukaszbudnik/yosoy#131</code>)</strong></summary>

On [`lukaszbudnik/yosoy#131`](https://github.com/lukaszbudnik/yosoy/pull/131) (Roadmap Item `1.4` — multi-arch Docker builds & supply-chain security):

1. **Pass 1 (Default fail-fast):** Layer 1 detected edits to `Dockerfile` and three `.github/workflows/*.yml` files, stopped immediately with **`SECURITY_HOLD (0 / 100)`** (0 System 2 tokens spent), posted a SHA-pinned notice, and applied `ai-review:security-hold`.
2. **Pass 2 (After maintainer inspection with `audit_all: true`):** Re-running with `audit_all: true` downgraded the protected-file hold to an advisory and dispatched all 4 parallel Layer 4 auditors, scoring the PR **`91 / 100 (MERGE_CANDIDATE)`** with **0 blocking issues** and 5 optional polish suggestions — then updated the label to `ai-review:merge-candidate` and archived immutable telemetry.

See the full walkthrough in [Security Gates, Scoring & Auditability](docs/security-and-gates.md).

</details>

---

## Key Parameters

Common parameters passed to [`scripts/review_workflow.py`](scripts/review_workflow.py) via Antigravity chat or `run_workflow` args:

| Parameter | Default | What it does |
| :--- | :--- | :--- |
| `pr` | *all open PRs* | Review a single PR number instead of scanning all open PRs |
| `roadmap_policy` | Repo config or `"skip"` | Off-roadmap handling: `"skip"`, `"reject"`, or `"reject-and-close"` |
| `approve_ci` | `false` | SHA-pinned approval of `ACTION_REQUIRED` CI for first-time forks |
| `post_comment` | `false` | Post a SHA-pinned scorecard comment and apply verdict labels |
| `audit_all` | `false` | Downgrade Layer 1 static / Layer 3 CI holds to advisories after manual inspection |
| `allow_close` | `false` | Required safety opt-in to close PRs under `roadmap_policy: "reject-and-close"` |

*See [Configuration Reference](docs/configuration.md) for all 15 workflow parameters, the `.review-roadmap-prs.json` schema, and environment variables.*

---

## Documentation

| Guide | What's inside |
| :--- | :--- |
| [Roadmap Policy & Escape Hatches](docs/roadmap-policy.md) | `skip` / `reject` / `reject-and-close` matrix, exempt labels, base-branch pinning, full rejection comment |
| [Security Gates, Scoring & Auditability](docs/security-and-gates.md) | Multi-language static gates, 100-point rubric, `yosoy#131` walkthrough, TOCTOU SHA pinning, snapshots & telemetry |
| [Standalone CLI & GitHub Actions](docs/standalone-cli.md) | Running Layers 1–3 outside Antigravity (terminal, cron, ready-to-use GitHub Actions YAML) & runtime matrix |
| [Configuration Reference](docs/configuration.md) | Starter templates, all 15 workflow parameters, `.review-roadmap-prs.json` schema, environment variables |

---

## Development & Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).