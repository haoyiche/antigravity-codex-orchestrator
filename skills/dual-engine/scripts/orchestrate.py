#!/usr/bin/env python3
"""Cross-platform orchestrator for Antigravity x OpenAI Codex CLI (L0-L3)."""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DEFAULT_MODEL = os.environ.get("DUAL_ENGINE_CODEX_MODEL", "gpt-6.2-sol")
DEFAULT_EFFORT_ENV = os.environ.get("DUAL_ENGINE_CODEX_EFFORT", "").strip()
DEFAULT_RUNS_DIR_ENV = os.environ.get("DUAL_ENGINE_RUNS_DIR", "").strip()
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
POLL_INTERVAL_S = 0.5
TEARDOWN_GRACE_S = 3.0

VALID_VERDICTS_BY_MODE = {
    "review": {"APPROVE", "CHANGES_REQUESTED"},
    "challenge": {"SOLID", "NEEDS_REVISION", "HIGH_RISK"},
}

SENSITIVE_EXACT_NAMES = {
    ".env",
    "auth.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "credentials.json",
}
SENSITIVE_PREFIXES = (".env.",)
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx")


def build_git_exclude_pathspecs() -> List[str]:
    """Generate both root-level and nested Git exclude pathspecs matching is_sensitive_path."""
    specs = [":(exclude).dual-engine", ":(exclude).dual-engine/**"]
    for name in sorted(SENSITIVE_EXACT_NAMES):
        specs.append(f":(exclude){name}")
        specs.append(f":(exclude)**/{name}")
    for prefix in SENSITIVE_PREFIXES:
        specs.append(f":(exclude){prefix}*")
        specs.append(f":(exclude)**/{prefix}*")
    for suffix in SENSITIVE_SUFFIXES:
        specs.append(f":(exclude)*{suffix}")
        specs.append(f":(exclude)**/*{suffix}")
    return specs


GIT_EXCLUDE_PATHSPECS = build_git_exclude_pathspecs()

REFERENCES_DIR = Path(__file__).resolve().parent.parent / "references"


def normalize_rel_path(path_str: str) -> str:
    """Normalize a relative path to POSIX style without leading ./."""
    norm = path_str.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_sensitive_path(rel_posix_path: str) -> bool:
    """Return True if path matches common secret/credential filenames."""
    norm = normalize_rel_path(rel_posix_path)
    if not norm:
        return False
    parts = norm.split("/")
    name = parts[-1]
    if name in SENSITIVE_EXACT_NAMES:
        return True
    if any(name.startswith(prefix) for prefix in SENSITIVE_PREFIXES):
        return True
    if any(name.endswith(suffix) for suffix in SENSITIVE_SUFFIXES):
        return True
    if ".codex" in parts and name == "auth.json":
        return True
    return False


def resolve_codex_bin() -> Optional[str]:
    """Locate the local OpenAI Codex CLI binary across Windows/macOS/Linux."""
    env_bin = os.environ.get("DUAL_ENGINE_CODEX_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    which_codex = shutil.which("codex")
    if which_codex:
        return which_codex

    home = Path.home()
    is_windows = platform.system() == "Windows"

    if is_windows:
        ps_cmd = (
            "(Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue | "
            "Sort-Object Version -Descending | Select-Object -First 1).InstallLocation"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            install_loc = proc.stdout.strip()
            if proc.returncode == 0 and install_loc:
                candidate = Path(install_loc) / "app" / "resources" / "codex.exe"
                if candidate.is_file():
                    return str(candidate)
        except (OSError, subprocess.SubprocessError):
            pass

        candidates = [
            home / ".codex" / ".sandbox-bin" / "codex.exe",
            home / ".local" / "bin" / "codex.exe",
            home / ".local" / "bin" / "codex.cmd",
        ]
    else:
        candidates = [
            home / ".codex" / ".sandbox-bin" / "codex",
            home / ".local" / "bin" / "codex",
            Path("/usr/local/bin/codex"),
            Path("/opt/homebrew/bin/codex"),
        ]

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_git_bin() -> Optional[str]:
    """Locate git binary via env override, PATH, or standard Windows locations."""
    env_git = os.environ.get("DUAL_ENGINE_GIT_BIN", "").strip()
    if env_git and Path(env_git).is_file():
        return env_git

    which_git = shutil.which("git")
    if which_git:
        return which_git

    if platform.system() == "Windows":
        candidates = []
        for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_var)
            if base:
                candidates.append(Path(base) / "Git" / "cmd" / "git.exe")
        candidates.extend(
            [
                Path(r"C:\Program Files\Git\cmd\git.exe"),
                Path(r"D:\Program Files\Git\cmd\git.exe"),
            ]
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def render_template(template_text: str, replacements: Dict[str, str]) -> str:
    """Replace {{KEY}} tokens without interpreting braces in diffs or code."""
    rendered = template_text
    for key, value in replacements.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def load_reference_template(filename: str) -> str:
    """Read a reference prompt template from skills/dual-engine/references/."""
    path = REFERENCES_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"Reference template not found: {path}")
    return path.read_text(encoding="utf-8")


def parse_verdict(text: str, mode: Optional[str] = None) -> Optional[str]:
    """Extract a single unambiguous mode-valid VERDICT line from Codex output."""
    if mode and mode in VALID_VERDICTS_BY_MODE:
        allowed = VALID_VERDICTS_BY_MODE[mode]
    else:
        allowed = set().union(*VALID_VERDICTS_BY_MODE.values())

    declarations: List[str] = []
    for line in text.splitlines():
        match = re.match(r"^[ \t]*VERDICT[ \t]*:(.*)$", line, re.IGNORECASE)
        if match:
            declarations.append(match.group(1).strip())

    if len(declarations) != 1:
        return None
    raw_val = declarations[0]
    if not re.fullmatch(r"[A-Za-z_]+", raw_val):
        return None
    verdict = raw_val.upper()
    return verdict if verdict in allowed else None


def count_review_severities(text: str) -> Dict[str, int]:
    """Count bullet findings under ## P0, ## P1, ## P2 headings."""
    counts = {"P0": 0, "P1": 0, "P2": 0}
    current: Optional[str] = None
    heading_re = re.compile(r"^\s*##\s*(P0|P1|P2)\b", re.IGNORECASE)

    for line in text.splitlines():
        heading_match = heading_re.match(line)
        if heading_match:
            current = heading_match.group(1).upper()
            continue
        if line.lstrip().startswith("## "):
            current = None
            continue
        if current and re.match(r"^\s*[-*]\s+", line):
            body = re.sub(r"^\s*[-*]\s+", "", line).strip()
            if body.lower() not in ("none", "none.", "(none)"):
                counts[current] += 1
    return counts


def run_git(
    git_bin: str,
    workdir: Path,
    args: List[str],
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    """Execute git command with UTF-8 decoding in workdir."""
    return subprocess.run(
        [git_bin, "-C", str(workdir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def resolve_git_toplevel(git_bin: str, workdir: Path) -> Path:
    """Resolve the top-level directory of the git repository containing workdir."""
    proc = run_git(git_bin, workdir, ["rev-parse", "--show-toplevel"])
    top = proc.stdout.strip()
    if proc.returncode != 0 or not top:
        err = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"Not inside a git repository ({workdir}): {err}")
    return Path(top).resolve()


def get_workdir_context(git_bin: Optional[str], workdir: Path) -> str:
    """Build concise, non-sensitive repository context metadata."""
    lines = [f"- Repository directory name: `{workdir.name}`"]
    if not git_bin:
        lines.append("- Git status: git unavailable")
        return "\n".join(lines)

    top_proc = run_git(git_bin, workdir, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0:
        lines.append("- Git status: not a git repository")
        return "\n".join(lines)

    branch_proc = run_git(git_bin, workdir, ["rev-parse", "--abbrev-ref", "HEAD"])
    head_proc = run_git(git_bin, workdir, ["rev-parse", "--short", "HEAD"])
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "unknown"
    head = head_proc.stdout.strip() if head_proc.returncode == 0 else "unborn"
    lines.append(f"- Git branch: `{branch}`")
    lines.append(f"- Git HEAD: `{head}`")
    return "\n".join(lines)


def _split_nul_paths(stdout_text: str) -> List[str]:
    paths: List[str] = []
    for raw in stdout_text.split("\0"):
        if not raw:
            continue
        norm = normalize_rel_path(raw)
        if norm:
            paths.append(norm)
    return paths


def _list_changed_paths_for_diff(
    git_bin: str,
    git_root: Path,
    diff_args: List[str],
) -> List[str]:
    proc = run_git(git_bin, git_root, ["diff", "--name-only", "-z", *diff_args])
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"git diff --name-only failed: {err}")
    return _split_nul_paths(proc.stdout)


def _list_untracked_files(git_bin: str, git_root: Path) -> List[str]:
    proc = run_git(git_bin, git_root, ["ls-files", "--others", "--exclude-standard", "-z"])
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"git ls-files failed: {err}")
    return [
        norm
        for norm in _split_nul_paths(proc.stdout)
        if norm != ".dual-engine" and not norm.startswith(".dual-engine/")
    ]


def extract_review_diff(
    git_bin: str,
    workdir: Path,
    staged: bool,
    base: Optional[str],
    max_diff_bytes: int,
) -> Tuple[str, str, List[str]]:
    """Extract git diff --stat and patch while excluding sensitive files and .dual-engine/."""
    git_root = resolve_git_toplevel(git_bin, workdir)
    if staged:
        base_args = ["--cached"]
    elif base:
        verify_base = run_git(git_bin, git_root, ["rev-parse", "--verify", base])
        if verify_base.returncode != 0:
            err = verify_base.stderr.strip() or f"exit code {verify_base.returncode}"
            raise RuntimeError(f"Invalid --base ref '{base}': {err}")
        has_head = run_git(git_bin, git_root, ["rev-parse", "--verify", "HEAD"])
        if has_head.returncode != 0:
            raise RuntimeError("Cannot use --base when repository has no HEAD commit.")
        mb = run_git(git_bin, git_root, ["merge-base", base, "HEAD"])
        base_args = [f"{base}...HEAD"] if mb.returncode == 0 else [base, "HEAD"]
    else:
        has_head = run_git(git_bin, git_root, ["rev-parse", "--verify", "HEAD"])
        base_args = ["HEAD"] if has_head.returncode == 0 else ["--cached"]

    changed_paths = _list_changed_paths_for_diff(git_bin, git_root, base_args)
    untracked = [] if (staged or base) else _list_untracked_files(git_bin, git_root)

    excluded_sensitive = sorted(
        {p for p in [*changed_paths, *untracked] if is_sensitive_path(p)}
    )

    pathspec_args = ["--", *GIT_EXCLUDE_PATHSPECS]
    stat_proc = run_git(git_bin, git_root, ["diff", "--stat", *base_args, *pathspec_args])
    if stat_proc.returncode != 0:
        err = stat_proc.stderr.strip() or stat_proc.stdout.strip() or f"exit code {stat_proc.returncode}"
        raise RuntimeError(f"git diff --stat failed: {err}")

    diff_proc = run_git(git_bin, git_root, ["diff", "--no-color", *base_args, *pathspec_args])
    if diff_proc.returncode != 0:
        err = diff_proc.stderr.strip() or diff_proc.stdout.strip() or f"exit code {diff_proc.returncode}"
        raise RuntimeError(f"git diff failed: {err}")

    diff_stat = stat_proc.stdout.strip()
    diff_content = diff_proc.stdout

    safe_untracked = [p for p in untracked if not is_sensitive_path(p)]
    if safe_untracked:
        untracked_note = "\n".join(f"- {p} (untracked)" for p in safe_untracked)
        diff_stat = f"{diff_stat}\n\nUntracked files:\n{untracked_note}".strip()
        if not diff_content.strip():
            diff_content = "# Only untracked files present (no tracked diff).\n" + untracked_note

    encoded = diff_content.encode("utf-8")
    if len(encoded) > max_diff_bytes:
        truncated = encoded[:max_diff_bytes].decode("utf-8", errors="ignore")
        diff_content = (
            f"{truncated}\n\n"
            f"... [TRUNCATED: exceeded --max-diff-bytes={max_diff_bytes}; "
            f"inspect remaining files directly in read-only sandbox]"
        )

    return diff_stat, diff_content, excluded_sensitive


def _hash_file(path: Path) -> str:
    if not path.is_file():
        return "<missing-or-dir>"
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matches_ignore_prefix(norm_path: str, ignore_prefixes: Optional[List[str]]) -> bool:
    if not ignore_prefixes:
        return False
    for prefix in ignore_prefixes:
        clean = prefix.rstrip("/")
        if norm_path == clean or norm_path == f"{clean}/" or norm_path.startswith(f"{clean}/"):
            return True
    return False


def snapshot_git_status(
    git_bin: str,
    workdir: Path,
    ignore_prefixes: Optional[List[str]] = None,
) -> Dict[str, Dict[str, str]]:
    """Snapshot dirty, untracked, and ignored files with content hashes, plus rename sources."""
    git_root = resolve_git_toplevel(git_bin, workdir)
    proc = run_git(git_bin, git_root, ["status", "--porcelain=v1", "-z", "-uall", "--ignored=traditional"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")

    entries: Dict[str, Dict[str, str]] = {}
    tokens = proc.stdout.split("\0")
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        xy = entry[:2]
        raw_path = entry[3:]
        orig_norm = ""
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            if idx < len(tokens):
                orig_norm = normalize_rel_path(tokens[idx])
                idx += 1

        norm = normalize_rel_path(raw_path)
        if norm and not _matches_ignore_prefix(norm, ignore_prefixes):
            entries[norm] = {
                "status": xy,
                "sha256": _hash_file(git_root / norm),
            }
        if orig_norm and not _matches_ignore_prefix(orig_norm, ignore_prefixes):
            src_status = "R:from" if "R" in xy else "C:from"
            entries[orig_norm] = {
                "status": src_status,
                "sha256": _hash_file(git_root / orig_norm),
            }
    return entries


def compute_touched_files(
    pre: Dict[str, Dict[str, str]],
    post: Dict[str, Dict[str, str]],
) -> List[str]:
    """Return sorted relative paths created, modified, or deleted since pre snapshot."""
    all_paths = set(pre.keys()) | set(post.keys())
    return sorted(p for p in all_paths if pre.get(p) != post.get(p))


def matches_allow_patterns(rel_posix_path: str, allow_patterns: List[str]) -> bool:
    """Return True if rel_posix_path is allowed by any explicit path, dir/, or glob pattern."""
    norm_path = normalize_rel_path(rel_posix_path)
    for raw_pattern in allow_patterns:
        raw_norm = raw_pattern.strip().replace("\\", "/")
        while raw_norm.startswith("./"):
            raw_norm = raw_norm[2:]
        raw_norm = raw_norm.lstrip("/")
        if not raw_norm:
            continue
        if raw_norm.endswith("/"):
            if norm_path.startswith(raw_norm):
                return True
            continue
        if norm_path == raw_norm:
            return True
        if fnmatch.fnmatch(norm_path, raw_norm):
            return True
    return False


def ensure_local_git_exclude(workdir: Path, git_bin: Optional[str] = None) -> None:
    """Byte-safely ensure .dual-engine/ is locally ignored in Git info/exclude."""
    exclude_path: Optional[Path] = None
    if git_bin:
        try:
            proc = run_git(git_bin, workdir, ["rev-parse", "--git-path", "info/exclude"])
            raw = proc.stdout.strip()
            if proc.returncode == 0 and raw:
                candidate = Path(raw)
                exclude_path = candidate if candidate.is_absolute() else (workdir / candidate)
        except (OSError, subprocess.SubprocessError):
            exclude_path = None

    if exclude_path is None:
        fallback = workdir / ".git" / "info" / "exclude"
        if fallback.parent.is_dir():
            exclude_path = fallback
        else:
            return

    if not exclude_path.parent.is_dir():
        return

    try:
        raw_bytes = exclude_path.read_bytes() if exclude_path.is_file() else b""
        lines = [line.rstrip(b"\r").strip() for line in raw_bytes.split(b"\n")]
        if b".dual-engine/" in lines or b".dual-engine" in lines:
            return
        prefix = b"" if (not raw_bytes or raw_bytes.endswith(b"\n")) else b"\n"
        with exclude_path.open("ab") as fh:
            fh.write(prefix + b"# Added by antigravity-codex-orchestrator\n.dual-engine/\n")
    except OSError:
        pass


def create_run_dir(
    workdir: Path,
    mode: str,
    runs_dir: Optional[str] = None,
    git_bin: Optional[str] = None,
) -> Path:
    """Atomically create a unique <runs_root>/<timestamp>-<mode>/ directory."""
    raw_runs_dir = (runs_dir or DEFAULT_RUNS_DIR_ENV).strip()
    if raw_runs_dir:
        runs_root = Path(raw_runs_dir).expanduser().resolve()
    else:
        runs_root = workdir / ".dual-engine" / "runs"
        ensure_local_git_exclude(workdir, git_bin=git_bin)

    runs_root.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    base_name = f"{stamp}-{mode}"
    for counter in range(0, 1000):
        name = base_name if counter == 0 else f"{base_name}-{counter}"
        candidate = runs_root / name
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise RuntimeError(f"Could not allocate unique run directory under {runs_root}")


def write_summary(run_dir: Path, payload: Dict[str, object]) -> Path:
    """Write structured summary.json inside run_dir."""
    summary_path = run_dir / "summary.json"
    summary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary_path


def resolve_effort(cli_effort: Optional[str], default_effort: str) -> str:
    """Pick effort from CLI flag, env override, or mode default."""
    chosen = (cli_effort or DEFAULT_EFFORT_ENV or default_effort).strip().lower()
    if chosen not in VALID_EFFORTS:
        raise ValueError(f"Invalid effort '{chosen}'. Valid choices: {', '.join(VALID_EFFORTS)}")
    return chosen


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Terminate proc and its descendant processes across Windows and POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            proc.kill()
    else:
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            proc.kill()
    try:
        proc.wait(timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _has_codex_completed(result_file: Path, stderr_file: Path) -> bool:
    """Return True once result_file is non-empty and stderr ends with Codex's token summary."""
    try:
        if not result_file.is_file() or result_file.stat().st_size == 0 or not stderr_file.is_file():
            return False
        size = stderr_file.stat().st_size
        with stderr_file.open("rb") as fh:
            if size > 1024:
                fh.seek(-1024, os.SEEK_END)
            tail = fh.read().decode("utf-8", errors="replace")
        return bool(re.search(r"(?im)(?:^|\n)tokens used[ \t]*\r?\n[ \t]*[\d,]+[ \t]*$", tail))
    except OSError:
        return False


def invoke_codex(
    codex_bin: str,
    workdir: Path,
    prompt: str,
    model: str,
    effort: str,
    sandbox: str,
    result_file: Path,
    stderr_file: Path,
    skip_git_check: bool,
    timeout: int,
) -> int:
    """Run non-interactive codex exec with file-backed stdio and teardown-hang recovery."""
    cmd = [
        codex_bin,
        "exec",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-C",
        str(workdir),
        "-s",
        sandbox,
        "--color",
        "never",
    ]
    if skip_git_check or not (workdir / ".git").exists():
        cmd.append("--skip-git-repo-check")
    cmd.extend(["-o", str(result_file), "-"])

    stdout_file = result_file.parent / "stdout.log"
    popen_kwargs: Dict[str, object] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    timed_out = False
    recovered_teardown = False
    returncode = 1
    deadline = time.monotonic() + timeout
    completed_at: Optional[float] = None

    with (
        tempfile.TemporaryFile(mode="w+b") as stdin_fh,
        stdout_file.open("wb") as stdout_fh,
        stderr_file.open("wb") as stderr_fh,
    ):
        stdin_fh.write(prompt.encode("utf-8"))
        stdin_fh.flush()
        stdin_fh.seek(0)
        proc = subprocess.Popen(
            cmd,
            stdin=stdin_fh,
            stdout=stdout_fh,
            stderr=stderr_fh,
            **popen_kwargs,
        )
        while True:
            rc = proc.poll()
            if rc is not None:
                returncode = rc
                break
            now = time.monotonic()
            if completed_at is None and _has_codex_completed(result_file, stderr_file):
                completed_at = now
            if completed_at is not None and (now - completed_at) >= TEARDOWN_GRACE_S:
                recovered_teardown = True
                _terminate_process_tree(proc)
                returncode = 0
                break
            if now >= deadline:
                timed_out = True
                _terminate_process_tree(proc)
                returncode = 124
                break
            time.sleep(POLL_INTERVAL_S)

    if recovered_teardown:
        with stderr_file.open("ab") as fh:
            fh.write(
                b"\n[INFO] Codex CLI finished output (tokens used) but hung during teardown; terminated process tree cleanly.\n"
            )
    elif timed_out:
        with stderr_file.open("ab") as fh:
            fh.write(f"\n[TIMEOUT] Codex CLI exceeded {timeout}s timeout.\n".encode("utf-8"))
        return 124

    stdout_text = stdout_file.read_text(encoding="utf-8", errors="replace") if stdout_file.is_file() else ""
    if (not result_file.is_file() or not result_file.read_text(encoding="utf-8", errors="replace").strip()) and stdout_text.strip():
        result_file.write_text(stdout_text, encoding="utf-8")
    return returncode


def handle_preflight(args: argparse.Namespace) -> int:
    """Verify local Codex CLI, git binary, and auth file presence."""
    codex_bin = resolve_codex_bin()
    git_bin = resolve_git_bin()
    codex_version = None
    if codex_bin:
        try:
            proc = subprocess.run(
                [codex_bin, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if proc.returncode == 0:
                codex_version = proc.stdout.strip() or proc.stderr.strip()
        except (OSError, subprocess.SubprocessError):
            codex_version = None

    auth_file = Path.home() / ".codex" / "auth.json"
    try:
        auth_present = auth_file.is_file()
    except OSError:
        auth_present = False

    version_ok = bool(codex_version and re.search(r"\bcodex\b", codex_version, re.IGNORECASE))
    info = {
        "ok": bool(codex_bin and version_ok),
        "platform": platform.system(),
        "codex_bin": codex_bin,
        "codex_version": codex_version,
        "git_bin": git_bin,
        "codex_auth_present": auth_present,
        "default_model": DEFAULT_MODEL,
        "default_effort": DEFAULT_EFFORT_ENV or "high (challenge/review) | xhigh (delegate)",
    }

    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        for k, v in info.items():
            print(f"{k}={v}")
    return 0 if info["ok"] else 1


def handle_challenge(args: argparse.Namespace) -> int:
    """L1 adversarial plan challenge in read-only sandbox."""
    workdir = Path(args.workdir).resolve()
    plan_path = Path(args.plan).resolve()
    if not workdir.is_dir():
        print(f"ERROR: workdir not found: {workdir}", file=sys.stderr)
        return 2
    if not plan_path.is_file():
        print(f"ERROR: plan brief not found: {plan_path}", file=sys.stderr)
        return 2

    effort = resolve_effort(args.effort, "high")
    model = (args.model or DEFAULT_MODEL).strip()
    git_bin = resolve_git_bin()

    plan_brief = plan_path.read_text(encoding="utf-8")
    template = load_reference_template("challenge-prompt.md")
    prompt = render_template(
        template,
        {
            "WORKDIR_CONTEXT": get_workdir_context(git_bin, workdir),
            "PLAN_BRIEF": plan_brief,
        },
    )

    run_dir = create_run_dir(workdir, "challenge", runs_dir=args.runs_dir, git_bin=git_bin)
    prompt_file = run_dir / "prompt.md"
    result_file = run_dir / "result.md"
    stderr_file = run_dir / "stderr.log"
    prompt_file.write_text(prompt, encoding="utf-8")

    started = time.monotonic()
    if args.dry_run:
        result_file.write_text(
            "VERDICT: SOLID\n\n## P0 Critical Flaws\n- None (dry-run)\n",
            encoding="utf-8",
        )
        exit_code = 0
    else:
        codex_bin = resolve_codex_bin()
        if not codex_bin:
            print("ERROR: Codex CLI binary not found. Run preflight first.", file=sys.stderr)
            return 1
        exit_code = invoke_codex(
            codex_bin=codex_bin,
            workdir=workdir,
            prompt=prompt,
            model=model,
            effort=effort,
            sandbox="read-only",
            result_file=result_file,
            stderr_file=stderr_file,
            skip_git_check=args.skip_git_check,
            timeout=args.timeout,
        )

    duration_s = round(time.monotonic() - started, 2)
    result_text = result_file.read_text(encoding="utf-8") if result_file.is_file() else ""
    verdict = parse_verdict(result_text, mode="challenge")
    summary: Dict[str, object] = {
        "mode": "challenge",
        "sandbox": "read-only",
        "model": model,
        "effort": effort,
        "dry_run": args.dry_run,
        "exit_code": exit_code,
        "duration_seconds": duration_s,
        "verdict": verdict,
        "run_dir": str(run_dir),
        "result_file": str(result_file),
    }
    if exit_code == 0 and not args.dry_run and verdict is None:
        summary["verdict_error"] = "Missing or ambiguous VERDICT line"
        exit_code = 3
        summary["exit_code"] = exit_code

    summary_path = write_summary(run_dir, summary)
    print(f"RUN_DIR={run_dir}")
    print(f"SUMMARY_JSON={summary_path}")
    print(f"VERDICT={summary['verdict']}")
    return exit_code


def handle_review(args: argparse.Namespace) -> int:
    """L2 blind diff review in read-only sandbox."""
    if args.staged and args.base:
        print("ERROR: --staged and --base cannot be used together.", file=sys.stderr)
        return 2

    workdir = Path(args.workdir).resolve()
    if not workdir.is_dir():
        print(f"ERROR: workdir not found: {workdir}", file=sys.stderr)
        return 2

    git_bin = resolve_git_bin()
    if not git_bin:
        print("ERROR: git binary not found.", file=sys.stderr)
        return 2

    effort = resolve_effort(args.effort, "high")
    model = (args.model or DEFAULT_MODEL).strip()

    try:
        diff_stat, diff_content, excluded_sensitive = extract_review_diff(
            git_bin=git_bin,
            workdir=workdir,
            staged=args.staged,
            base=args.base,
            max_diff_bytes=args.max_diff_bytes,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if not diff_stat.strip() and not diff_content.strip():
        print("ERROR: No diff found to review (working tree/target range is clean).", file=sys.stderr)
        return 2

    template = load_reference_template("blind-review-prompt.md")
    prompt = render_template(
        template,
        {
            "GOAL": args.goal.strip(),
            "VERIFICATION_SUMMARY": args.verification.strip(),
            "DIFF_STAT": diff_stat or "(no stat)",
            "DIFF_CONTENT": diff_content or "(empty diff)",
        },
    )

    run_dir = create_run_dir(workdir, "review", runs_dir=args.runs_dir, git_bin=git_bin)
    prompt_file = run_dir / "prompt.md"
    result_file = run_dir / "result.md"
    stderr_file = run_dir / "stderr.log"
    prompt_file.write_text(prompt, encoding="utf-8")

    started = time.monotonic()
    if args.dry_run:
        result_file.write_text(
            "VERDICT: APPROVE\n\n## Summary\n- Dry-run review prompt generated.\n\n"
            "## P0 (Must Fix)\n- None\n\n## P1 (Should Fix)\n- None\n\n## P2 (Optional / Nit)\n- None\n",
            encoding="utf-8",
        )
        exit_code = 0
    else:
        codex_bin = resolve_codex_bin()
        if not codex_bin:
            print("ERROR: Codex CLI binary not found. Run preflight first.", file=sys.stderr)
            return 1
        exit_code = invoke_codex(
            codex_bin=codex_bin,
            workdir=workdir,
            prompt=prompt,
            model=model,
            effort=effort,
            sandbox="read-only",
            result_file=result_file,
            stderr_file=stderr_file,
            skip_git_check=args.skip_git_check,
            timeout=args.timeout,
        )

    duration_s = round(time.monotonic() - started, 2)
    result_text = result_file.read_text(encoding="utf-8") if result_file.is_file() else ""
    severity_counts = count_review_severities(result_text)
    verdict = parse_verdict(result_text, mode="review")
    summary: Dict[str, object] = {
        "mode": "review",
        "sandbox": "read-only",
        "model": model,
        "effort": effort,
        "dry_run": args.dry_run,
        "exit_code": exit_code,
        "duration_seconds": duration_s,
        "verdict": verdict,
        "severity_counts": severity_counts,
        "excluded_sensitive_files": excluded_sensitive,
        "run_dir": str(run_dir),
        "result_file": str(result_file),
    }
    if exit_code == 0 and not args.dry_run and verdict is None:
        summary["verdict_error"] = "Missing or ambiguous VERDICT line"
        exit_code = 3
        summary["exit_code"] = exit_code

    summary_path = write_summary(run_dir, summary)
    print(f"RUN_DIR={run_dir}")
    print(f"SUMMARY_JSON={summary_path}")
    print(f"VERDICT={summary['verdict']}")
    if excluded_sensitive:
        print(f"EXCLUDED_SENSITIVE={','.join(excluded_sensitive)}")
    return exit_code


def handle_delegate(args: argparse.Namespace) -> int:
    """L3 contracted delegation in workspace-write sandbox with allow-list verification."""
    workdir = Path(args.workdir).resolve()
    brief_path = Path(args.brief).resolve()
    if not workdir.is_dir():
        print(f"ERROR: workdir not found: {workdir}", file=sys.stderr)
        return 2
    if not brief_path.is_file():
        print(f"ERROR: brief file not found: {brief_path}", file=sys.stderr)
        return 2

    git_bin = resolve_git_bin()
    if not git_bin:
        print("ERROR: git binary required for L3 whitelist verification.", file=sys.stderr)
        return 2

    effort = resolve_effort(args.effort, "xhigh")
    model = (args.model or DEFAULT_MODEL).strip()
    allow_patterns = [p for p in args.allow if p.strip()]
    if not allow_patterns:
        print("ERROR: At least one --allow path/pattern is required.", file=sys.stderr)
        return 2

    try:
        git_root = resolve_git_toplevel(git_bin, workdir)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    brief_text = brief_path.read_text(encoding="utf-8")
    allow_lines = "\n".join(f"- `{p}`" for p in allow_patterns)
    prompt = (
        "You are executing a **contracted L3 delegation task** inside a `workspace-write` sandbox.\n"
        "Strict contract rules:\n"
        "1. ONLY create or modify files matching the Allowed Files Whitelist below.\n"
        "2. Do NOT edit unrelated files, config/secret files, or `.dual-engine/` artifacts.\n"
        "3. Run the verification command specified in the brief and report real results.\n\n"
        f"## Enforced Allowed Files Whitelist\n{allow_lines}\n\n"
        f"{brief_text}\n"
    )

    run_dir = create_run_dir(workdir, "delegate", runs_dir=args.runs_dir, git_bin=git_bin)
    prompt_file = run_dir / "prompt.md"
    result_file = run_dir / "result.md"
    stderr_file = run_dir / "stderr.log"
    prompt_file.write_text(prompt, encoding="utf-8")

    ignore_prefixes: Optional[List[str]] = None
    try:
        rel_run = run_dir.resolve().relative_to(git_root).as_posix()
        ignore_prefixes = [f"{rel_run}/"]
    except ValueError:
        ignore_prefixes = None

    pre_snapshot = snapshot_git_status(git_bin, workdir, ignore_prefixes=ignore_prefixes)

    started = time.monotonic()
    if args.dry_run:
        result_file.write_text(
            "## Summary\n- Dry-run delegation contract prepared.\n",
            encoding="utf-8",
        )
        exit_code = 0
    else:
        codex_bin = resolve_codex_bin()
        if not codex_bin:
            print("ERROR: Codex CLI binary not found. Run preflight first.", file=sys.stderr)
            return 1
        exit_code = invoke_codex(
            codex_bin=codex_bin,
            workdir=workdir,
            prompt=prompt,
            model=model,
            effort=effort,
            sandbox="workspace-write",
            result_file=result_file,
            stderr_file=stderr_file,
            skip_git_check=args.skip_git_check,
            timeout=args.timeout,
        )

    post_snapshot = snapshot_git_status(git_bin, workdir, ignore_prefixes=ignore_prefixes)
    touched_files = compute_touched_files(pre_snapshot, post_snapshot)
    unexpected_files = [
        p for p in touched_files if not matches_allow_patterns(p, allow_patterns)
    ]
    scope_violation = len(unexpected_files) > 0
    if scope_violation and exit_code == 0:
        exit_code = 4

    duration_s = round(time.monotonic() - started, 2)
    summary = {
        "mode": "delegate",
        "sandbox": "workspace-write",
        "model": model,
        "effort": effort,
        "dry_run": args.dry_run,
        "exit_code": exit_code,
        "duration_seconds": duration_s,
        "allow_patterns": allow_patterns,
        "touched_files": touched_files,
        "unexpected_files": unexpected_files,
        "scope_violation": scope_violation,
        "run_dir": str(run_dir),
        "result_file": str(result_file),
    }
    summary_path = write_summary(run_dir, summary)
    print(f"RUN_DIR={run_dir}")
    print(f"SUMMARY_JSON={summary_path}")
    print(f"SCOPE_VIOLATION={str(scope_violation).lower()}")
    if unexpected_files:
        print(f"UNEXPECTED_FILES={','.join(unexpected_files)}")
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orchestrate.py",
        description="Antigravity x Codex CLI L0-L3 hybrid orchestrator.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Check Codex CLI, git, and auth status.")
    p_pre.add_argument("--json", action="store_true", help="Output JSON instead of key=value lines.")

    p_chal = sub.add_parser("challenge", help="L1: Adversarial read-only plan challenge.")
    p_chal.add_argument("--workdir", default=".", help="Target repository directory.")
    p_chal.add_argument("--plan", required=True, help="Path to plan-brief.md.")
    p_chal.add_argument("--model", default=None, help=f"Codex model (default: {DEFAULT_MODEL}).")
    p_chal.add_argument("--effort", default=None, choices=VALID_EFFORTS, help="Reasoning effort (default: high).")
    p_chal.add_argument("--timeout", type=int, default=900, help="Subprocess timeout in seconds.")
    p_chal.add_argument("--runs-dir", default=None, help="Optional run artifact root outside workdir.")
    p_chal.add_argument("--skip-git-check", action="store_true", help="Pass --skip-git-repo-check.")
    p_chal.add_argument("--dry-run", action="store_true", help="Generate prompt and summary without calling Codex.")

    p_rev = sub.add_parser("review", help="L2: Context-isolated blind diff review (read-only).")
    p_rev.add_argument("--workdir", default=".", help="Target git repository directory.")
    p_rev.add_argument("--goal", required=True, help="1-2 sentence goal summary (no chat history).")
    p_rev.add_argument("--verification", default="Not provided", help="Local test/lint summary.")
    p_rev.add_argument("--staged", action="store_true", help="Review staged changes only.")
    p_rev.add_argument("--base", default=None, help="Review diff relative to git ref (e.g., main).")
    p_rev.add_argument("--max-diff-bytes", type=int, default=120000, help="Max diff bytes sent to Codex.")
    p_rev.add_argument("--model", default=None, help=f"Codex model (default: {DEFAULT_MODEL}).")
    p_rev.add_argument("--effort", default=None, choices=VALID_EFFORTS, help="Reasoning effort (default: high).")
    p_rev.add_argument("--timeout", type=int, default=900, help="Subprocess timeout in seconds.")
    p_rev.add_argument("--runs-dir", default=None, help="Optional run artifact root outside workdir.")
    p_rev.add_argument("--skip-git-check", action="store_true", help="Pass --skip-git-repo-check.")
    p_rev.add_argument("--dry-run", action="store_true", help="Generate prompt and summary without calling Codex.")

    p_del = sub.add_parser("delegate", help="L3: Contract-scoped delegation (workspace-write).")
    p_del.add_argument("--workdir", default=".", help="Target git repository directory.")
    p_del.add_argument("--brief", required=True, help="Path to delegation task-brief.md.")
    p_del.add_argument(
        "--allow",
        action="append",
        required=True,
        help="Allowed relative path, directory prefix (ending with /), or glob pattern. Repeatable.",
    )
    p_del.add_argument("--model", default=None, help=f"Codex model (default: {DEFAULT_MODEL}).")
    p_del.add_argument("--effort", default=None, choices=VALID_EFFORTS, help="Reasoning effort (default: xhigh).")
    p_del.add_argument("--timeout", type=int, default=900, help="Subprocess timeout in seconds.")
    p_del.add_argument("--runs-dir", default=None, help="Optional run artifact root outside workdir.")
    p_del.add_argument("--skip-git-check", action="store_true", help="Pass --skip-git-repo-check.")
    p_del.add_argument("--dry-run", action="store_true", help="Generate prompt and summary without calling Codex.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "preflight":
        return handle_preflight(args)
    if args.command == "challenge":
        return handle_challenge(args)
    if args.command == "review":
        return handle_review(args)
    if args.command == "delegate":
        return handle_delegate(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
