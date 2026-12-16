import json
import pathlib
import sys
import unittest

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from collect_pr_signals import (  # noqa: E402
    extract_ai_model_used,
    extract_dev_metrics,
    is_ai_generated_pr,
    score_template_compliance,
)


class TemplateAndMetricsTests(unittest.TestCase):
    def test_score_template_compliance_full_score(self):
        body = """## Roadmap Item
- **Roadmap Item ID:** 1.1
- **AI Agent / Model Used:** Claude Code

## Summary
Adds typed JSON configuration loading and validation with tests.

## Backward Compatibility & Operational Impact
- [x] 100% backward compatible

## Verification Checklist
- [x] Follows repo guidelines
- [x] Acceptance criteria covered
- [x] Quality gates pass
"""
        res = score_template_compliance(body, has_repo_template=True)
        self.assertEqual(res["score"], 5)
        self.assertEqual(res["notes"], [])

    def test_score_template_compliance_partial_and_empty(self):
        self.assertEqual(score_template_compliance("   ", True)["score"], 0)
        partial = "## Summary\nToo short"
        res = score_template_compliance(partial, True)
        self.assertEqual(res["score"], 0)
        self.assertGreaterEqual(len(res["notes"]), 4)

        no_tmpl = score_template_compliance(
            "This implements full streaming export with unit tests and keeps backward compatibility intact for callers.",
            has_repo_template=False,
        )
        self.assertEqual(no_tmpl["score"], 5)

    def test_extract_dev_metrics_prefers_latest_structured_comment(self):
        first = json.dumps({"wall_clock_s": 100, "build_rounds": 2, "total_tokens": 5000})
        latest = json.dumps({"wall_clock_s": 240, "build_rounds": 4, "total_tokens": 12000, "build_tool": "pytest"})
        body = f"Intro\n<!-- dev-metrics-v1: {first} -->\nUpdated:\n<!-- dev-metrics-v1: {latest} -->\n"
        dm = extract_dev_metrics(body)
        self.assertEqual(dm["parse_source"], "structured_comment")
        self.assertEqual(dm["dev_metrics_rounds_in_body"], 2)
        self.assertEqual(dm["wall_clock_s"], 240)
        self.assertEqual(dm["build_tool"], "pytest")

    def test_extract_dev_metrics_markdown_fallback(self):
        body = (
            "| Metric | Value |\n"
            "|---|---|\n"
            "| Wall-Clock Duration | `3m 20s` |\n"
            "| Build / Test Rounds | `5` |\n"
            "| Token Usage | input `1,000`, cache_read `2,000`, output `500`, total `3,500` |\n"
        )
        dm = extract_dev_metrics(body)
        self.assertEqual(dm["parse_source"], "markdown_table")
        self.assertEqual(dm["wall_clock_s"], 200.0)
        self.assertEqual(dm["build_rounds"], 5)
        self.assertEqual(dm["total_tokens"], 3500)

    def test_extract_ai_model_used_and_provenance(self):
        self.assertEqual(extract_ai_model_used("- **AI Agent / Model Used:** `Codex CLI`"), "Codex CLI")
        self.assertEqual(extract_ai_model_used("No field here"), "unspecified")

        self.assertTrue(is_ai_generated_pr({"ai_model_used": "Claude Code"}))
        self.assertTrue(is_ai_generated_pr({"ai_model_used": "unspecified", "dev_metrics": {"wall_clock_s": 10}}))
        self.assertTrue(
            is_ai_generated_pr(
                {"ai_model_used": "unspecified", "author_hygiene": {"co_authors": ["Claude <noreply@anthropic.com>"]}}
            )
        )
        self.assertFalse(is_ai_generated_pr({"ai_model_used": "Human-only", "author_hygiene": {"co_authors": []}}))


if __name__ == "__main__":
    unittest.main()
