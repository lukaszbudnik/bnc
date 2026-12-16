"""Shared comment synthesis prompt & Markdown renderer for review-roadmap-prs."""

import datetime as dt

SYNTHESIS_SCHEMA = {
    "type": "object",
    "properties": {
        "deduplicated_blockers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "priority": {"type": "string"},
                    "title": {"type": "string"},
                    "location": {"type": "string"},
                    "problem": {"type": "string"},
                    "how_to_fix": {"type": "string"},
                },
                "required": ["priority", "title", "location", "problem", "how_to_fix"],
            },
        },
        "recommended_improvements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "location": {"type": "string"},
                    "guidance": {"type": "string"},
                },
                "required": ["title", "location", "guidance"],
            },
        },
        "verification_steps": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["deduplicated_blockers", "recommended_improvements", "verification_steps"],
}


def build_synthesis_prompt(cand, out, build_hint=""):
    """Build an injection-safe prompt to deduplicate parallel reviewer output into contributor guidance."""
    item = cand.get("roadmap_item") or {"id": "UNMAPPED", "title": "Unmapped"}
    raw_blockers = out.get("blocking_issues") or []
    raw_opts = out.get("optimization_suggestions") or []
    advisories = out.get("gate_advisories") or []
    cat_notes = out.get("category_notes") or {}
    tmpl_notes = (cand.get("template_compliance") or {}).get("notes") or []

    lines = [
        "You are a senior maintainer synthesizing feedback from 4 independent parallel PR reviewers "
        "(Spec, Backward-Compat/Safety, Implementation Quality, Test Quality) into a crisp, "
        "non-repetitive, actionable GitHub PR review comment for the contributor (human or AI coding agent).",
        "",
        f"PR #{out['number']}: {cand.get('title', '')}",
        f"Roadmap Item: {item.get('id')} — {item.get('title', '')}",
        f"Decision: {out['decision']} ({out['total_score']} / 100) | CI: {out['ci']}",
        f"Template Score: {out['template_score']} / 5 | Template Notes: {tmpl_notes}",
        f"Static Gate Advisories: {advisories}",
        *([f"Repository Build / Verification Tooling: {build_hint}"] if build_hint else []),
        "",
        "Category Summaries:",
        f"- Spec ({out['spec_score']}/25): {cat_notes.get('spec', '')}",
        f"- Compat/Safety ({out['compat_score']}/25): {cat_notes.get('compat', '')}",
        f"- Code Quality ({out['code_quality_score']}/20): {cat_notes.get('code_quality', '')}",
        f"- Tests ({out['test_score']}/20): {cat_notes.get('test', '')}",
        "",
        f"Raw Blocking Issues ({len(raw_blockers)} — contains duplicates across parallel reviewers):",
    ]
    for i, b in enumerate(raw_blockers, 1):
        lines.append(f"{i}. {b}")

    lines.append("")
    lines.append(f"Raw Optimization Suggestions ({len(raw_opts)}):")
    for i, s in enumerate(raw_opts, 1):
        lines.append(f"{i}. {s}")

    lines.extend(
        [
            "",
            "Strict Synthesis Rules:",
            "1. DEDUPLICATE overlapping items in Raw Blocking Issues: merge repeated reports of the same root issue into ONE crisp entry. NEVER invent issues not present above, and NEVER drop any distinct defect.",
            "2. Assign priority 'P0' for security/SSRF/DoS/runtime-breakage/broken-CI/missing-core-spec defects, and 'P1' for missing tests, stale/wrong docs, validation edge cases, or PR template gaps.",
            "3. Preserve exact file:line references and concrete symbols/APIs/flags mentioned by reviewers in `location`, `problem`, and `how_to_fix`.",
            "4. If Template Score < 5 (missing PR template sections), include a P1 blocker to fill out `.github/pull_request_template.md` completely.",
            "5. If CI is `NO_CHECKS` (e.g. stacked on another branch), note retargeting/rebasing onto the target branch once the base PR merges inside `verification_steps` or a P1 note if appropriate, without changing the score.",
            "6. In `how_to_fix`, give concrete, directly implementable engineering instructions (what code/test/doc change to make).",
            "7. In `recommended_improvements`, list deduplicated non-blocking code-quality/design/idiomatic improvements (skip points already completely covered by a blocker unless they add concrete refactoring/performance guidance).",
            "8. In `verification_steps`, provide 2-4 specific, copy-pasteable verification commands or checks strictly matching the repository's actual build tooling above (never suggest Maven `mvn` on a Gradle repo or vice versa).",
            "9. Keep wording concise, objective, and constructive — optimized for both human contributors and AI agents to execute step by step.",
        ]
    )
    return "\n".join(lines)


def ci_mode_label(ci_overall, ci_mode):
    if ci_overall == "PASS":
        if ci_mode == "approved_and_watched":
            return "✅ `PASS` *(approved first-time contributor runs & awaited completion)*"
        if ci_mode == "watched_existing":
            return "✅ `PASS` *(already triggered — awaited in-flight completion)*"
        return "✅ `PASS` *(already ran — no manual approval needed)*"
    if ci_overall == "ACTION_REQUIRED":
        return "⏸️ `ACTION_REQUIRED` *(first-time contributor awaiting CI approval)*"
    if ci_overall == "PENDING":
        return "⏳ `PENDING` *(CI still running)*"
    if ci_overall == "FAIL":
        return "❌ `FAIL` *(required CI check(s) failed)*"
    if ci_overall == "SKIPPED_OFF_ROADMAP":
        return "⏭️ Skipped *(no CI approved or awaited on off-roadmap PR)*"
    return f"ℹ️ `{ci_overall}`"


def _fmt_sec(sec_val):
    sec = max(0, int(round(float(sec_val))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


def _render_telemetry_details(cand, out, run_id, evaluated_at_utc=None):
    full_sha = cand.get("head_sha_full") or ""
    laya = cand.get("laya_mlx") or {}
    laya_probs = laya.get("max_probabilities") or {}
    timings = out.get("timings_ms") or {}

    probs_fmt = (
        " · ".join(f"`{k}={v:.3f}`" for k, v in sorted(laya_probs.items()))
        if laya_probs
        else "n/a"
    )
    eval_ts = evaluated_at_utc or dt.datetime.now(dt.timezone.utc).isoformat()
    synth_ms = timings.get("t_comment_synthesis_ms")
    synth_seg = f" · Synthesis `{synth_ms:.0f} ms`" if synth_ms is not None else ""
    latencies_fmt = (
        f"Fetch `{timings.get('t_github_fetch_ms', 0):.0f} ms` · "
        f"Static `{timings.get('t_static_gates_ms', 0):.0f} ms` · "
        f"`laya-mlx` `{timings.get('t_laya_mlx_infer_ms', 0):.0f} ms` · "
        f"CI Wait `{timings.get('t_ci_approval_and_wait_ms', 0):.0f} ms` · "
        f"System 2 `{timings.get('t_llm_adversarial_review_ms', 0):.0f} ms`"
        f"{synth_seg} · "
        f"Total `{timings.get('t_total_pipeline_ms', 0):.0f} ms`"
    )

    telemetry_rows = [
        f"| Run ID | `{run_id}` |",
        f"| Evaluated At (UTC) | `{eval_ts}` |",
        f"| Full Head SHA | `{full_sha}` |",
        f"| `laya-mlx` Max Probabilities | {probs_fmt} |",
        f"| Stage Latencies | {latencies_fmt} |",
    ]

    rm = out.get("review_metrics")
    if isinstance(rm, dict) and rm.get("llm_turns") is not None:
        tok_part = ""
        if isinstance(rm.get("total_tokens"), int):
            tok_part = (
                f" · input `{rm['input_tokens']:,}` · cache_read `{rm['cache_read_tokens']:,}` "
                f"(`{rm['cache_hit_pct']:.1f}%` hit) · output `{rm['output_tokens']:,}` · "
                f"total `{rm['total_tokens']:,}`"
            )
        telemetry_rows.append(
            f"| AI Review Activity | `{rm.get('review_agents', 0)}` agents · "
            f"`{rm['llm_turns']}` LLM turns · `{rm.get('tool_calls', 0)}` tool calls{tok_part} |"
        )

    compare_block = []
    dm = cand.get("dev_metrics")
    if isinstance(dm, dict) and isinstance(dm.get("wall_clock_s"), (int, float)) and dm["wall_clock_s"] > 0:
        dev_s = float(dm["wall_clock_s"])
        rev_s = float(timings.get("t_total_pipeline_ms", 0.0)) / 1000.0
        time_ratio = f"`{rev_s / dev_s:.2f}x`"
        tool = dm.get("build_tool") or "build"
        dev_time_cell = f"`{_fmt_sec(dev_s)}`"
        if isinstance(dm.get("build_rounds"), int):
            dev_time_cell += f" (`{dm['build_rounds']}` `{tool}` rounds)"

        cmp_rows = [
            f"| Wall-Clock Time | {dev_time_cell} | `{_fmt_sec(rev_s)}` | {time_ratio} |",
        ]

        dev_turns = dm.get("llm_turns")
        dev_tools = dm.get("tool_calls")
        rev_turns = rm.get("llm_turns") if isinstance(rm, dict) else None
        rev_tools = rm.get("tool_calls") if isinstance(rm, dict) else None
        if isinstance(dev_turns, int) or isinstance(rev_turns, int):
            dev_act = (
                f"`{dev_turns}` turns" + (f" · `{dev_tools}` tools" if isinstance(dev_tools, int) else "")
                if isinstance(dev_turns, int)
                else "`n/a`"
            )
            rev_act = (
                f"`{rev_turns}` turns" + (f" · `{rev_tools}` tools" if isinstance(rev_tools, int) else "")
                if isinstance(rev_turns, int)
                else "`n/a`"
            )
            act_ratio = (
                f"`{rev_turns / dev_turns:.2f}x` turns"
                if isinstance(dev_turns, int) and dev_turns > 0 and isinstance(rev_turns, int)
                else "—"
            )
            cmp_rows.append(f"| Agent Activity | {dev_act} | {rev_act} | {act_ratio} |")

        dev_tok = dm.get("total_tokens")
        rev_tok = rm.get("total_tokens") if isinstance(rm, dict) else None
        if isinstance(dev_tok, int) or isinstance(rev_tok, int):
            dev_hit = (
                f" (`{dm['cache_hit_pct']:.1f}%` cache)"
                if isinstance(dm.get("cache_hit_pct"), (int, float))
                else ""
            )
            rev_hit = (
                f" (`{rm['cache_hit_pct']:.1f}%` cache)"
                if isinstance(rm, dict) and isinstance(rm.get("cache_hit_pct"), (int, float))
                else ""
            )
            dev_tok_cell = f"`{dev_tok:,}`{dev_hit}" if isinstance(dev_tok, int) else "`n/a`"
            rev_tok_cell = f"`{rev_tok:,}`{rev_hit}" if isinstance(rev_tok, int) else "`n/a`"
            tok_ratio = (
                f"`{rev_tok / dev_tok:.2f}x`"
                if isinstance(dev_tok, int) and dev_tok > 0 and isinstance(rev_tok, int)
                else "—"
            )
            cmp_rows.append(f"| Total Tokens | {dev_tok_cell} | {rev_tok_cell} | {tok_ratio} |")

        compare_block = [
            "",
            "##### Dev vs. AI Review Effort",
            "",
            "| Dimension | AI Implementation | AI Review | Review / Dev |",
            "|---|---:|---:|---:|",
            *cmp_rows,
        ]

    return [
        "<details>",
        "<summary>📊 Traceability & Pipeline Telemetry (click to expand)</summary>",
        "",
        "| Metric | Value |",
        "|---|---|",
        *telemetry_rows,
        *compare_block,
        "",
        "</details>",
    ]


def _render_roadmap_policy_rejection(cand, out, run_id, evaluated_at_utc=None):
    full_sha = cand.get("head_sha_full") or ""
    short_sha = full_sha[:12]
    item = cand.get("roadmap_item") or {"id": "UNMAPPED", "title": "Not mapped to ROADMAP.md"}
    roadmap_label = (
        f"`{item['id']}` — {item.get('title', '')}".strip(" —")
        if item.get("id") != "UNMAPPED"
        else "`UNMAPPED` *(no matching roadmap item)*"
    )
    author_hyg = cand.get("author_hygiene") or {}
    author_login = author_hyg.get("login") or "unknown"
    author_assoc = author_hyg.get("association") or "NONE"
    policy_mode = cand.get("roadmap_policy") or "reject"
    roadmap_file = cand.get("roadmap_file") or "ROADMAP.md"
    contributing_file = cand.get("contributing_file") or "CONTRIBUTING.md"
    reasons = out.get("blocking_issues") or (cand.get("signals") or {}).get("hard_gate_reasons") or [
        "PR does not map to an open ROADMAP.md item."
    ]
    exempt_cfg = cand.get("exempt_labels_configured") or ["roadmap-exempt"]
    rec_action = cand.get("recommended_action") or (
        "close" if policy_mode == "reject-and-close" else "reject"
    )

    lines = [
        f"<!-- review-roadmap-prs:sha={full_sha} -->",
        "### 🚧 Automated Roadmap Policy Gate — `REJECT` (`0 / 100`)",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| **Audited Commit** | `{short_sha}` (head SHA verified) |",
        f"| **Roadmap Item** | {roadmap_label} |",
        f"| **Roadmap Policy Mode** | `{policy_mode}` |",
        f"| **Contributor** | `@{author_login}` (`{author_assoc}`) |",
        "| **Review Pipeline** | `review-roadmap-prs` (Layer 1 Roadmap Policy Gate) |",
        "",
        "#### Defense & CI Gates",
        f"- **Layer 1 (Roadmap Policy):** ❌ Blocked — {'; '.join(reasons)}",
        "- **Layer 2 (`laya-mlx` Guardrail):** ⏭️ Skipped *(zero compute spent on off-roadmap PR)*",
        "- **Layer 3 (GitHub Actions CI):** ⏭️ Skipped *(no CI workflows approved or awaited)*",
        "- **Layer 4 (System 2 LLM Review):** ⏭️ Skipped *(0 LLM tokens spent)*",
        "",
        "#### How to Get This PR Reviewed",
        "",
        f"This repository currently enforces a strict roadmap policy: pull requests must implement an open (`⬜` or `🟨`) item from [`{roadmap_file}`]({roadmap_file}) unless explicitly exempted.",
        "",
        f"1. Inspect [`{roadmap_file}`]({roadmap_file}) and [`{contributing_file}`]({contributing_file}) to find an open item matching your change (or discuss a new roadmap proposal in an Issue first).",
        "2. Reference the item clearly in your PR description using the PR template field:",
        "   ```markdown",
        "   - **Roadmap Item ID:** <item-id>  # e.g. 1.1 or B1",
        "   ```",
        f"3. For urgent bugfixes, security patches, or release chores that sit outside `{roadmap_file}`, ask a maintainer to attach one of the exempt labels (`{'`, `'.join(exempt_cfg)}`).",
    ]
    if rec_action == "close":
        lines.append(
            "4. Because `reject-and-close` mode is enabled, this PR is marked for automatic closure. "
            "You are welcome to link an open roadmap item and reopen it (or open a new PR once aligned)."
        )
    else:
        lines.append(
            "4. Once updated, push a commit or ask a maintainer to re-run the review pipeline."
        )
    lines.append("")
    lines.extend(_render_telemetry_details(cand, out, run_id, evaluated_at_utc=evaluated_at_utc))
    return "\n".join(lines) + "\n"


def render_pr_comment(cand, out, run_id, evaluated_at_utc=None):
    hard_layer = out.get("hard_gate_layer", "none")
    if hard_layer == "layer1_roadmap_policy":
        return _render_roadmap_policy_rejection(cand, out, run_id, evaluated_at_utc=evaluated_at_utc)

    full_sha = cand["head_sha_full"]
    short_sha = full_sha[:12]
    item = cand.get("roadmap_item") or {"id": "UNMAPPED", "title": "Unmapped"}
    roadmap_label = f"`{item['id']}` — {item.get('title', '')}".strip(" —")
    author_login = cand["author_hygiene"]["login"]
    author_assoc = cand["author_hygiene"]["association"]
    ai_used = cand.get("ai_model_used") or "Not specified"
    laya = cand.get("laya_mlx") or {}
    laya_status = laya.get("status", "skipped")
    laya_chunks = laya.get("chunks_scanned", 0)
    laya_flagged = len(laya.get("flagged_chunks") or [])
    timings = out.get("timings_ms") or {}

    advisories = out.get("gate_advisories") or []
    l1_line = (
        f"❌ Hard gate (`{hard_layer}`)"
        if hard_layer in ("layer1_static", "layer1_roadmap_policy")
        else (
            f"⚠️ Advisory flags ({len(advisories)} — audited via Layer 4): {'; '.join(advisories)}"
            if advisories
            else "✅ Clear (no protected files modified, no test weakening, no unsafe primitives)"
        )
    )
    if hard_layer == "layer2_laya_mlx":
        l2_line = f"❌ Blocked ({laya_flagged} flagged chunk(s) across {laya_chunks} scanned)"
    elif laya_status == "ok":
        l2_line = f"✅ Clear ({laya_flagged} flagged chunk(s) across {laya_chunks} scanned)"
    else:
        l2_line = f"ℹ️ `{laya_status}`"

    l3_line = ci_mode_label(out["ci"], out.get("ci_mode", "already_passed"))

    synth = out.get("synthesized")
    raw_blocking = out.get("blocking_issues") or []
    raw_opts = out.get("optimization_suggestions") or []

    if synth is not None:
        dedup_blockers = synth.get("deduplicated_blockers") or []
        rec_improvements = synth.get("recommended_improvements") or []
        verif_steps = synth.get("verification_steps") or []
        n_block = len(dedup_blockers)
        n_opt = len(rec_improvements)
    else:
        dedup_blockers = None
        rec_improvements = None
        verif_steps = []
        n_block = len(raw_blocking)
        n_opt = len(raw_opts)

    if hard_layer in ("layer1_static", "layer1_roadmap_policy", "layer2_laya_mlx", "layer3_github_ci"):
        l4_line = f"⏭️ Skipped (short-circuited by `{hard_layer}`)"
    elif n_block > 0:
        l4_line = f"⚠️ {n_block} unique blocking issue(s), {n_opt} improvement guideline(s)"
    else:
        l4_line = f"✅ Clear (0 blocking issues, {n_opt} optional improvement guideline(s))"

    def cell(text):
        return (text or "—").replace("\n", " ").replace("|", "\\|")

    tmpl_note = "; ".join(cand["template_compliance"].get("notes") or []) or "All required sections present"
    auth_note = "; ".join(cand["author_hygiene"].get("notes") or []) or f"{author_assoc}"
    sn = out.get("category_notes") or {}

    lines = [
        f"<!-- review-roadmap-prs:sha={full_sha} -->",
        f"### 🤖 Automated Roadmap PR Review — `{out['decision']}` (`{out['total_score']} / 100`)",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| **Audited Commit** | `{short_sha}` (head SHA verified) |",
        f"| **Roadmap Item** | {roadmap_label} |",
        f"| **Contributor** | `@{author_login}` (`{author_assoc}`) |",
        f"| **Self-Reported AI / Model** | `{ai_used}` |",
        "| **Review Pipeline** | `review-roadmap-prs` (Dual-Process System 1 + System 2) |",
        "",
        "#### Defense & CI Gates",
        f"- **Layer 1 (Static Anti-Tamper):** {l1_line}",
        f"- **Layer 2 (`laya-mlx` Guardrail):** {l2_line}",
        f"- **Layer 3 (GitHub Actions CI):** {l3_line}",
        f"- **Layer 4 (System 2 Adversarial Review):** {l4_line}",
        "",
        "#### Scorecard",
        "",
        "| Category | Score | Notes |",
        "|---|---:|---|",
        f"| Template Compliance | `{out['template_score']} / 5` | {cell(tmpl_note)} |",
        f"| Author Hygiene | `{out['author_score']} / 5` | {cell(auth_note)} |",
        f"| Spec & Acceptance (`ROADMAP.md`) | `{out['spec_score']} / 25` | {cell(sn.get('spec'))} |",
        f"| Backward-Compat & Safety | `{out['compat_score']} / 25` | {cell(sn.get('compat'))} |",
        f"| **Implementation Quality & Design** | **`{out['code_quality_score']} / 20`** | {cell(sn.get('code_quality'))} |",
        f"| Test Quality | `{out['test_score']} / 20` | {cell(sn.get('test'))} |",
        f"| **Total** | **`{out['total_score']} / 100`** | **Decision: `{out['decision']}`** |",
        "",
    ]

    if synth is not None:
        if dedup_blockers:
            lines.append("#### 🛠️ Required Fixes Before Merge")
            lines.append("")
            for b in dedup_blockers:
                prio = (b.get("priority") or "P1").strip().upper()
                title = (b.get("title") or "").strip()
                loc = (b.get("location") or "").strip()
                prob = (b.get("problem") or "").strip()
                fix = (b.get("how_to_fix") or "").strip()
                loc_str = f" (`{loc}`)" if loc else ""
                lines.append(f"- [ ] **`[{prio}]` {title}**{loc_str} — {prob}")
                if fix:
                    lines.append(f"  - **How to fix:** {fix}")
            lines.append("")
        else:
            lines.append("#### ✅ Required Fixes Before Merge")
            lines.append("")
            lines.append("No blocking issues found — this PR meets the automated merge-readiness bar.")
            lines.append("")

        if rec_improvements:
            hdr = (
                "#### ✨ Optional Quality & Polish Suggestions"
                if not dedup_blockers
                else "#### ✨ Implementation Quality & Improvement Guidelines"
            )
            lines.append(hdr)
            lines.append("")
            for imp in rec_improvements:
                title = (imp.get("title") or "").strip()
                loc = (imp.get("location") or "").strip()
                guide = (imp.get("guidance") or "").strip()
                loc_str = f" (`{loc}`)" if loc else ""
                lines.append(f"- [ ] **{title}**{loc_str} — {guide}")
            lines.append("")

        lines.append("#### 🔁 Next Steps to Improve This PR")
        lines.append("")
        if dedup_blockers:
            lines.append(
                "1. Address every item under **Required Fixes Before Merge** (start with **`[P0]`** issues first) "
                "and apply any relevant guidelines from **Implementation Quality & Improvement Guidelines**."
            )
        else:
            lines.append(
                "1. Optionally apply any polish suggestions above (none are required for merge) "
                "or wait for maintainer sign-off."
            )
        if verif_steps:
            lines.append("2. Verify locally before pushing:")
            for step in verif_steps:
                lines.append(f"   - {step}")
            next_num = 3
        else:
            next_num = 2
        lines.append(
            f"{next_num}. Push a new commit to this branch — the next review run will audit the new commit SHA "
            "and append a fresh chronological scorecard comment so score improvements remain traceable."
        )
        lines.append("")
    else:
        if raw_blocking:
            lines.append("#### 🛠️ Required Fixes Before Merge")
            lines.append("")
            for idx, issue in enumerate(raw_blocking, 1):
                lines.append(f"{idx}. {issue}")
            lines.append("")
        if raw_opts:
            lines.append("#### ✨ Implementation Quality & Improvement Guidelines")
            lines.append("")
            for idx, sug in enumerate(raw_opts, 1):
                lines.append(f"{idx}. {sug}")
            lines.append("")

    lines.extend(_render_telemetry_details(cand, out, run_id, evaluated_at_utc=evaluated_at_utc))
    return "\n".join(lines) + "\n"
