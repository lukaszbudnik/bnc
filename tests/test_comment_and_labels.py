import pathlib
import subprocess
import sys
import unittest

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from apply_pr_labels import LABEL_SPECS, OFF_ROADMAP_LABEL  # noqa: E402
from comment_renderer import render_pr_comment  # noqa: E402


class CommentAndLabelsTests(unittest.TestCase):
    def _base_candidate(self):
        return {
            "number": 42,
            "title": "feat: add JSON config support",
            "head_sha_full": "a" * 40,
            "ai_model_used": "Claude Code",
            "roadmap_item": {"id": "1.1", "title": "Structured Configuration File Support"},
            "template_compliance": {"score": 5, "notes": []},
            "author_hygiene": {"login": "alice", "association": "CONTRIBUTOR", "notes": []},
            "laya_mlx": {
                "status": "ok",
                "chunks_scanned": 3,
                "flagged_chunks": [],
                "max_probabilities": {"toxic": 0.01, "spam": 0.02},
            },
            "dev_metrics": {
                "wall_clock_s": 120,
                "build_tool": "pytest",
                "build_rounds": 3,
                "llm_turns": 10,
                "tool_calls": 20,
                "total_tokens": 50000,
                "cache_hit_pct": 80.0,
            },
        }

    def test_render_merge_candidate_with_dev_vs_review_table(self):
        cand = self._base_candidate()
        out = {
            "number": 42,
            "decision": "MERGE_CANDIDATE",
            "total_score": 94,
            "template_score": 5,
            "author_score": 4,
            "spec_score": 23,
            "compat_score": 24,
            "code_quality_score": 19,
            "test_score": 19,
            "ci": "PASS",
            "ci_mode": "already_passed",
            "hard_gate_layer": "none",
            "category_notes": {
                "spec": "All requirements satisfied",
                "compat": "Clean backward compatibility",
                "code_quality": "Minimal diff",
                "test": "Strong unit coverage",
            },
            "synthesized": {
                "deduplicated_blockers": [],
                "recommended_improvements": [
                    {"title": "Extract helper", "location": "cfg.py:12", "guidance": "Share parsing helper"}
                ],
                "verification_steps": ["`pytest`"],
            },
            "review_metrics": {
                "review_agents": 5,
                "llm_turns": 15,
                "tool_calls": 30,
                "input_tokens": 1000,
                "cache_read_tokens": 9000,
                "output_tokens": 500,
                "total_tokens": 10500,
                "cache_hit_pct": 90.0,
            },
            "timings_ms": {
                "t_github_fetch_ms": 200.0,
                "t_static_gates_ms": 15.0,
                "t_laya_mlx_infer_ms": 40.0,
                "t_ci_approval_and_wait_ms": 0.0,
                "t_llm_adversarial_review_ms": 12000.0,
                "t_comment_synthesis_ms": 1500.0,
                "t_total_pipeline_ms": 13755.0,
            },
        }
        md = render_pr_comment(cand, out, run_id="run-123", evaluated_at_utc="2026-12-15T00:00:00Z")
        self.assertIn("<!-- review-roadmap-prs:sha=" + "a" * 40 + " -->", md)
        self.assertIn("MERGE_CANDIDATE", md)
        self.assertIn("94 / 100", md)
        self.assertIn("Dev vs. AI Review Effort", md)
        self.assertIn("Extract helper", md)

    def test_render_layer1_roadmap_policy_rejection_modes(self):
        cand = {
            "number": 99,
            "title": "chore: random drive-by tweak",
            "head_sha_full": "b" * 40,
            "roadmap_item": None,
            "roadmap_policy": "reject-and-close",
            "recommended_action": "close",
            "roadmap_file": "ROADMAP.md",
            "contributing_file": "CONTRIBUTING.md",
            "exempt_labels_configured": ["roadmap-exempt", "security"],
            "author_hygiene": {"login": "botlike", "association": "NONE", "notes": ["NONE"]},
            "template_compliance": {"score": 0, "notes": ["Empty PR body"]},
            "laya_mlx": {"status": "skipped_off_roadmap", "chunks_scanned": 0, "max_probabilities": {}},
        }
        out = {
            "number": 99,
            "decision": "REJECT",
            "total_score": 0,
            "hard_gate_layer": "layer1_roadmap_policy",
            "blocking_issues": ["PR does not reference any item in ROADMAP.md (strict roadmap policy active)."],
            "timings_ms": {"t_static_gates_ms": 2.0, "t_total_pipeline_ms": 2.0},
        }
        md = render_pr_comment(cand, out, run_id="run-456", evaluated_at_utc="2026-12-15T00:00:00Z")
        self.assertIn("Automated Roadmap Policy Gate", md)
        self.assertIn("0 LLM tokens spent", md)
        self.assertIn("marked for automatic closure", md)
        self.assertIn("roadmap-exempt", md)

    def test_label_specs_include_off_roadmap(self):
        self.assertIn(OFF_ROADMAP_LABEL, LABEL_SPECS)
        self.assertIn("ai-reviewed", LABEL_SPECS)
        self.assertIn("ai-generated", LABEL_SPECS)

    def test_close_pr_refuses_without_allow_close(self):
        res = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS_DIR / "close_pr.py"),
                "--repo",
                "owner/repo",
                "--pr",
                "1",
                "--expected-sha",
                "a" * 40,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("--allow-close", res.stdout)


if __name__ == "__main__":
    unittest.main()
