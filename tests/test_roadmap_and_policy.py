import pathlib
import sys
import unittest

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from collect_pr_signals import (  # noqa: E402
    evaluate_roadmap_policy,
    match_roadmap_item,
    parse_roadmap_text,
)

SAMPLE_ROADMAP = """# Project Roadmap

## Phase 1

### 1.1 ⬜ Add JSON config support
#### Proposal
Add --config parsing.

### 1.2 🟨 Streaming metrics exporter
#### Proposal
Stream JSONL events.

### 1.3 ✅ (2026-12-01) Health checks
#### Proposal
Expose /healthz.

### 1.4 ⏸️ Deferred WASM plugin loader
#### Proposal
Later.

## Backlog

- **B1** ⬜ Improve CLI table formatting
- **B2** ✅ (2026-11-10) Add contribution guide
"""


class RoadmapAndPolicyTests(unittest.TestCase):
    def setUp(self):
        self.items = parse_roadmap_text(SAMPLE_ROADMAP)

    def test_parse_roadmap_statuses_and_backlog(self):
        self.assertEqual(self.items["1.1"]["status"], "todo")
        self.assertEqual(self.items["1.2"]["status"], "in_progress")
        self.assertEqual(self.items["1.3"]["status"], "done")
        self.assertEqual(self.items["1.4"]["status"], "parked")
        self.assertEqual(self.items["B1"]["status"], "todo")
        self.assertEqual(self.items["B2"]["status"], "done")

    def test_match_template_field_ignores_html_comments(self):
        pr = {
            "title": "feat: implement config loading",
            "head": {"ref": "feature/branch"},
            "body": (
                "- **Roadmap Item ID:** <!-- e.g. 1.3 or 9.9 --> 1.1\n"
                "## Summary\nImplements config support."
            ),
        }
        item, source = match_roadmap_item(pr, self.items)
        self.assertEqual(source, "template_field")
        self.assertEqual(item["id"], "1.1")

    def test_match_invalid_template_id(self):
        pr = {
            "title": "feat: random feature",
            "head": {"ref": "feat/random"},
            "body": "- **Roadmap Item ID:** 9.9\n",
        }
        item, source = match_roadmap_item(pr, self.items)
        self.assertEqual(source, "invalid_template_id")
        self.assertEqual(item["status"], "invalid")
        self.assertEqual(item["id"], "9.9")

    def test_match_title_branch_and_unmapped(self):
        pr_branch = {"title": "Add table formatter", "head": {"ref": "feat/B1-table"}, "body": ""}
        item, source = match_roadmap_item(pr_branch, self.items)
        self.assertEqual(source, "branch")
        self.assertEqual(item["id"], "B1")

        pr_none = {
            "title": "Refactor helper functions",
            "head": {"ref": "cleanup/helpers"},
            "body": "<!-- e.g. 1.1 --> Cleanups only.",
        }
        item_none, source_none = match_roadmap_item(pr_none, self.items)
        self.assertIsNone(item_none)
        self.assertEqual(source_none, "none")

    def test_evaluate_policy_skip_mode(self):
        pr = {"state": "open", "author_association": "NONE", "labels": []}
        res_unmapped = evaluate_roadmap_policy(pr, None, "none", policy="skip")
        self.assertEqual(res_unmapped["action"], "skip")

        res_todo = evaluate_roadmap_policy(pr, self.items["1.1"], "template_field", policy="skip")
        self.assertEqual(res_todo["action"], "allow")

    def test_evaluate_policy_strict_reject_modes(self):
        pr = {"state": "open", "author_association": "NONE", "labels": []}

        # Valid todo / in_progress allowed
        self.assertEqual(
            evaluate_roadmap_policy(pr, self.items["1.1"], "template_field", policy="reject")["action"],
            "allow",
        )
        self.assertEqual(
            evaluate_roadmap_policy(pr, self.items["1.2"], "template_field", policy="reject")["action"],
            "allow",
        )

        # Unmapped, invalid ID, done, and parked all rejected under strict mode
        for matched, src, expected_code in [
            (None, "none", "not_roadmap_item"),
            ({"id": "9.9", "status": "invalid"}, "invalid_template_id", "invalid_template_id"),
            (self.items["1.3"], "template_field", "roadmap_item_done"),
            (self.items["1.4"], "template_field", "roadmap_item_parked"),
        ]:
            res = evaluate_roadmap_policy(pr, matched, src, policy="reject-and-close")
            self.assertEqual(res["action"], "reject")
            self.assertEqual(res["violation_code"], expected_code)

    def test_evaluate_policy_exemptions_and_override(self):
        exempt_pr = {
            "state": "open",
            "author_association": "NONE",
            "labels": [{"name": "Roadmap-Exempt"}],
        }
        res_lbl = evaluate_roadmap_policy(
            exempt_pr,
            None,
            "none",
            policy="reject",
            exempt_labels=["roadmap-exempt", "security"],
            exempt_author_associations=["OWNER", "MEMBER"],
        )
        self.assertEqual(res_lbl["action"], "skip")
        self.assertEqual(res_lbl["reason"], "exempt_from_roadmap_policy")

        owner_pr = {"state": "open", "author_association": "OWNER", "labels": []}
        res_owner = evaluate_roadmap_policy(
            owner_pr,
            None,
            "none",
            policy="reject",
            exempt_labels=["roadmap-exempt"],
            exempt_author_associations=["OWNER", "MEMBER"],
        )
        self.assertEqual(res_owner["action"], "skip")

        # --no-exempt-maintainers clears exempt_author_associations
        res_no_exempt = evaluate_roadmap_policy(
            owner_pr,
            None,
            "none",
            policy="reject",
            exempt_labels=["roadmap-exempt"],
            exempt_author_associations=[],
        )
        self.assertEqual(res_no_exempt["action"], "reject")
        self.assertEqual(res_no_exempt["violation_code"], "not_roadmap_item")


if __name__ == "__main__":
    unittest.main()
