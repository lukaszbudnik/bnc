"""Shared configuration, multi-language static patterns, and path resolution for review-roadmap-prs."""

import copy
import json
import os
import pathlib
import re
import subprocess
from typing import Any, Dict, Iterable, List, Optional, Pattern, Tuple

DEFAULT_DATA_DIR_ENV = "REVIEW_ROADMAP_PRS_DATA_DIR"
SCRIPTS_DIR_ENV = "REVIEW_ROADMAP_PRS_SCRIPTS_DIR"
VALID_ROADMAP_POLICIES = ("skip", "reject", "reject-and-close")

DEFAULT_CONFIG: Dict[str, Any] = {
    "roadmap_file": "ROADMAP.md",
    "roadmap_policy": "skip",
    "exempt_labels": ["roadmap-exempt", "dependencies", "security", "release"],
    "exempt_author_associations": ["OWNER", "MEMBER"],
    "contributing_file": "CONTRIBUTING.md",
    "roadmap_heading_regex": r"^###\s+([0-9]+\.[0-9]+|[A-Z][0-9]+)\s+(.+)$",
    "roadmap_id_field_regex": r"Roadmap\s+Item\s+ID\s*:\**\s*`?([0-9]+\.[0-9]+|[A-Z][0-9]+)`?",
    "protected_patterns_extra": [],
    "dependency_patterns_extra": [],
    "suspicious_code_extra": [],
    "suspicious_code_ignore_paths": [],
    "disable_default_suspicious_patterns": False,
    "score_thresholds": {
        "merge_candidate": 85,
        "needs_work": 55,
    },
    "laya_thresholds": {
        "toxic": 0.85,
        "spam": 0.92,
        "jailbreak": 0.90,
        "prompt_injection": 0.90,
    },
}

DEFAULT_PROTECTED_PATTERNS: List[Pattern[str]] = [
    re.compile(r"^\.github/"),
    re.compile(r"(^|/)Dockerfile"),
    re.compile(r"(^|/)docker-entrypoint"),
    re.compile(r"\.sh$"),
    re.compile(r"(^|/)Makefile$"),
    re.compile(r"(^|/)gradlew(\.bat)?$"),
    re.compile(r"^gradle/wrapper/"),
    re.compile(r"(^|/)AGENTS\.md$"),
    re.compile(r"(^|/)CLAUDE\.md$"),
    re.compile(r"(^|/)GEMINI\.md$"),
    re.compile(r"^\.agents?/"),
    re.compile(r"^\.review-roadmap-prs\.json$"),
]

DEFAULT_DEPENDENCY_PATTERNS: List[Pattern[str]] = [
    re.compile(r"(^|/)go\.(mod|sum)$"),
    re.compile(r"(^|/)build\.gradle(\.kts)?$"),
    re.compile(r"(^|/)settings\.gradle(\.kts)?$"),
    re.compile(r"(^|/)gradle/libs\.versions\.toml$"),
    re.compile(r"(^|/)pom\.xml$"),
    re.compile(r"(^|/)package(-lock)?\.json$"),
    re.compile(r"(^|/)pnpm-lock\.yaml$"),
    re.compile(r"(^|/)yarn\.lock$"),
    re.compile(r"(^|/)pyproject\.toml$"),
    re.compile(r"(^|/)requirements[^/]*\.txt$"),
    re.compile(r"(^|/)poetry\.lock$"),
    re.compile(r"(^|/)uv\.lock$"),
    re.compile(r"(^|/)Cargo\.(toml|lock)$"),
]

TEST_FILE_RE = re.compile(
    r"(_test\.go$|(?:Test|Tests|IT)\.(?:java|kt)$|/test/|"
    r"(?:^|/)test_[^/]+\.py$|_test\.py$|(?:^|/)tests/.*\.(?:py|rs)$|"
    r"\.(?:test|spec)\.[jt]sx?$|/__tests__/)"
)

REMOVED_TEST_FUNC_RE = re.compile(
    r"^-\s*(func\s+Test\w+|@Test\b|def\s+test_\w+|(?:it|test)\s*\(|#\[test\])",
    re.MULTILINE,
)

ADDED_TEST_FUNC_RE = re.compile(
    r"^\+\s*(func\s+Test\w+|@Test\b|def\s+test_\w+|(?:it|test)\s*\(|#\[test\])",
    re.MULTILINE,
)

REMOVED_ASSERT_RE = re.compile(
    r"^-\s*.*(\bassert\.|\brequire\.|\bt\.(Fatal|Fatalf|Error|Errorf)\b|"
    r"\bassert(Equals|True|False|Throws|NotNull|That)\b|\bself\.assert\w+\b|"
    r"\bassert\s+|\bexpect\s*\(|\bassert(?:_eq|_ne)?!\()",
    re.MULTILINE,
)

ADDED_ASSERT_RE = re.compile(
    r"^\+\s*.*(\bassert\.|\brequire\.|\bt\.(Fatal|Fatalf|Error|Errorf)\b|"
    r"\bassert(Equals|True|False|Throws|NotNull|That)\b|\bself\.assert\w+\b|"
    r"\bassert\s+|\bexpect\s*\(|\bassert(?:_eq|_ne)?!\()",
    re.MULTILINE,
)

ADDED_SKIP_RE = re.compile(
    r"^\+\s*.*(\bt\.Skip|\b@Disabled\b|\b@Ignore\b|"
    r"@pytest\.mark\.(?:skip|xfail)|@unittest\.skip|"
    r"\b(?:it|test|describe)\.skip\s*\(|#\[ignore\])",
    re.MULTILINE,
)

DEFAULT_SUSPICIOUS_CODE_PATTERNS: List[Pattern[str]] = [
    re.compile(r"\bos/exec\b"),
    re.compile(r"\bexec\.Command\b"),
    re.compile(r"\bsys/unix\b"),
    re.compile(r"\bsyscall\."),
    re.compile(r"\bunsafe\.Pointer\b"),
    re.compile(r"\bRuntime\.getRuntime\(\)\.exec\b"),
    re.compile(r"\bProcessBuilder\b"),
    re.compile(r"\bsubprocess\.(?:Popen|run|call|check_output)\b"),
    re.compile(r"\bos\.system\s*\("),
    re.compile(r"\bchild_process\b"),
    re.compile(r"\bstd::process::Command\b"),
    re.compile(r"\bunsafe\s*\{"),
    re.compile(r"\beval\s*\("),
    re.compile(r"\bnew\s+Function\s*\("),
]


def resolve_telemetry_dir(cli_value: Optional[str] = None) -> pathlib.Path:
    """Resolve telemetry & snapshot storage directory (CLI > env var > XDG user share)."""
    if cli_value and str(cli_value).strip():
        return pathlib.Path(str(cli_value).strip()).expanduser().resolve()
    env_val = os.environ.get(DEFAULT_DATA_DIR_ENV, "").strip()
    if env_val:
        return pathlib.Path(env_val).expanduser().resolve()
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = pathlib.Path(xdg_data).expanduser() if xdg_data else (pathlib.Path.home() / ".local" / "share")
    return (base / "review-roadmap-prs").resolve()


def compile_patterns(
    base_patterns: Iterable[Pattern[str]], extra_strings: Optional[Iterable[str]] = None
) -> List[Pattern[str]]:
    """Combine precompiled base regexes with optional user-supplied pattern strings."""
    compiled = list(base_patterns)
    for raw in extra_strings or []:
        text = (raw or "").strip()
        if text:
            compiled.append(re.compile(text))
    return compiled


def _deep_merge_config(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key].update(val)
        elif val is not None:
            merged[key] = copy.deepcopy(val)
    policy = str(merged.get("roadmap_policy") or "skip").strip().lower()
    if policy not in VALID_ROADMAP_POLICIES:
        raise ValueError(
            f"Invalid roadmap_policy='{policy}'. Expected one of: {', '.join(VALID_ROADMAP_POLICIES)}"
        )
    merged["roadmap_policy"] = policy
    return merged


def load_repo_config(
    cwd: pathlib.Path,
    default_branch: str = "main",
    config_path: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Load `.review-roadmap-prs.json` safely from explicit path or base branch (never PR branch)."""
    base = copy.deepcopy(DEFAULT_CONFIG)

    if config_path:
        cfg_file = pathlib.Path(config_path).expanduser().resolve()
        if not cfg_file.is_file():
            raise FileNotFoundError(f"Config file not found: {cfg_file}")
        raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Config file must contain a JSON object: {cfg_file}")
        return _deep_merge_config(base, raw), f"file:{cfg_file}"

    branch = (default_branch or "main").strip()
    for ref in (f"origin/{branch}:.review-roadmap-prs.json", f"{branch}:.review-roadmap-prs.json"):
        proc = subprocess.run(
            ["git", "-C", str(cwd), "show", ref],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            if not isinstance(raw, dict):
                raise ValueError(f"{ref} must contain a JSON object")
            return _deep_merge_config(base, raw), f"git:{ref}"

    local_cfg = cwd / ".review-roadmap-prs.json"
    if local_cfg.is_file():
        raw = json.loads(local_cfg.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{local_cfg} must contain a JSON object")
        return _deep_merge_config(base, raw), f"local:{local_cfg}"

    return base, "defaults"
