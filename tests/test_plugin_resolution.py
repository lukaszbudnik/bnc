import ast
import contextlib
import json
import os
import pathlib
import re
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / "scripts" / "review_workflow.py"


def _load_resolver_helpers(wf_args=None, target_cwd=None, file_var=None):
    source = WORKFLOW_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(WORKFLOW_PATH), mode="exec")
    selected = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in ("_plugin_has_bnc_manifest", "_resolve_script_dir")
    ]
    module = ast.Module(body=selected, type_ignores=[])
    ns = {
        "json": json,
        "os": os,
        "pathlib": pathlib,
        "re": re,
        "wf_args": dict(wf_args or {}),
        "target_cwd": str(target_cwd or "."),
    }
    if file_var is not None:
        ns["__file__"] = str(file_var)
    exec(compile(module, str(WORKFLOW_PATH), "exec"), ns)
    return ns["_resolve_script_dir"], ns["_plugin_has_bnc_manifest"]


@contextlib.contextmanager
def _chdir(path):
    prev = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(prev)


def _seed_scripts(scripts_dir):
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "collect_pr_signals.py").write_text("# collector\n", encoding="utf-8")
    (scripts_dir / "comment_renderer.py").write_text("# renderer\n", encoding="utf-8")
    return scripts_dir


class PluginResolutionTests(unittest.TestCase):
    def setUp(self):
        self._old_env = os.environ.get("REVIEW_ROADMAP_PRS_SCRIPTS_DIR")
        os.environ.pop("REVIEW_ROADMAP_PRS_SCRIPTS_DIR", None)

    def tearDown(self):
        if self._old_env is not None:
            os.environ["REVIEW_ROADMAP_PRS_SCRIPTS_DIR"] = self._old_env
        else:
            os.environ.pop("REVIEW_ROADMAP_PRS_SCRIPTS_DIR", None)

    def test_resolves_direct_plugin_install_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            workspace = root / "workspace"
            workspace.mkdir()
            expected = _seed_scripts(home / ".gemini" / "config" / "plugins" / "bnc" / "scripts")
            resolve, _ = _load_resolver_helpers(target_cwd=workspace)
            with _chdir(workspace):
                self.assertEqual(resolve(home_dir=home), str(expected.resolve()))

    def test_resolves_marketplace_catalog_id_plugin_dir_and_ignores_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            workspace = root / "workspace"
            workspace.mkdir()
            plugins_root = home / ".gemini" / "config" / "plugins"

            other = plugins_root / "111111"
            _seed_scripts(other / "scripts")
            (other / "plugin.json").write_text(json.dumps({"name": "other"}), encoding="utf-8")

            broken = plugins_root / "222222"
            _seed_scripts(broken / "scripts")
            (broken / "plugin.json").write_text("{not valid json", encoding="utf-8")

            catalog_bnc = plugins_root / "-1870732469773246571"
            expected = _seed_scripts(catalog_bnc / "scripts")
            (catalog_bnc / "plugin.json").write_text(
                '// Marketplace manifest\n{\n  /* block comment */\n  "name": "bnc",\n}\n',
                encoding="utf-8",
            )

            resolve, _ = _load_resolver_helpers(target_cwd=workspace)
            with _chdir(workspace):
                self.assertEqual(resolve(home_dir=home), str(expected.resolve()))

    def test_resolves_skill_symlink_to_plugin_repo_and_legacy_skill_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            workspace = root / "workspace"
            workspace.mkdir()

            repo = root / "bnc-repo"
            expected = _seed_scripts(repo / "scripts")
            (repo / "plugin.json").write_text(json.dumps({"name": "bnc"}), encoding="utf-8")
            (repo / "skills" / "bnc").mkdir(parents=True)
            skill_link = home / ".gemini" / "config" / "skills" / "bnc"
            skill_link.parent.mkdir(parents=True)
            skill_link.symlink_to(repo / "skills" / "bnc")

            resolve, _ = _load_resolver_helpers(target_cwd=workspace)
            with _chdir(workspace):
                self.assertEqual(resolve(home_dir=home), str(expected.resolve()))

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            workspace = root / "workspace"
            workspace.mkdir()
            legacy_scripts = _seed_scripts(
                home / ".gemini" / "config" / "skills" / "bnc" / "scripts"
            )
            resolve, _ = _load_resolver_helpers(target_cwd=workspace)
            with _chdir(workspace):
                self.assertEqual(resolve(home_dir=home), str(legacy_scripts.resolve()))

    def test_precedence_scripts_dir_arg_and_env_override_plugin_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            workspace = root / "workspace"
            workspace.mkdir()
            _seed_scripts(home / ".gemini" / "config" / "plugins" / "bnc" / "scripts")
            env_scripts = _seed_scripts(root / "env-scripts")
            arg_scripts = _seed_scripts(root / "arg-scripts")

            os.environ["REVIEW_ROADMAP_PRS_SCRIPTS_DIR"] = str(env_scripts)
            resolve_env, _ = _load_resolver_helpers(target_cwd=workspace)
            self.assertEqual(resolve_env(home_dir=home), str(env_scripts.resolve()))

            resolve_arg, _ = _load_resolver_helpers(
                wf_args={"scripts_dir": str(arg_scripts)}, target_cwd=workspace
            )
            self.assertEqual(resolve_arg(home_dir=home), str(arg_scripts.resolve()))

    def test_repo_manifest_and_skill_layout(self):
        manifest_path = REPO_ROOT / "plugin.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        allowed_keys = {
            "$schema",
            "name",
            "displayName",
            "version",
            "description",
            "repository",
            "suggestedPrompts",
        }
        self.assertLessEqual(set(manifest.keys()), allowed_keys)
        self.assertEqual(manifest["$schema"], "https://antigravity.google/schemas/v1/plugin.json")
        self.assertEqual(manifest["name"], "bnc")
        prompts = manifest.get("suggestedPrompts", [])
        self.assertGreaterEqual(len(prompts), 1)
        self.assertLessEqual(len(prompts), 3)

        skill_path = REPO_ROOT / "skills" / "bnc" / "SKILL.md"
        self.assertTrue(skill_path.is_file())
        skill_text = skill_path.read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\n"))
        self.assertIn("\nname: bnc\n", skill_text.split("---", 2)[1])
        self.assertFalse((REPO_ROOT / "SKILL.md").exists())


if __name__ == "__main__":
    unittest.main()
