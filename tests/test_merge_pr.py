import ast
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import merge_pr  # noqa: E402

SHA = "a" * 40
ALL_ALLOWED = {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": True}


def _load_block_reason():
    path = SCRIPTS_DIR / "review_workflow.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "auto_merge_block_reason"]
    ns = {}
    exec(compile(ast.Module(body=fn, type_ignores=[]), str(path), "exec"), ns)
    return ns["auto_merge_block_reason"]


class FakeGh:
    """Routes `gh api` calls by URL so main() can be exercised end to end."""

    def __init__(self, pr=None, repo=None, checks="build\tcompleted\tsuccess\n", merge_rc=0):
        self.pr = {
            "state": "open",
            "draft": False,
            "merged": False,
            "mergeable_state": "clean",
            "labels": [],
            "html_url": "https://github.com/o/r/pull/1",
            "head": {"sha": SHA, "ref": "feat/x", "repo": {"full_name": "o/r"}},
        }
        self.pr.update(pr or {})
        self.repo = {**ALL_ALLOWED, "delete_branch_on_merge": False, "default_branch": "main"}
        self.repo.update(repo or {})
        self.checks = checks
        self.merge_rc = merge_rc
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        joined = " ".join(args)

        def done(out="", rc=0, err=""):
            return subprocess.CompletedProcess(args, rc, stdout=out, stderr=err)

        if "/check-runs" in joined:
            return done(self.checks)
        if "/merge" in joined:
            return done(json.dumps({"sha": "m" * 40, "merged": True}) if self.merge_rc == 0 else "", self.merge_rc, "boom")
        if "/git/refs/heads/" in joined:
            return done("")
        if "/pulls/" in joined:
            return done(json.dumps(self.pr))
        return done(json.dumps(self.repo))


def run_main(fake, *extra):
    argv = ["merge_pr.py", "--repo", "o/r", "--pr", "1", "--expected-sha", SHA, "--allow-merge", *extra]
    buf = io.StringIO()
    with mock.patch.object(merge_pr, "run_gh_api", fake), mock.patch.object(sys, "argv", argv), mock.patch.object(
        merge_pr.shutil, "which", return_value="/usr/bin/gh"
    ), mock.patch.object(merge_pr.time, "sleep"), contextlib.redirect_stdout(buf):
        code = merge_pr.main()
    return code, json.loads(buf.getvalue())


class MergeMethodAndBranchTests(unittest.TestCase):
    def test_merge_method_derivation(self):
        self.assertEqual(merge_pr.derive_merge_method(ALL_ALLOWED)[0], "merge")
        only_squash = {"allow_merge_commit": False, "allow_squash_merge": True, "allow_rebase_merge": False}
        self.assertEqual(merge_pr.derive_merge_method(only_squash)[:2], ("squash", "repo_settings"))
        no_merge_commit = {"allow_merge_commit": False, "allow_squash_merge": True, "allow_rebase_merge": True}
        self.assertEqual(merge_pr.derive_merge_method(no_merge_commit)[0], "squash")
        self.assertIsNotNone(merge_pr.derive_merge_method({})[2])

    def test_merge_method_override_must_be_allowed(self):
        self.assertEqual(merge_pr.derive_merge_method(ALL_ALLOWED, "rebase")[:2], ("rebase", "override"))
        method, _, err = merge_pr.derive_merge_method(
            {"allow_merge_commit": True, "allow_squash_merge": False, "allow_rebase_merge": False}, "squash"
        )
        self.assertIsNone(method)
        self.assertIn("disabled", err)
        self.assertIsNotNone(merge_pr.derive_merge_method(ALL_ALLOWED, "bogus")[2])

    def test_branch_deletion_plan(self):
        self.assertEqual(merge_pr.plan_branch_deletion(True, None), (False, True, "repo_setting"))
        self.assertEqual(merge_pr.plan_branch_deletion(False, None), (False, False, "repo_setting"))
        self.assertEqual(merge_pr.plan_branch_deletion(False, True), (True, True, "explicit_delete"))
        self.assertEqual(merge_pr.plan_branch_deletion(True, False), (False, True, "cannot_override_repo_setting"))
        self.assertEqual(merge_pr.plan_branch_deletion(False, False), (False, False, "explicit_keep"))


class MergePrScriptTests(unittest.TestCase):
    def test_refuses_without_allow_merge(self):
        res = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "merge_pr.py"), "--repo", "o/r", "--pr", "1", "--expected-sha", SHA],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("--allow-merge", res.stdout)

    def test_happy_path_merges_with_sha_and_derived_method(self):
        fake = FakeGh()
        code, out = run_main(fake)
        self.assertEqual((code, out["status"], out["merge_method"]), (0, "merged", "merge"))
        merge_call = next(c for c in fake.calls if "/merge" in " ".join(c))
        self.assertIn(f"sha={SHA}", merge_call)
        self.assertIn("merge_method=merge", merge_call)
        self.assertFalse(any("/git/refs/heads/" in " ".join(c) for c in fake.calls))

    def test_dry_run_does_not_merge(self):
        fake = FakeGh()
        code, out = run_main(fake, "--dry-run")
        self.assertEqual((code, out["status"]), (0, "dry_run_ok"))
        self.assertFalse(any("/merge" in " ".join(c) for c in fake.calls))

    def test_aborts_on_unsafe_states(self):
        cases = [
            ({"pr": {"head": {"sha": "b" * 40, "ref": "x", "repo": {"full_name": "o/r"}}}}, "aborted_toctou"),
            ({"pr": {"draft": True}}, "aborted_draft"),
            ({"pr": {"state": "closed"}}, "aborted_not_open"),
            ({"pr": {"labels": [{"name": "Do-Not-Merge"}]}}, "aborted_blocking_label"),
            ({"pr": {"labels": [{"name": "security"}]}}, "aborted_blocking_label"),
            ({"pr": {"mergeable_state": "blocked"}}, "aborted_not_mergeable"),
            ({"pr": {"mergeable_state": "unstable"}}, "aborted_not_mergeable"),
            ({"checks": "build\tcompleted\tfailure\n"}, "aborted_ci_not_green"),
            ({"checks": "build\tin_progress\t\n"}, "aborted_ci_not_green"),
        ]
        for kwargs, expected in cases:
            fake = FakeGh(**kwargs)
            code, out = run_main(fake)
            self.assertEqual((code, out["status"]), (2, expected), kwargs)
            self.assertFalse(any("/merge" in " ".join(c) for c in fake.calls), kwargs)

    def test_disallowed_method_override_aborts(self):
        fake = FakeGh(repo={"allow_squash_merge": False})
        code, out = run_main(fake, "--merge-method", "squash")
        self.assertEqual((code, out["status"]), (2, "aborted_merge_method"))

    def test_explicit_delete_branch_only_for_same_repo(self):
        fake = FakeGh()
        code, out = run_main(fake, "--delete-branch", "true")
        self.assertEqual(out["status"], "merged")
        self.assertTrue(out["branch_deleted"])
        self.assertTrue(any("/git/refs/heads/feat/x" in " ".join(c) for c in fake.calls))

        fork = FakeGh(pr={"head": {"sha": SHA, "ref": "x", "repo": {"full_name": "fork/r"}}})
        _, out_fork = run_main(fork, "--delete-branch", "true")
        self.assertFalse(out_fork["branch_deleted"])
        self.assertFalse(any("/git/refs/heads/" in " ".join(c) for c in fork.calls))

    def test_repo_delete_setting_is_followed_and_reported(self):
        fake = FakeGh(repo={"delete_branch_on_merge": True})
        _, out = run_main(fake)
        self.assertTrue(out["branch_deleted"])
        self.assertFalse(any("/git/refs/heads/" in " ".join(c) for c in fake.calls))
        _, out_keep = run_main(FakeGh(repo={"delete_branch_on_merge": True}), "--delete-branch", "false")
        self.assertEqual(out_keep["branch_delete_source"], "cannot_override_repo_setting")


class AutoMergeEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.reason = _load_block_reason()
        self.out = {
            "decision": "MERGE_CANDIDATE",
            "hard_gate_layer": "none",
            "gate_advisories": [],
            "blocking_issues": [],
            "ci": "PASS",
        }
        self.comment = {"status": "posted"}

    def test_eligible(self):
        self.assertIsNone(self.reason(self.out, self.comment))
        self.assertIsNone(self.reason(self.out, {"status": "skipped_duplicate_sha"}))

    def test_blocks(self):
        self.assertIsNotNone(self.reason(self.out, self.comment, enabled=False))
        for patch in (
            {"decision": "NEEDS_WORK"},
            {"hard_gate_layer": "layer1_static"},
            {"gate_advisories": ["Dockerfile touched"]},
            {"blocking_issues": ["bug"]},
            {"ci": "NO_CHECKS"},
        ):
            self.assertIsNotNone(self.reason({**self.out, **patch}, self.comment), patch)
        self.assertIsNotNone(self.reason(self.out, {"status": "error"}))
        self.assertIsNotNone(self.reason(self.out, None))


if __name__ == "__main__":
    unittest.main()
