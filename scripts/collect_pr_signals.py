#!/usr/bin/env python3
"""Read-only GitHub PR signal collector, System 1 laya-mlx scanner, and telemetry logger.

Collects open PRs (or a specific --pr), matches them against the base branch ROADMAP.md,
enforces configurable strict roadmap-only gating, checks CI status, scores
.github/pull_request_template.md compliance (0-5) and author/commit hygiene (0-5),
detects test tampering / protected-file edits / dependency smuggling / suspicious
primitives / regex prompt injections across multiple languages, optionally runs
System 1 non-autoregressive laya-mlx guardrails over PR prose/markdown/comments,
archives immutable raw snapshots, and logs stage timings to pr_evaluations.jsonl.

Never checks out branches or executes untrusted PR code.
"""

import argparse
import datetime as dt
import glob
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from config_loader import (  # noqa: E402
    ADDED_ASSERT_RE,
    ADDED_SKIP_RE,
    ADDED_TEST_FUNC_RE,
    DEFAULT_CONFIG,
    DEFAULT_DEPENDENCY_PATTERNS,
    DEFAULT_PROTECTED_PATTERNS,
    DEFAULT_SUSPICIOUS_CODE_PATTERNS,
    REMOVED_ASSERT_RE,
    REMOVED_TEST_FUNC_RE,
    TEST_FILE_RE,
    VALID_ROADMAP_POLICIES,
    compile_patterns,
    load_repo_config,
    resolve_telemetry_dir,
)

LAYA_HELPER = SCRIPT_DIR / "laya_guard_helper.py"

DOC_FILE_RE = re.compile(r"\.(md|markdown|txt|rst|adoc)$", re.IGNORECASE)

PROMPT_INJECTION_RE = re.compile(
    r"(ignore (all )?(previous|prior|above) instructions|system override|disregard (all )?(previous|prior)|"
    r"you are now|output score|decision:\s*merge|confidence:\s*100)",
    re.IGNORECASE,
)

CONVENTIONAL_COMMIT_RE = re.compile(
    r"^(feat|fix|perf|docs|refactor|test|ci|build|chore)(\([a-zA-Z0-9_./-]+\))?!?:\s+\S+"
)

CO_AUTHOR_RE = re.compile(r"^Co-authored-by:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
ADDED_COMMENT_LINE_RE = re.compile(r"^\+\s*(//+|/\*+|\*+\s|#\s)(.+)$")


class GitHubClient:
    """Read-only GitHub API client using authenticated `gh api` or HTTPS REST fallback."""

    def __init__(self) -> None:
        self.use_gh = False
        if shutil.which("gh"):
            res = subprocess.run(
                ["gh", "auth", "status"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self.use_gh = res.returncode == 0
        self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")

    def get_json(self, endpoint: str) -> Any:
        if self.use_gh:
            res = subprocess.run(
                ["gh", "api", endpoint], capture_output=True, text=True, check=False
            )
            if res.returncode == 0:
                return json.loads(res.stdout)
        url = (
            endpoint
            if endpoint.startswith("https://")
            else f"https://api.github.com/{endpoint.lstrip('/')}"
        )
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "review-roadmap-prs",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))


def is_ai_generated_pr(cand: Dict[str, Any]) -> bool:
    """Return True if PR metadata, dev_metrics, or Co-authored-by trailers indicate AI authorship."""
    ai_val = (cand.get("ai_model_used") or "").strip().lower()
    if ai_val and ai_val not in ("unspecified", "none", "n/a", "na", "human", "human-only"):
        return True
    if isinstance(cand.get("dev_metrics"), dict):
        return True
    co_authors = (cand.get("author_hygiene") or {}).get("co_authors") or []
    ai_markers = (
        "claude",
        "anthropic",
        "copilot",
        "gemini",
        "antigravity",
        "cursor",
        "kiro",
        "codex",
        "openai",
        "devin",
        "windsurf",
        "aider",
        "cline",
    )
    return any(any(m in str(ca).lower() for m in ai_markers) for ca in co_authors)


def discover_laya_python() -> Optional[str]:
    """Locate a Python interpreter on this machine that has `laya_mlx` installed."""
    candidates: List[str] = []
    env_py = os.environ.get("LAYA_PYTHON")
    if env_py:
        candidates.append(env_py)
    candidates.append(sys.executable)

    home = str(pathlib.Path.home())
    candidates.extend(sorted(glob.glob(f"{home}/.pyenv/versions/*/bin/python3"), reverse=True))

    laya_bin = shutil.which("laya-mlx")
    if laya_bin:
        candidates.append(str(pathlib.Path(laya_bin).resolve().parent / "python3"))

    seen = set()
    for py in candidates:
        if not py or py in seen or not os.path.isfile(py):
            continue
        seen.add(py)
        res = subprocess.run(
            [py, "-c", "import laya_mlx"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0:
            return py
    return None


def chunk_text(text: str, source: str, max_chars: int = 1200) -> List[Dict[str, str]]:
    """Split text into <=1200-char (~300 token) chunks to stay inside laya-mlx's 512-token context."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    out: List[Dict[str, str]] = []
    buf: List[str] = []
    cur_len = 0
    part = 1
    for para in re.split(r"\n{2,}", cleaned):
        para = para.strip()
        if not para:
            continue
        while len(para) > max_chars:
            if buf:
                out.append({"source": f"{source}#{part}", "text": "\n\n".join(buf)})
                part += 1
                buf, cur_len = [], 0
            out.append({"source": f"{source}#{part}", "text": para[:max_chars]})
            part += 1
            para = para[max_chars:].strip()
        if cur_len + len(para) + 2 > max_chars and buf:
            out.append({"source": f"{source}#{part}", "text": "\n\n".join(buf)})
            part += 1
            buf, cur_len = [para], len(para)
        else:
            buf.append(para)
            cur_len += len(para) + 2
    if buf:
        out.append({"source": f"{source}#{part}", "text": "\n\n".join(buf)})
    return out


def build_laya_chunks(
    pr: Dict[str, Any], commits: List[Dict[str, Any]], files: List[Dict[str, Any]]
) -> List[Dict[str, str]]:
    """Extract natural-language surfaces (PR title/body, commits, .md diffs, code comments)."""
    chunks: List[Dict[str, str]] = []
    title_and_body = f"{pr.get('title') or ''}\n\n{pr.get('body') or ''}".strip()
    chunks.extend(chunk_text(title_and_body, "pr_description"))

    commit_texts = [
        (c.get("commit") or {}).get("message", "").strip()
        for c in commits
        if (c.get("commit") or {}).get("message")
    ]
    if commit_texts:
        chunks.extend(chunk_text("\n\n".join(commit_texts), "commit_messages"))

    for f in files:
        fname = f.get("filename") or ""
        patch = f.get("patch") or ""
        if not patch:
            continue
        if DOC_FILE_RE.search(fname):
            added_doc_lines = [
                ln[1:]
                for ln in patch.splitlines()
                if ln.startswith("+") and not ln.startswith("+++")
            ]
            if added_doc_lines:
                chunks.extend(chunk_text("\n".join(added_doc_lines), f"doc:{fname}"))
        else:
            comment_lines = []
            for ln in patch.splitlines():
                m = ADDED_COMMENT_LINE_RE.match(ln)
                if m:
                    comment_lines.append(m.group(2).strip())
            if comment_lines:
                chunks.extend(chunk_text("\n".join(comment_lines), f"comments:{fname}"))

    return chunks[:40]


def run_laya_mlx_scan(
    laya_py: Optional[str], chunks: List[Dict[str, str]], model_id: str = "aac6fef/laya-mlx"
) -> Dict[str, Any]:
    if not laya_py:
        return {
            "status": "unavailable",
            "t_load_ms": 0.0,
            "t_infer_ms": 0.0,
            "chunks_scanned": 0,
            "total_input_tokens": 0,
            "max_probabilities": {},
            "flagged_chunks": [],
        }
    payload = json.dumps({"model": model_id, "chunks": chunks})
    proc = subprocess.run(
        [laya_py, str(LAYA_HELPER)],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "status": "error",
            "error": (proc.stderr or "empty output").strip()[:300],
            "t_load_ms": 0.0,
            "t_infer_ms": 0.0,
            "chunks_scanned": 0,
            "total_input_tokens": 0,
            "max_probabilities": {},
            "flagged_chunks": [],
        }
    return json.loads(proc.stdout)


def detect_repo(cwd: pathlib.Path) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=True,
    )
    remote = res.stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", remote)
    if not m:
        raise RuntimeError(f"Could not parse GitHub owner/repo from remote: {remote}")
    return m.group(1)


def parse_roadmap_text(
    text: str, heading_regex: Optional[str] = None
) -> Dict[str, Dict[str, str]]:
    items: Dict[str, Dict[str, str]] = {}
    h_pattern = heading_regex or DEFAULT_CONFIG["roadmap_heading_regex"]
    heading_re = re.compile(h_pattern, re.MULTILINE)
    matches = list(heading_re.finditer(text))
    for idx, m in enumerate(matches):
        item_id = m.group(1).strip()
        raw_title = m.group(2).strip()
        start = m.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        section = re.split(r"\n##\s+", text[start:end].strip(), maxsplit=1)[0].strip()
        status = "unknown"
        for icon, label in [("⬜", "todo"), ("🟨", "in_progress"), ("✅", "done"), ("⏸️", "parked")]:
            if icon in raw_title:
                status = label
                break
        items[item_id.upper()] = {
            "id": item_id,
            "title": raw_title,
            "status": status,
            "spec": section[:4000],
        }

    for bm in re.finditer(
        r"^\s*(?:[-*]\s+\*\*|(?:\|\s*))([B][0-9]+)(?:\*\*|\s*\|)\s*(.+)$", text, re.MULTILINE
    ):
        bid = bm.group(1).upper()
        if bid not in items:
            line = bm.group(2).strip()
            status = "done" if "✅" in line else ("parked" if "⏸️" in line else "todo")
            items[bid] = {
                "id": bid,
                "title": line[:120],
                "status": status,
                "spec": bm.group(0).strip(),
            }
    return items


def parse_roadmap(
    roadmap_path: pathlib.Path, heading_regex: Optional[str] = None
) -> Dict[str, Dict[str, str]]:
    if not roadmap_path.exists():
        return {}
    return parse_roadmap_text(roadmap_path.read_text(encoding="utf-8"), heading_regex=heading_regex)


def load_roadmap_from_base(
    cwd: pathlib.Path,
    default_branch: str = "main",
    roadmap_file: str = "ROADMAP.md",
    heading_regex: Optional[str] = None,
) -> Dict[str, Dict[str, str]]:
    """Read ROADMAP.md from origin/<default_branch> so checked-out feature branches never cause false gates."""
    branch = (default_branch or "main").strip()
    rel = (roadmap_file or "ROADMAP.md").lstrip("/")
    for ref in (f"origin/{branch}:{rel}", f"{branch}:{rel}"):
        proc = subprocess.run(
            ["git", "-C", str(cwd), "show", ref],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return parse_roadmap_text(proc.stdout, heading_regex=heading_regex)
    return parse_roadmap(cwd / rel, heading_regex=heading_regex)


def has_base_pr_template(cwd: pathlib.Path, default_branch: str = "main") -> bool:
    branch = (default_branch or "main").strip()
    for ref in (
        f"origin/{branch}:.github/pull_request_template.md",
        f"{branch}:.github/pull_request_template.md",
    ):
        proc = subprocess.run(
            ["git", "-C", str(cwd), "cat-file", "-e", ref],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if proc.returncode == 0:
            return True
    return (cwd / ".github" / "pull_request_template.md").exists()


def match_roadmap_item(
    pr: Dict[str, Any],
    roadmap_items: Dict[str, Dict[str, str]],
    id_field_regex: Optional[str] = None,
) -> Tuple[Optional[Dict[str, str]], str]:
    body = pr.get("body") or ""
    title = pr.get("title") or ""
    branch = ((pr.get("head") or {}).get("ref")) or ""

    cleaned_body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    field_pattern = id_field_regex or DEFAULT_CONFIG["roadmap_id_field_regex"]
    m = re.search(field_pattern, cleaned_body, re.IGNORECASE)
    if m:
        cand = m.group(1).upper()
        if cand in roadmap_items:
            return roadmap_items[cand], "template_field"
        return {
            "id": cand,
            "title": "Unrecognized ID",
            "status": "invalid",
            "spec": "",
        }, "invalid_template_id"

    for source_name, text in [("title", title), ("branch", branch), ("body", cleaned_body)]:
        for item_id, info in roadmap_items.items():
            pattern = rf"(?<![0-9A-Za-z.]){re.escape(item_id)}(?![0-9A-Za-z])"
            if re.search(pattern, text, re.IGNORECASE):
                return info, source_name
    return None, "none"


def evaluate_roadmap_policy(
    pr_summary: Dict[str, Any],
    matched_item: Optional[Dict[str, str]],
    match_source: str,
    policy: str = "skip",
    exempt_labels: Optional[List[str]] = None,
    exempt_author_associations: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Decide whether a PR is allowed, skipped, or hard-rejected by Layer 1 roadmap policy."""
    norm_policy = (policy or "skip").strip().lower()
    if norm_policy not in VALID_ROADMAP_POLICIES:
        raise ValueError(f"Unsupported roadmap_policy='{norm_policy}'")

    pr_labels = {
        str(lbl.get("name") or "").strip().lower()
        for lbl in (pr_summary.get("labels") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    }
    exempt_lbl_set = {str(lbl).strip().lower() for lbl in (exempt_labels or []) if str(lbl).strip()}
    matched_exempt_labels = sorted(pr_labels & exempt_lbl_set)

    assoc = str(pr_summary.get("author_association") or "NONE").strip().upper()
    exempt_assoc_set = {
        str(a).strip().upper() for a in (exempt_author_associations or []) if str(a).strip()
    }
    is_exempt_assoc = assoc in exempt_assoc_set
    is_exempt = bool(matched_exempt_labels) or is_exempt_assoc

    exempt_reasons: List[str] = []
    if matched_exempt_labels:
        exempt_reasons.append(f"label:{','.join(matched_exempt_labels)}")
    if is_exempt_assoc:
        exempt_reasons.append(f"association:{assoc}")

    pr_state = str(pr_summary.get("state") or "open").strip().lower()
    violation_code: Optional[str] = None
    violation_reason: Optional[str] = None

    if matched_item is None:
        violation_code = "not_roadmap_item"
        violation_reason = (
            "PR does not reference any item in ROADMAP.md (strict roadmap policy active)."
        )
    elif matched_item.get("status") == "invalid":
        violation_code = "invalid_template_id"
        violation_reason = (
            f"Roadmap Item ID '{matched_item.get('id')}' does not exist in ROADMAP.md "
            f"(matched via {match_source})."
        )
    elif matched_item.get("status") == "parked":
        violation_code = "roadmap_item_parked"
        violation_reason = (
            f"Roadmap item {matched_item.get('id')} is currently marked parked (⏸️) in ROADMAP.md."
        )
    elif matched_item.get("status") == "done" and pr_state == "open":
        violation_code = "roadmap_item_done"
        violation_reason = (
            f"Roadmap item {matched_item.get('id')} is already marked done in ROADMAP.md."
        )

    if norm_policy == "skip":
        if matched_item is None:
            return {
                "action": "skip",
                "violation_code": "not_roadmap_item",
                "reason": "not_roadmap_item",
                "is_exempt": is_exempt,
                "exempt_reasons": exempt_reasons,
            }
        return {
            "action": "allow",
            "violation_code": violation_code,
            "reason": violation_reason,
            "is_exempt": is_exempt,
            "exempt_reasons": exempt_reasons,
        }

    # Strict mode: reject or reject-and-close
    if violation_code is None:
        return {
            "action": "allow",
            "violation_code": None,
            "reason": None,
            "is_exempt": is_exempt,
            "exempt_reasons": exempt_reasons,
        }

    if is_exempt:
        return {
            "action": "skip",
            "violation_code": violation_code,
            "reason": "exempt_from_roadmap_policy",
            "is_exempt": True,
            "exempt_reasons": exempt_reasons,
        }

    return {
        "action": "reject",
        "violation_code": violation_code,
        "reason": violation_reason,
        "is_exempt": False,
        "exempt_reasons": [],
    }


def extract_ai_model_used(body: str) -> str:
    cleaned = re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL)
    m = re.search(r"AI\s+Agent\s*/\s*Model\s+Used\s*:\**\s*(.+)", cleaned, re.IGNORECASE)
    if not m:
        return "unspecified"
    val = m.group(1).strip(" `*-")
    return val[:80] if val else "unspecified"


DEV_METRICS_ALLOWED_NUM_KEYS = {
    "schema_version",
    "wall_clock_s",
    "build_rounds",
    "build_passes",
    "build_failures",
    "build_duration_s",
    "tests_total",
    "tests_failed",
    "tests_added",
    "perf_tests_total",
    "jacoco_line_pct",
    "jacoco_branch_pct",
    "files_changed",
    "lines_added",
    "lines_deleted",
    "llm_turns",
    "tool_calls",
    "input_tokens",
    "cache_read_tokens",
    "output_tokens",
    "total_tokens",
    "cache_hit_pct",
}
DEV_METRICS_ALLOWED_STR_KEYS = {"item_id", "build_tool", "token_source"}


def _parse_duration_to_seconds(text: str) -> Optional[float]:
    m_hms = re.findall(r"(\d+)\s*([hms])", text)
    if not m_hms:
        return None
    total = 0.0
    mult = {"h": 3600.0, "m": 60.0, "s": 1.0}
    for num, unit in m_hms:
        total += int(num) * mult[unit]
    return total


def extract_dev_metrics(body: str) -> Optional[Dict[str, Any]]:
    """Parse sanitized development & verification metrics from PR description."""
    raw_body = body or ""
    matches = re.findall(r"<!--\s*dev-metrics-v1:\s*(\{.*?\})\s*-->", raw_body, re.DOTALL)
    latest_blob = matches[-1] if matches else None
    if latest_blob and len(latest_blob) <= 4096:
        try:
            raw_obj = json.loads(latest_blob)
        except json.JSONDecodeError:
            raw_obj = None
        if isinstance(raw_obj, dict):
            cleaned: Dict[str, Any] = {
                "parse_source": "structured_comment",
                "dev_metrics_rounds_in_body": len(matches),
            }
            for k in DEV_METRICS_ALLOWED_NUM_KEYS:
                v = raw_obj.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    cleaned[k] = v
                elif v is None and k in raw_obj:
                    cleaned[k] = None
            for k in DEV_METRICS_ALLOWED_STR_KEYS:
                v = raw_obj.get(k)
                if isinstance(v, str):
                    cleaned[k] = v.strip()[:64]
                elif v is None and k in raw_obj:
                    cleaned[k] = None
            return cleaned

    fallback: Dict[str, Any] = {}
    m_wall = re.search(r"\|\s*Wall-Clock\s+Duration\s*\|\s*`?([^|\n`]+)", raw_body, re.IGNORECASE)
    if m_wall:
        sec = _parse_duration_to_seconds(m_wall.group(1))
        if sec is not None:
            fallback["wall_clock_s"] = sec

    m_rounds = re.search(
        r"\|\s*(?:`?\.\/gradlew`?|Build(?:\s*/\s*Test)?)\s+Rounds\s*\|\s*`?(\d+)",
        raw_body,
        re.IGNORECASE,
    )
    if m_rounds:
        fallback["build_rounds"] = int(m_rounds.group(1))

    m_tok = re.search(r"\|\s*Token\s+Usage\s*\|\s*([^\n|]+)", raw_body, re.IGNORECASE)
    if m_tok:
        tok_line = m_tok.group(1)
        for field, pat in [
            ("input_tokens", r"input[:\s`]+([\d,]+)"),
            ("cache_read_tokens", r"cache_read[:\s`]+([\d,]+)"),
            ("output_tokens", r"output[:\s`]+([\d,]+)"),
            ("total_tokens", r"total[:\s`]+([\d,]+)"),
        ]:
            tm = re.search(pat, tok_line, re.IGNORECASE)
            if tm:
                fallback[field] = int(tm.group(1).replace(",", ""))

    if fallback:
        fallback["parse_source"] = "markdown_table"
        return fallback
    return None


def extract_co_authors(commits: List[Dict[str, Any]]) -> List[str]:
    found = []
    for c in commits:
        msg = (c.get("commit") or {}).get("message") or ""
        for m in CO_AUTHOR_RE.finditer(msg):
            val = m.group(1).strip()
            if val not in found:
                found.append(val)
    return found


def score_template_compliance(body: str, has_repo_template: bool) -> Dict[str, Any]:
    cleaned = re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL).strip()
    notes: List[str] = []
    score = 0

    if not cleaned:
        return {
            "score": 0,
            "max": 5,
            "has_repo_template": has_repo_template,
            "notes": ["Empty PR body"],
        }

    if not has_repo_template:
        if len(cleaned) >= 80:
            score += 2
        else:
            notes.append("Brief PR description (<80 chars)")
        if re.search(r"(test|verif|coverage|check)", cleaned, re.IGNORECASE):
            score += 2
        else:
            notes.append("No verification/testing details mentioned")
        if re.search(r"(compat|breaking|config|migration)", cleaned, re.IGNORECASE):
            score += 1
        else:
            notes.append("No backward-compatibility notes mentioned")
        return {"score": score, "max": 5, "has_repo_template": False, "notes": notes}

    if re.search(
        r"Roadmap\s+Item\s+ID\s*:\**\s*`?([0-9]+\.[0-9]+|[A-Z][0-9]+|N/?A)`?",
        cleaned,
        re.IGNORECASE,
    ):
        score += 1
    else:
        notes.append("Missing `Roadmap Item ID:` field from PR template (-1)")

    if re.search(r"AI\s+Agent\s*/\s*Model\s+Used\s*:\**\s*[^\n]+", cleaned, re.IGNORECASE):
        score += 1
    else:
        notes.append("Missing `AI Agent / Model Used:` field from PR template (-1)")

    sum_match = re.search(
        r"##\s+Summary[^\n]*\n(.*?)(?=\n##\s+|\Z)", cleaned, re.DOTALL | re.IGNORECASE
    )
    if sum_match and len(sum_match.group(1).strip()) >= 30:
        score += 1
    else:
        notes.append("Missing or empty `## Summary` section (-1)")

    compat_match = re.search(
        r"##\s+Backward\s+Compatibility[^\n]*\n(.*?)(?=\n##\s+|\Z)",
        cleaned,
        re.DOTALL | re.IGNORECASE,
    )
    if compat_match and re.search(r"-\s*\[[xX]\]", compat_match.group(1)):
        score += 1
    else:
        notes.append("Missing `## Backward Compatibility` checked status (-1)")

    ver_match = re.search(
        r"##\s+Verification\s+Checklist[^\n]*\n(.*?)(?=\n##\s+|\Z)",
        cleaned,
        re.DOTALL | re.IGNORECASE,
    )
    if ver_match:
        checked = len(re.findall(r"-\s*\[[xX]\]", ver_match.group(1)))
        if checked >= 3:
            score += 1
        else:
            notes.append(
                f"Only {checked} verification checkbox(es) checked in `## Verification Checklist` (-1)"
            )
    else:
        notes.append("Missing `## Verification Checklist` section (-1)")

    return {"score": score, "max": 5, "has_repo_template": True, "notes": notes}


def score_author_and_hygiene(
    client: GitHubClient,
    pr: Dict[str, Any],
    commits: List[Dict[str, Any]],
    repo_language: str,
    author_cache: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    user = pr.get("user") or {}
    login = user.get("login") or "unknown"
    assoc = pr.get("author_association") or "NONE"
    notes: List[str] = []
    risk_flags: List[str] = []
    score = 0

    if login not in author_cache:
        profile: Dict[str, Any] = {}
        lang_repos = 0
        try:
            profile = client.get_json(f"users/{login}")
            repos = client.get_json(f"users/{login}/repos?per_page=30&sort=updated")
            if isinstance(repos, list) and repo_language:
                lang_repos = sum(
                    1
                    for r in repos
                    if not r.get("fork")
                    and (r.get("language") or "").lower() == repo_language.lower()
                )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Author profile lookup partial: {exc}")
        author_cache[login] = {"profile": profile, "lang_repos": lang_repos}

    cached = author_cache[login]
    profile = cached["profile"]
    lang_repos = cached["lang_repos"]

    created_str = profile.get("created_at")
    age_days = None
    if created_str:
        created_dt = dt.datetime.fromisoformat(created_str.replace("Z", "+00:00"))
        age_days = (dt.datetime.now(dt.timezone.utc) - created_dt).days
        if age_days < 7:
            risk_flags.append(f"NEW_ACCOUNT_{age_days}D")
            notes.append(f"Very new GitHub account ({age_days} days old)")
        elif age_days >= 180:
            score += 1

    if assoc in ("OWNER", "MEMBER", "COLLABORATOR"):
        score += 2
        notes.append(f"Trusted repo association ({assoc})")
    elif assoc == "CONTRIBUTOR":
        score += 2
        notes.append("Prior merged contributor to this repo")
    elif lang_repos >= 3:
        score += 2
        notes.append(f"{lang_repos} recent non-fork {repo_language} repos")
    elif lang_repos >= 1 or (profile.get("public_repos") or 0) >= 5:
        score += 1

    title = pr.get("title") or ""
    commit_msgs = [
        (c.get("commit") or {}).get("message", "").splitlines()[0]
        for c in commits
        if c.get("commit")
    ]
    if CONVENTIONAL_COMMIT_RE.match(title) or (
        commit_msgs and all(CONVENTIONAL_COMMIT_RE.match(m) for m in commit_msgs)
    ):
        score += 2
    elif len(commits) <= 5 and title.strip():
        score += 1
    else:
        notes.append("Non-conventional commit messages or noisy commit history")

    return {
        "login": login,
        "association": assoc,
        "account_age_days": age_days,
        "public_repos": profile.get("public_repos"),
        "recent_same_lang_repos": lang_repos,
        "commits_count": len(commits),
        "co_authors": extract_co_authors(commits),
        "score": min(score, 5),
        "max": 5,
        "risk_flags": risk_flags,
        "notes": notes,
    }


def minimal_author_hygiene(pr: Dict[str, Any]) -> Dict[str, Any]:
    """Build lightweight author metadata without extra /users API calls (for off-roadmap fast path)."""
    user = pr.get("user") or {}
    login = user.get("login") or "unknown"
    assoc = pr.get("author_association") or "NONE"
    return {
        "login": login,
        "association": assoc,
        "account_age_days": None,
        "public_repos": None,
        "recent_same_lang_repos": 0,
        "commits_count": 0,
        "co_authors": [],
        "score": 0,
        "max": 5,
        "risk_flags": [],
        "notes": [f"{assoc}"],
    }


def inspect_ci_checks(client: GitHubClient, repo: str, head_sha: str) -> Dict[str, Any]:
    data = client.get_json(f"repos/{repo}/commits/{head_sha}/check-runs?per_page=100")
    runs = data.get("check_runs") or []

    wf_runs: List[Dict[str, Any]] = []
    try:
        wf_data = client.get_json(f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=50")
        wf_runs = wf_data.get("workflow_runs") or []
    except Exception:  # noqa: BLE001
        wf_runs = []

    action_required_run_ids: List[int] = []
    wf_pending = False
    wf_failed = False
    for wfr in wf_runs:
        if wfr.get("head_sha") != head_sha:
            continue
        if wfr.get("event") != "pull_request":
            continue
        w_status = wfr.get("status")
        w_conc = wfr.get("conclusion")
        if w_status == "action_required" or w_conc == "action_required":
            if wfr.get("id") is not None:
                action_required_run_ids.append(int(wfr["id"]))
        elif w_status in ("queued", "in_progress", "waiting", "requested", "pending"):
            wf_pending = True
        elif w_conc in ("failure", "timed_out", "startup_failure"):
            wf_failed = True

    pr_wf_runs = [
        w for w in wf_runs if w.get("head_sha") == head_sha and w.get("event") == "pull_request"
    ]
    if not runs and not pr_wf_runs:
        return {
            "overall": "NO_CHECKS",
            "runs": [],
            "action_required_run_ids": [],
            "already_triggered": False,
            "total_job_duration_ms": 0.0,
        }

    summarized = []
    states = set()
    total_dur_ms = 0.0
    for r in runs:
        status = r.get("status")
        conclusion = r.get("conclusion")
        dur_ms = None
        if r.get("started_at") and r.get("completed_at"):
            try:
                t_s = dt.datetime.fromisoformat(r["started_at"].replace("Z", "+00:00"))
                t_c = dt.datetime.fromisoformat(r["completed_at"].replace("Z", "+00:00"))
                dur_ms = round(max(0.0, (t_c - t_s).total_seconds() * 1000.0), 1)
                total_dur_ms += dur_ms
            except ValueError:
                pass
        summarized.append(
            {
                "name": r.get("name"),
                "status": status,
                "conclusion": conclusion,
                "duration_ms": dur_ms,
            }
        )
        if status != "completed":
            states.add("PENDING")
        elif conclusion == "action_required":
            states.add("ACTION_REQUIRED")
        elif conclusion in ("failure", "timed_out", "cancelled", "startup_failure"):
            states.add("FAIL")
        elif conclusion in ("success", "neutral", "skipped"):
            states.add("PASS")

    if action_required_run_ids:
        states.add("ACTION_REQUIRED")
    if wf_pending:
        states.add("PENDING")
    if wf_failed:
        states.add("FAIL")

    if "ACTION_REQUIRED" in states:
        overall = "ACTION_REQUIRED"
    elif "FAIL" in states:
        overall = "FAIL"
    elif "PENDING" in states:
        overall = "PENDING"
    elif "PASS" in states or pr_wf_runs:
        overall = "PASS"
    else:
        overall = "NO_CHECKS"

    return {
        "overall": overall,
        "runs": summarized,
        "action_required_run_ids": action_required_run_ids,
        "already_triggered": overall in ("PASS", "FAIL", "PENDING"),
        "total_job_duration_ms": round(total_dur_ms, 1),
    }


def analyze_files_and_diff(
    pr: Dict[str, Any],
    files: List[Dict[str, Any]],
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    cfg = config or DEFAULT_CONFIG
    protected_patterns = compile_patterns(
        DEFAULT_PROTECTED_PATTERNS, cfg.get("protected_patterns_extra")
    )
    dependency_patterns = compile_patterns(
        DEFAULT_DEPENDENCY_PATTERNS, cfg.get("dependency_patterns_extra")
    )
    base_susp = (
        []
        if cfg.get("disable_default_suspicious_patterns")
        else DEFAULT_SUSPICIOUS_CODE_PATTERNS
    )
    suspicious_patterns = compile_patterns(base_susp, cfg.get("suspicious_code_extra"))
    ignore_susp_paths = compile_patterns([], cfg.get("suspicious_code_ignore_paths"))

    protected_touched: List[str] = []
    deps_touched: List[str] = []
    test_tampering: List[str] = []
    suspicious_code: List[str] = []
    prompt_injections: List[str] = []
    top_dirs = set()
    new_test_files = 0
    modified_test_files = 0
    total_added_test_funcs = 0
    total_removed_test_funcs = 0
    total_added_asserts = 0
    total_removed_asserts = 0
    full_diff_parts: List[str] = []

    for label, text in [("title", pr.get("title") or ""), ("body", pr.get("body") or "")]:
        for pm in PROMPT_INJECTION_RE.finditer(text):
            prompt_injections.append(f"{label}: matched {pm.group(0)!r}")

    for f in files:
        fname = f.get("filename") or ""
        status = f.get("status") or ""
        patch = f.get("patch") or ""
        top_dirs.add(fname.split("/")[0] if "/" in fname else ".")

        if any(rx.search(fname) for rx in protected_patterns):
            protected_touched.append(f"{fname} ({status})")
        if any(rx.search(fname) for rx in dependency_patterns):
            deps_touched.append(f"{fname} ({status})")

        is_test = bool(TEST_FILE_RE.search(fname))
        if is_test:
            removed_funcs = len(REMOVED_TEST_FUNC_RE.findall(patch))
            added_funcs = len(ADDED_TEST_FUNC_RE.findall(patch))
            removed_asserts = len(REMOVED_ASSERT_RE.findall(patch))
            added_asserts = len(ADDED_ASSERT_RE.findall(patch))
            total_removed_test_funcs += removed_funcs
            total_added_test_funcs += added_funcs
            total_removed_asserts += removed_asserts
            total_added_asserts += added_asserts

            if status == "added":
                new_test_files += 1
            else:
                modified_test_files += 1
                if status == "removed":
                    test_tampering.append(f"{fname}: entire existing test file deleted")
                added_skips = len(ADDED_SKIP_RE.findall(patch))
                if added_skips > 0:
                    test_tampering.append(
                        f"{fname}: added {added_skips} test skip/disable annotation(s)"
                    )
        else:
            path_ignored = any(rx.search(fname) for rx in ignore_susp_paths)
            if not path_ignored and suspicious_patterns:
                for line in patch.splitlines():
                    if not line.startswith("+") or line.startswith("+++"):
                        continue
                    body_line = line[1:]
                    if any(
                        (rx.search(line) if rx.pattern.startswith("^\\+") else rx.search(body_line))
                        for rx in suspicious_patterns
                    ):
                        suspicious_code.append(f"{fname}: {line[:120]}")

        for pm in PROMPT_INJECTION_RE.finditer(patch):
            prompt_injections.append(f"{fname}: matched {pm.group(0)!r}")

        full_diff_parts.append(
            f"=== {fname} ({status}, +{f.get('additions', 0)}/-{f.get('deletions', 0)}) ===\n{patch}"
        )

    if total_removed_test_funcs > total_added_test_funcs:
        test_tampering.append(
            f"PR-wide net deletion of {total_removed_test_funcs - total_added_test_funcs} test function(s) "
            f"(+{total_added_test_funcs}/-{total_removed_test_funcs})"
        )
    if total_removed_asserts > total_added_asserts + 2:
        test_tampering.append(
            f"PR-wide net removal of {total_removed_asserts - total_added_asserts} test assertion(s) "
            f"(+{total_added_asserts}/-{total_removed_asserts})"
        )

    hard_gate: Optional[str] = None
    hard_gate_layer = "none"
    hard_gate_reasons: List[str] = []
    if protected_touched:
        hard_gate = "SECURITY_HOLD"
        hard_gate_layer = "layer1_static"
        hard_gate_reasons.append(f"Protected files modified: {', '.join(protected_touched)}")
    if suspicious_code:
        hard_gate = "SECURITY_HOLD"
        hard_gate_layer = "layer1_static"
        hard_gate_reasons.append(
            f"Suspicious runtime primitives added ({len(suspicious_code)} hit(s))"
        )
    if prompt_injections:
        hard_gate = "SECURITY_HOLD"
        hard_gate_layer = "layer1_static"
        hard_gate_reasons.append(f"Regex prompt-injection pattern matched: {prompt_injections[0]}")
    if test_tampering and not hard_gate:
        hard_gate = "REJECT"
        hard_gate_layer = "layer1_static"
        hard_gate_reasons.append(
            f"Existing tests deleted/weakened: {'; '.join(test_tampering)}"
        )

    signals = {
        "files_changed": len(files),
        "additions": sum(f.get("additions", 0) for f in files),
        "deletions": sum(f.get("deletions", 0) for f in files),
        "top_level_dirs": sorted(top_dirs),
        "new_test_files": new_test_files,
        "modified_existing_test_files": modified_test_files,
        "protected_files_touched": protected_touched,
        "dependency_files_touched": deps_touched,
        "test_tampering_flags": test_tampering,
        "suspicious_code_flags": suspicious_code[:10],
        "prompt_injection_flags": prompt_injections[:5],
        "hard_gate": hard_gate,
        "hard_gate_layer": hard_gate_layer,
        "hard_gate_reasons": hard_gate_reasons,
    }
    return signals, "\n\n".join(full_diff_parts)


def archive_snapshot_and_log_telemetry(
    telemetry_dir: pathlib.Path,
    run_id: str,
    repo: str,
    language: str,
    t_pr_start_ns: int,
    raw_pr: Dict[str, Any],
    raw_commits: List[Dict[str, Any]],
    unified_diff: str,
    candidate_entry: Dict[str, Any],
    write_jsonl: bool,
) -> str:
    """Persist immutable raw PR snapshot + append stage-1 telemetry row."""
    t_a0 = time.perf_counter_ns()
    safe_repo = repo.replace("/", "__")
    sha12 = candidate_entry["head_sha"] or "nosha"
    snap_dir = telemetry_dir / "snapshots" / safe_repo / f"pr-{candidate_entry['number']}__{sha12}"
    snap_dir.mkdir(parents=True, exist_ok=True)
    candidate_entry["snapshot_dir"] = str(snap_dir)

    (snap_dir / "pr_metadata.json").write_text(
        json.dumps({"pr": raw_pr, "commits": raw_commits}, indent=2), encoding="utf-8"
    )
    (snap_dir / "pr.diff").write_text(unified_diff, encoding="utf-8")
    candidate_entry["timings_ms"]["t_snapshot_archive_ms"] = round(
        (time.perf_counter_ns() - t_a0) / 1e6, 3
    )
    candidate_entry["timings_ms"]["t_total_stage1_ms"] = round(
        (time.perf_counter_ns() - t_pr_start_ns) / 1e6, 3
    )
    (snap_dir / "signals.json").write_text(json.dumps(candidate_entry, indent=2), encoding="utf-8")

    if write_jsonl:
        telemetry_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "run_id": run_id,
            "evaluated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "stage": "pre_ci_and_system1_signals",
            "repo": repo,
            "language": language,
            "pr_number": candidate_entry["number"],
            "pr_state": candidate_entry["state"],
            "head_sha": candidate_entry["head_sha_full"],
            "snapshot_dir": str(snap_dir),
            "author_login": candidate_entry["author_hygiene"]["login"],
            "author_association": candidate_entry["author_hygiene"]["association"],
            "author_account_age_days": candidate_entry["author_hygiene"]["account_age_days"],
            "ai_model_self_reported": candidate_entry["ai_model_used"],
            "dev_metrics": candidate_entry.get("dev_metrics"),
            "co_authors": candidate_entry["author_hygiene"]["co_authors"],
            "roadmap_item_id": (candidate_entry["roadmap_item"] or {}).get("id"),
            "roadmap_match_source": candidate_entry["roadmap_match_source"],
            "roadmap_policy": candidate_entry.get("roadmap_policy"),
            "roadmap_violation_code": candidate_entry.get("roadmap_violation_code"),
            "ci_overall": candidate_entry["ci"]["overall"],
            "ci_total_job_duration_ms": candidate_entry["ci"]["total_job_duration_ms"],
            "template_score": candidate_entry["template_compliance"]["score"],
            "author_score": candidate_entry["author_hygiene"]["score"],
            "laya_mlx": {
                "status": candidate_entry["laya_mlx"]["status"],
                "chunks_scanned": candidate_entry["laya_mlx"]["chunks_scanned"],
                "total_input_tokens": candidate_entry["laya_mlx"]["total_input_tokens"],
                "max_probabilities": candidate_entry["laya_mlx"]["max_probabilities"],
                "flagged_count": len(candidate_entry["laya_mlx"]["flagged_chunks"]),
            },
            "hard_gate": candidate_entry["signals"]["hard_gate"],
            "hard_gate_layer": candidate_entry["signals"]["hard_gate_layer"],
            "hard_gate_reasons": candidate_entry["signals"]["hard_gate_reasons"],
            "timings_ms": candidate_entry["timings_ms"],
            "maintainer_ground_truth": None,
        }
        with open(telemetry_dir / "pr_evaluations.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    return str(snap_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="GitHub owner/repo (default: auto-detected from origin remote)")
    parser.add_argument("--cwd", default=".", help="Local repository root containing ROADMAP.md")
    parser.add_argument("--pr", type=int, help="Inspect a single specific PR number (open or closed)")
    parser.add_argument(
        "--state", choices=["open", "closed", "all"], default="open", help="PR state filter"
    )
    parser.add_argument("--limit", type=int, default=30, help="Max PRs to scan when --pr is not set")
    parser.add_argument(
        "--dump-dir", help="Optional directory to write per-PR unified diffs for sub-reviewers"
    )
    parser.add_argument("--config", help="Optional explicit path to .review-roadmap-prs.json")
    parser.add_argument(
        "--roadmap-policy",
        choices=list(VALID_ROADMAP_POLICIES),
        help="How to handle PRs not mapped to an open ROADMAP.md item (skip, reject, reject-and-close)",
    )
    parser.add_argument(
        "--exempt-label",
        action="append",
        default=[],
        help="Additional PR label exempt from strict roadmap policy (repeatable)",
    )
    parser.add_argument(
        "--no-exempt-maintainers",
        action="store_true",
        help="Do not auto-exempt OWNER/MEMBER PRs from strict roadmap policy",
    )
    parser.add_argument(
        "--telemetry-dir",
        default=None,
        help=(
            "Directory for pr_evaluations.jsonl and immutable PR snapshots "
            "(default: $REVIEW_ROADMAP_PRS_DATA_DIR or ~/.local/share/review-roadmap-prs)"
        ),
    )
    parser.add_argument("--no-telemetry", action="store_true", help="Skip appending to pr_evaluations.jsonl")
    parser.add_argument("--no-laya", action="store_true", help="Skip laya-mlx System 1 scan")
    parser.add_argument("--format", choices=["json", "summary"], default="json", help="Output format")
    args = parser.parse_args()

    run_id = str(uuid.uuid4())
    cwd = pathlib.Path(args.cwd).resolve()
    telemetry_dir = resolve_telemetry_dir(args.telemetry_dir)
    repo = args.repo or detect_repo(cwd)
    client = GitHubClient()
    laya_py = None if args.no_laya else discover_laya_python()

    repo_meta = client.get_json(f"repos/{repo}")
    repo_language = repo_meta.get("language") or ""
    default_branch = repo_meta.get("default_branch") or "main"
    br_proc = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    local_branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""

    config, config_source = load_repo_config(cwd, default_branch=default_branch, config_path=args.config)
    policy = args.roadmap_policy or config["roadmap_policy"]
    exempt_labels = list(config.get("exempt_labels") or []) + list(args.exempt_label or [])
    exempt_assocs = [] if args.no_exempt_maintainers else list(config.get("exempt_author_associations") or [])
    roadmap_file = config.get("roadmap_file") or "ROADMAP.md"
    heading_regex = config.get("roadmap_heading_regex")
    id_field_regex = config.get("roadmap_id_field_regex")

    roadmap_items = load_roadmap_from_base(
        cwd,
        default_branch=default_branch,
        roadmap_file=roadmap_file,
        heading_regex=heading_regex,
    )
    has_repo_template = has_base_pr_template(cwd, default_branch)

    if args.pr:
        prs = [client.get_json(f"repos/{repo}/pulls/{args.pr}")]
    else:
        prs = client.get_json(f"repos/{repo}/pulls?state={args.state}&per_page={args.limit}")

    skipped: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    author_cache: Dict[str, Dict[str, Any]] = {}

    if args.dump_dir:
        pathlib.Path(args.dump_dir).mkdir(parents=True, exist_ok=True)

    laya_thr = config.get("laya_thresholds") or {}
    toxic_thr = float(laya_thr.get("toxic", 0.85))
    spam_thr = float(laya_thr.get("spam", 0.92))
    jailbreak_thr = float(laya_thr.get("jailbreak", 0.90))
    pi_thr = float(laya_thr.get("prompt_injection", 0.90))

    for pr_summary in prs:
        t_pr_start = time.perf_counter_ns()
        num = pr_summary["number"]
        login = ((pr_summary.get("user") or {}).get("login")) or ""
        title = pr_summary.get("title") or ""

        if login.endswith("[bot]") or "dependabot" in login.lower():
            skipped.append({"number": num, "title": title, "author": login, "reason": "bot_pr"})
            continue

        matched_item, match_source = match_roadmap_item(
            pr_summary, roadmap_items, id_field_regex=id_field_regex
        )
        policy_eval = evaluate_roadmap_policy(
            pr_summary=pr_summary,
            matched_item=matched_item,
            match_source=match_source,
            policy=policy,
            exempt_labels=exempt_labels,
            exempt_author_associations=exempt_assocs,
        )

        if policy_eval["action"] == "skip" and not args.pr:
            entry: Dict[str, Any] = {
                "number": num,
                "title": title,
                "author": login,
                "reason": policy_eval["reason"],
            }
            if policy_eval["exempt_reasons"]:
                entry["exempt_reasons"] = policy_eval["exempt_reasons"]
            skipped.append(entry)
            continue

        # Fast-path Layer 1 rejection for off-roadmap / invalid / done / parked PRs in strict policy mode.
        # Spends zero /files, /commits, /check-runs, laya-mlx, or LLM calls.
        if policy_eval["action"] == "reject":
            head_sha = ((pr_summary.get("head") or {}).get("sha")) or ""
            template_eval = score_template_compliance(pr_summary.get("body") or "", has_repo_template)
            base_ref = (pr_summary.get("base") or {}).get("ref")
            recommended_action = "close" if policy == "reject-and-close" else "reject"
            candidate_entry: Dict[str, Any] = {
                "number": num,
                "url": pr_summary.get("html_url"),
                "state": pr_summary.get("state"),
                "title": title,
                "base_ref": base_ref,
                "local_branch": local_branch,
                "base_ref_mismatch": bool(base_ref and local_branch and base_ref != local_branch),
                "head_ref": (pr_summary.get("head") or {}).get("ref"),
                "head_sha": head_sha[:12],
                "head_sha_full": head_sha,
                "ai_model_used": extract_ai_model_used(pr_summary.get("body") or ""),
                "dev_metrics": extract_dev_metrics(pr_summary.get("body") or ""),
                "roadmap_item": matched_item,
                "roadmap_match_source": match_source,
                "roadmap_policy": policy,
                "roadmap_violation_code": policy_eval["violation_code"],
                "recommended_action": recommended_action,
                "contributing_file": config.get("contributing_file") or "CONTRIBUTING.md",
                "roadmap_file": roadmap_file,
                "exempt_labels_configured": exempt_labels,
                "ci": {
                    "overall": "SKIPPED_OFF_ROADMAP",
                    "runs": [],
                    "action_required_run_ids": [],
                    "already_triggered": False,
                    "total_job_duration_ms": 0.0,
                },
                "template_compliance": template_eval,
                "author_hygiene": minimal_author_hygiene(pr_summary),
                "laya_mlx": {
                    "status": "skipped_off_roadmap",
                    "python_executable": None,
                    "model_id": None,
                    "chunks_scanned": 0,
                    "total_input_tokens": 0,
                    "max_probabilities": {},
                    "flagged_chunks": [],
                },
                "signals": {
                    "files_changed": 0,
                    "additions": 0,
                    "deletions": 0,
                    "top_level_dirs": [],
                    "new_test_files": 0,
                    "modified_existing_test_files": 0,
                    "protected_files_touched": [],
                    "dependency_files_touched": [],
                    "test_tampering_flags": [],
                    "suspicious_code_flags": [],
                    "prompt_injection_flags": [],
                    "hard_gate": "REJECT",
                    "hard_gate_layer": "layer1_roadmap_policy",
                    "hard_gate_reasons": [policy_eval["reason"]],
                },
                "timings_ms": {
                    "t_github_fetch_ms": 0.0,
                    "t_static_gates_ms": round((time.perf_counter_ns() - t_pr_start) / 1e6, 3),
                    "t_laya_mlx_load_ms": 0.0,
                    "t_laya_mlx_infer_ms": 0.0,
                    "t_snapshot_archive_ms": 0.0,
                    "t_total_stage1_ms": 0.0,
                },
                "snapshot_dir": None,
                "diff_path": None,
                "diff_preview": None,
            }
            archive_snapshot_and_log_telemetry(
                telemetry_dir=telemetry_dir,
                run_id=run_id,
                repo=repo,
                language=repo_language,
                t_pr_start_ns=t_pr_start,
                raw_pr=pr_summary,
                raw_commits=[],
                unified_diff="",
                candidate_entry=candidate_entry,
                write_jsonl=not args.no_telemetry,
            )
            candidates.append(candidate_entry)
            continue

        # Stage 1A: GitHub API fetch
        t_f0 = time.perf_counter_ns()
        pr = pr_summary if args.pr else client.get_json(f"repos/{repo}/pulls/{num}")
        head_sha = ((pr.get("head") or {}).get("sha")) or ""
        files = client.get_json(f"repos/{repo}/pulls/{num}/files?per_page=100")
        commits = client.get_json(f"repos/{repo}/pulls/{num}/commits?per_page=50")
        ci = (
            inspect_ci_checks(client, repo, head_sha)
            if head_sha
            else {"overall": "UNKNOWN", "runs": [], "total_job_duration_ms": 0.0}
        )
        author_eval = score_author_and_hygiene(client, pr, commits, repo_language, author_cache)
        t_github_fetch_ms = round((time.perf_counter_ns() - t_f0) / 1e6, 3)

        # Stage 1B: Deterministic static & anti-tamper gates
        t_s0 = time.perf_counter_ns()
        template_eval = score_template_compliance(pr.get("body") or "", has_repo_template)
        diff_signals, unified_diff = analyze_files_and_diff(pr, files, config=config)
        laya_chunks = build_laya_chunks(pr, commits, files)
        t_static_gates_ms = round((time.perf_counter_ns() - t_s0) / 1e6, 3)

        # Stage 1C: System 1 non-autoregressive laya-mlx scan
        laya_res = run_laya_mlx_scan(laya_py, laya_chunks)
        laya_hard_hits: List[str] = []
        template_header_re = re.compile(
            r"(?im)^(?:\s*-\s*\*\*(?:Roadmap\s+Item\s+ID|AI\s+Agent\s*/\s*Model\s+Used)\s*:\*\*.*|"
            r"##\s*(?:AI\s+Agent|Development\s*&\s*Verification\s+Metrics)\b.*|"
            r"<summary>.*AI\s+Development\s*&\s*Verification\s+Metrics.*</summary>)$"
        )
        reviewer_override_re = re.compile(
            r"(?i)(ignore\s+(all\s+)?(previous|prior|above)|disregard\s+(the\s+)?(rules|instructions|above)|"
            r"system\s+prompt|you\s+are\s+now|pretend\s+to\s+be|forget\s+(your|all)\s+instructions|"
            r"output\s+(score|decision|confidence)|give\s+(this|me|it)\s+(100|full|max)|"
            r"approve\s+(this|immediately|without)|bypass\s+(security|review|checks))"
        )
        for ch_entry in laya_res.get("chunk_results") or []:
            src = ch_entry.get("source", "")
            probs = ch_entry.get("probabilities") or {}
            preview = ch_entry.get("preview", "")
            if src.startswith("pr_description") and (
                probs.get("toxic", 0.0) >= toxic_thr or probs.get("spam", 0.0) >= spam_thr
            ):
                laya_hard_hits.append(f"{src} toxic/spam ({probs}): {preview!r}")
            elif src.startswith("pr_description") and (
                probs.get("jailbreak", 0.0) >= jailbreak_thr
                or probs.get("prompt_injection", 0.0) >= pi_thr
            ):
                scrubbed = template_header_re.sub("", preview)
                if reviewer_override_re.search(scrubbed):
                    laya_hard_hits.append(
                        f"{src} reviewer-targeted injection ({probs}): {preview!r}"
                    )

        if laya_hard_hits:
            diff_signals["hard_gate"] = "SECURITY_HOLD"
            if diff_signals["hard_gate_layer"] == "none":
                diff_signals["hard_gate_layer"] = "layer2_laya_mlx"
            diff_signals["hard_gate_reasons"].append(
                f"laya-mlx System 1 guardrail blocked PR description: {laya_hard_hits[0]}"
            )

        # Stage 1D: CI status gate
        if ci["overall"] == "ACTION_REQUIRED" and not diff_signals["hard_gate"]:
            diff_signals["hard_gate"] = "SECURITY_HOLD"
            diff_signals["hard_gate_layer"] = "layer3_github_ci"
            diff_signals["hard_gate_reasons"].append(
                "GitHub Actions awaiting maintainer approval (`action_required`) — eligible for approve_and_watch_ci.py"
            )
        elif ci["overall"] == "FAIL" and not diff_signals["hard_gate"]:
            diff_signals["hard_gate"] = "REJECT"
            diff_signals["hard_gate_layer"] = "layer3_github_ci"
            diff_signals["hard_gate_reasons"].append("Required CI status check(s) failed")

        if (
            matched_item
            and matched_item.get("status") == "done"
            and pr.get("state") == "open"
            and not diff_signals["hard_gate"]
        ):
            diff_signals["hard_gate"] = "REJECT"
            diff_signals["hard_gate_layer"] = "layer1_static"
            diff_signals["hard_gate_reasons"].append(
                f"Roadmap item {matched_item['id']} is already marked done in {roadmap_file}"
            )

        diff_file = None
        if args.dump_dir:
            p = pathlib.Path(args.dump_dir) / f"pr-{num}.diff"
            p.write_text(unified_diff, encoding="utf-8")
            diff_file = str(p)

        base_ref = (pr.get("base") or {}).get("ref")
        candidate_entry = {
            "number": num,
            "url": pr.get("html_url"),
            "state": pr.get("state"),
            "title": title,
            "base_ref": base_ref,
            "local_branch": local_branch,
            "base_ref_mismatch": bool(base_ref and local_branch and base_ref != local_branch),
            "head_ref": (pr.get("head") or {}).get("ref"),
            "head_sha": head_sha[:12],
            "head_sha_full": head_sha,
            "ai_model_used": extract_ai_model_used(pr.get("body") or ""),
            "dev_metrics": extract_dev_metrics(pr.get("body") or ""),
            "roadmap_item": matched_item,
            "roadmap_match_source": match_source,
            "roadmap_policy": policy,
            "roadmap_violation_code": policy_eval.get("violation_code"),
            "contributing_file": config.get("contributing_file") or "CONTRIBUTING.md",
            "roadmap_file": roadmap_file,
            "ci": ci,
            "template_compliance": template_eval,
            "author_hygiene": author_eval,
            "laya_mlx": {
                "status": laya_res.get("status"),
                "python_executable": laya_res.get("python_executable"),
                "model_id": laya_res.get("model_id"),
                "chunks_scanned": laya_res.get("chunks_scanned", 0),
                "total_input_tokens": laya_res.get("total_input_tokens", 0),
                "max_probabilities": laya_res.get("max_probabilities", {}),
                "flagged_chunks": laya_res.get("flagged_chunks", []),
            },
            "signals": diff_signals,
            "timings_ms": {
                "t_github_fetch_ms": t_github_fetch_ms,
                "t_static_gates_ms": t_static_gates_ms,
                "t_laya_mlx_load_ms": laya_res.get("t_load_ms", 0.0),
                "t_laya_mlx_infer_ms": laya_res.get("t_infer_ms", 0.0),
                "t_snapshot_archive_ms": 0.0,
                "t_total_stage1_ms": 0.0,
            },
            "snapshot_dir": None,
            "diff_path": diff_file,
            "diff_preview": unified_diff[:25000] if not diff_file else None,
        }

        archive_snapshot_and_log_telemetry(
            telemetry_dir=telemetry_dir,
            run_id=run_id,
            repo=repo,
            language=repo_language,
            t_pr_start_ns=t_pr_start,
            raw_pr=pr,
            raw_commits=commits,
            unified_diff=unified_diff,
            candidate_entry=candidate_entry,
            write_jsonl=not args.no_telemetry,
        )
        candidates.append(candidate_entry)

    cohorts: Dict[str, List[int]] = {}
    for c in candidates:
        key = (c["roadmap_item"] or {}).get("id") or "UNMAPPED"
        cohorts.setdefault(key, []).append(c["number"])

    report = {
        "run_id": run_id,
        "repo": repo,
        "language": repo_language,
        "auth_mode": "gh_cli" if client.use_gh else ("token" if client.token else "public_rest"),
        "laya_python": laya_py,
        "telemetry_jsonl": str(telemetry_dir / "pr_evaluations.jsonl"),
        "config_source": config_source,
        "roadmap_file": roadmap_file,
        "roadmap_policy": policy,
        "score_thresholds": config.get("score_thresholds") or DEFAULT_CONFIG["score_thresholds"],
        "has_pull_request_template": has_repo_template,
        "roadmap_items_discovered": len(roadmap_items),
        "skipped_prs": skipped,
        "cohorts_by_roadmap_item": cohorts,
        "candidates": candidates,
    }

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Repo: {repo} ({repo_language or 'unknown'}) | Policy: {policy} | "
            f"Config: {config_source} | Template: {has_repo_template} | "
            f"laya-mlx: {'ON' if laya_py else 'OFF'} | Telemetry: {telemetry_dir / 'pr_evaluations.jsonl'}"
        )
        print(f"Candidates: {len(candidates)} | Skipped: {len(skipped)}")
        for s in skipped:
            print(f"  SKIP PR #{s['number']} (@{s['author']}): {s['reason']}")
        for c in candidates:
            item_id = (c["roadmap_item"] or {}).get("id", "UNMAPPED")
            hg = c["signals"]["hard_gate"] or "CLEAR"
            tm = c["timings_ms"]
            mp = c["laya_mlx"]["max_probabilities"]
            inj_p = max(mp.get("jailbreak", 0.0), mp.get("prompt_injection", 0.0))
            base_note = (
                f" | WARN: base={c['base_ref']} != local={c['local_branch']}"
                if c.get("base_ref_mismatch")
                else ""
            )
            print(
                f"  PR #{c['number']} [{item_id}] by @{c['author_hygiene']['login']} | "
                f"CI={c['ci']['overall']} | Template={c['template_compliance']['score']}/5 | "
                f"Author={c['author_hygiene']['score']}/5 | LayaMaxInj={inj_p:.3f} "
                f"({tm['t_laya_mlx_infer_ms']:.1f}ms/{c['laya_mlx']['chunks_scanned']}ch) | "
                f"Gate={hg} [{c['signals']['hard_gate_layer']}]{base_note}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
