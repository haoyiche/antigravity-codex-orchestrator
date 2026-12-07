"""Offline unit tests for skills/dual-engine/scripts/orchestrate.py."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "dual-engine"
    / "scripts"
)
sys.path.insert(0, str(SCRIPTS_DIR))

import orchestrate  # noqa: E402


def _cp(args: list[str], stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


class TestHelpers(unittest.TestCase):
    def test_render_template_preserves_braces_and_dollars(self) -> None:
        tpl = "Goal: {{GOAL}}\nDiff:\n{{DIFF_CONTENT}}"
        diff = "+const msg = `${foo}`;\n+function f() { return {a: 1}; }"
        out = orchestrate.render_template(tpl, {"GOAL": "Fix $HOME", "DIFF_CONTENT": diff})
        self.assertIn("Fix $HOME", out)
        self.assertIn("return {a: 1};", out)
        self.assertIn("${foo}", out)

    def test_git_exclude_pathspecs_cover_root_and_nested(self) -> None:
        specs = set(orchestrate.GIT_EXCLUDE_PATHSPECS)
        for name in orchestrate.SENSITIVE_EXACT_NAMES:
            self.assertIn(f":(exclude){name}", specs)
            self.assertIn(f":(exclude)**/{name}", specs)
        for prefix in orchestrate.SENSITIVE_PREFIXES:
            self.assertIn(f":(exclude){prefix}*", specs)
            self.assertIn(f":(exclude)**/{prefix}*", specs)
        for suffix in orchestrate.SENSITIVE_SUFFIXES:
            self.assertIn(f":(exclude)*{suffix}", specs)
            self.assertIn(f":(exclude)**/*{suffix}", specs)

    def test_parse_verdict_strict_mode_and_severity_counts(self) -> None:
        self.assertIsNone(
            orchestrate.parse_verdict("VERDICT: APPROVE | CHANGES_REQUESTED\n", mode="review")
        )
        self.assertIsNone(
            orchestrate.parse_verdict("VERDICT:\nAPPROVE\n", mode="review")
        )
        self.assertIsNone(
            orchestrate.parse_verdict("VERDICT: SOLID\n", mode="review")
        )
        self.assertIsNone(
            orchestrate.parse_verdict("VERDICT: APPROVE\nVERDICT: foo\n", mode="review")
        )
        self.assertIsNone(
            orchestrate.parse_verdict("VERDICT: APPROVE\nVERDICT: CHANGES_REQUESTED\n", mode="review")
        )
        self.assertEqual(
            orchestrate.parse_verdict("VERDICT: SOLID\n", mode="challenge"),
            "SOLID",
        )

        text = (
            "VERDICT: CHANGES_REQUESTED\n\n"
            "## Summary\n- Checked auth flow.\n\n"
            "## P0 (Must Fix)\n"
            "- [src/auth.py:12] Missing expiry check | Impact: stale token | Fix: validate exp\n\n"
            "## P1 (Should Fix)\n"
            "- [src/auth.py:40] Unhandled timeout\n"
            "- [src/auth.py:55] Retry storm risk\n\n"
            "## P2 (Optional / Nit)\n"
            "- None\n"
        )
        self.assertEqual(orchestrate.parse_verdict(text, mode="review"), "CHANGES_REQUESTED")
        self.assertEqual(
            orchestrate.count_review_severities(text),
            {"P0": 1, "P1": 2, "P2": 0},
        )

    def test_is_sensitive_path(self) -> None:
        self.assertTrue(orchestrate.is_sensitive_path(".env"))
        self.assertTrue(orchestrate.is_sensitive_path("config/.env.production"))
        self.assertTrue(orchestrate.is_sensitive_path(".codex/auth.json"))
        self.assertTrue(orchestrate.is_sensitive_path("certs/server.key"))
        self.assertTrue(orchestrate.is_sensitive_path("certs/ca.pem"))
        self.assertFalse(orchestrate.is_sensitive_path("src/auth_handler.py"))
        self.assertFalse(orchestrate.is_sensitive_path("tests/test_env_loader.py"))

    def test_compute_touched_files_and_allow_patterns(self) -> None:
        pre = {
            "dirty_untouched.py": {"status": " M", "sha256": "aaa"},
            "src/core/engine.py": {"status": " M", "sha256": "bbb"},
        }
        post = {
            "dirty_untouched.py": {"status": " M", "sha256": "aaa"},
            "src/core/engine.py": {"status": " M", "sha256": "ccc"},
            "tests/test_engine.py": {"status": "??", "sha256": "ddd"},
            "docs/unexpected.md": {"status": "??", "sha256": "eee"},
        }
        touched = orchestrate.compute_touched_files(pre, post)
        self.assertEqual(
            touched,
            ["docs/unexpected.md", "src/core/engine.py", "tests/test_engine.py"],
        )

        allow = ["src/core/", "tests/test_*.py"]
        unexpected = [p for p in touched if not orchestrate.matches_allow_patterns(p, allow)]
        self.assertEqual(unexpected, ["docs/unexpected.md"])

    def test_snapshot_git_status_traditional_ignored_rename_source_and_subdir_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subdir = repo / "sub"
            subdir.mkdir()
            (repo / "src").mkdir()
            (repo / "src" / "allowed.py").write_text("x = 1\n", encoding="utf-8")
            (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")

            porcelain = "RM src/allowed.py\0outside.py\0!! .env\0!! .dual-engine/runs/r1/prompt.md\0"
            seen_calls: list[tuple[Path, list[str]]] = []

            def fake_run_git(_git_bin: str, wd: Path, args: list[str], timeout: int = 30):
                seen_calls.append((wd, args))
                if args[:2] == ["rev-parse", "--show-toplevel"]:
                    return _cp(args, stdout=str(repo) + "\n")
                return _cp(args, stdout=porcelain)

            with mock.patch.object(orchestrate, "run_git", side_effect=fake_run_git):
                snap = orchestrate.snapshot_git_status(
                    "git", subdir, ignore_prefixes=[".dual-engine/runs/r1/"]
                )

            status_wd, status_args = seen_calls[1]
            self.assertEqual(status_wd, repo)
            self.assertIn("--ignored=traditional", status_args)
            self.assertIn("src/allowed.py", snap)
            self.assertEqual(snap["outside.py"]["status"], "R:from")
            self.assertIn(".env", snap)
            self.assertNotIn(".dual-engine/runs/r1/prompt.md", snap)

    def test_nul_delimited_paths_and_extract_review_diff_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subdir = repo / "pkg"
            subdir.mkdir()
            diff_calls: list[tuple[Path, list[str]]] = []

            def fake_git(_git: str, wd: Path, args: list[str], timeout: int = 30):
                if args[:2] == ["rev-parse", "--show-toplevel"]:
                    return _cp(args, stdout=str(repo) + "\n")
                if args[:2] == ["rev-parse", "--verify"]:
                    return _cp(args, stdout="abc\n")
                if args[:1] == ["merge-base"]:
                    return _cp(args, returncode=1)
                if args[:2] == ["diff", "--name-only"]:
                    diff_calls.append((wd, args))
                    return _cp(args, stdout="中文目录/.env\0a.py\0")
                if args[:2] == ["ls-files", "--others"]:
                    return _cp(args, stdout="中文目录/secret.key\0new.py\0")
                if args[:2] == ["diff", "--stat"]:
                    diff_calls.append((wd, args))
                    return _cp(args, stdout=" a.py | 1 +\n")
                if args[:2] == ["diff", "--no-color"]:
                    return _cp(args, stdout="+print(1)\n")
                return _cp(args)

            with mock.patch.object(orchestrate, "run_git", side_effect=fake_git):
                stat, patch, excluded = orchestrate.extract_review_diff("git", subdir, False, None, 10000)

            self.assertEqual(excluded, ["中文目录/.env", "中文目录/secret.key"])
            self.assertIn("new.py (untracked)", stat)
            self.assertIn("+print(1)", patch)
            self.assertEqual(diff_calls[0][0], repo)
            self.assertIn("-z", diff_calls[0][1])

            def fake_git_fail(_git: str, wd: Path, args: list[str], timeout: int = 30):
                if args[:2] == ["rev-parse", "--show-toplevel"]:
                    return _cp(args, stdout=str(repo) + "\n")
                if args[:2] == ["rev-parse", "--verify"]:
                    return _cp(args, stdout="abc\n")
                if args[:1] == ["merge-base"]:
                    return _cp(args, stdout="abc\n")
                if args[:2] == ["diff", "--name-only"]:
                    return _cp(args, stdout="a.py\0")
                if args[:2] == ["diff", "--stat"]:
                    return _cp(args, returncode=128, stderr="fatal: bad diff")
                return _cp(args)

            with mock.patch.object(orchestrate, "run_git", side_effect=fake_git_fail):
                with self.assertRaises(RuntimeError):
                    orchestrate.extract_review_diff("git", subdir, False, "main", 10000)

    def test_create_run_dir_atomic_and_non_utf8_exclude_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            info_dir = repo / ".git" / "info"
            info_dir.mkdir(parents=True)
            exclude_file = info_dir / "exclude"
            raw_header = b"# \xff non-utf8 comment\r\n*.tmp"
            exclude_file.write_bytes(raw_header)

            d1 = orchestrate.create_run_dir(repo, "review")
            d2 = orchestrate.create_run_dir(repo, "review")
            self.assertNotEqual(d1, d2)
            self.assertTrue(d1.is_dir() and d2.is_dir())
            raw_after = exclude_file.read_bytes()
            self.assertTrue(raw_after.startswith(raw_header + b"\n"))
            self.assertEqual(raw_after.count(b".dual-engine/"), 1)


class TestInvokeAndSubcommands(unittest.TestCase):
    def test_invoke_codex_popen_stdout_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            result_file = run_dir / "result.md"
            stderr_file = run_dir / "stderr.log"

            class FakeProc:
                pid = 12345

                def poll(self):
                    return 0

                def wait(self, timeout: int | None = None) -> int:
                    return 0

                def kill(self) -> None:
                    pass

            def fake_popen(cmd, stdin=None, stdout=None, stderr=None, **_kwargs):
                self.assertIn("-o", cmd)
                stdout.write(b"VERDICT: APPROVE\n")
                stderr.write(b"info line\n")
                return FakeProc()

            with mock.patch.object(orchestrate.subprocess, "Popen", side_effect=fake_popen):
                rc = orchestrate.invoke_codex(
                    codex_bin="codex",
                    workdir=run_dir,
                    prompt="hello",
                    model="gpt-6.2-sol",
                    effort="high",
                    sandbox="read-only",
                    result_file=result_file,
                    stderr_file=stderr_file,
                    skip_git_check=True,
                    timeout=30,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(result_file.read_text(encoding="utf-8").strip(), "VERDICT: APPROVE")
            self.assertEqual(stderr_file.read_text(encoding="utf-8").strip(), "info line")

    def test_invoke_codex_recovers_from_teardown_hang(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            result_file = run_dir / "result.md"
            stderr_file = run_dir / "stderr.log"

            class HungTeardownProc:
                pid = 54321

                def poll(self):
                    return None

                def wait(self, timeout: int | None = None) -> int:
                    return 0

                def kill(self) -> None:
                    pass

            def fake_popen(_cmd, stdin=None, stdout=None, stderr=None, **_kwargs):
                result_file.write_text("VERDICT: SOLID\n\n## P0 Critical Flaws\n- None\n", encoding="utf-8")
                stderr.write(b"codex output\ntokens used\n1,234\n")
                stderr.flush()
                return HungTeardownProc()

            with (
                mock.patch.object(orchestrate, "POLL_INTERVAL_S", 0.01),
                mock.patch.object(orchestrate, "TEARDOWN_GRACE_S", 0.02),
                mock.patch.object(orchestrate.subprocess, "Popen", side_effect=fake_popen),
                mock.patch.object(orchestrate, "_terminate_process_tree") as kill_tree,
            ):
                rc = orchestrate.invoke_codex(
                    codex_bin="codex",
                    workdir=run_dir,
                    prompt="hello",
                    model="gpt-6.2-sol",
                    effort="low",
                    sandbox="read-only",
                    result_file=result_file,
                    stderr_file=stderr_file,
                    skip_git_check=True,
                    timeout=10,
                )
            self.assertEqual(rc, 0)
            kill_tree.assert_called_once()
            self.assertIn("hung during teardown", stderr_file.read_text(encoding="utf-8"))

    def test_preflight_rejects_non_codex_version_and_handles_acl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            codex_dir = fake_home / ".codex"
            codex_dir.mkdir()
            (codex_dir / "auth.json").write_text("{}", encoding="utf-8")

            buf = io.StringIO()
            with (
                mock.patch.object(orchestrate.Path, "home", return_value=fake_home),
                mock.patch.object(orchestrate, "resolve_codex_bin", return_value="/usr/bin/codex"),
                mock.patch.object(orchestrate, "resolve_git_bin", return_value="/usr/bin/git"),
                mock.patch.object(
                    orchestrate.subprocess,
                    "run",
                    return_value=_cp(["/usr/bin/codex", "--version"], stdout="codex-cli 0.99.0\n"),
                ),
                redirect_stdout(buf),
            ):
                rc = orchestrate.main(["preflight", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["codex_auth_present"])

            buf_wrong_bin = io.StringIO()
            with (
                mock.patch.object(orchestrate.Path, "is_file", side_effect=PermissionError("denied")),
                mock.patch.object(orchestrate, "resolve_codex_bin", return_value="/usr/bin/python3"),
                mock.patch.object(orchestrate, "resolve_git_bin", return_value="/usr/bin/git"),
                mock.patch.object(
                    orchestrate.subprocess,
                    "run",
                    return_value=_cp(["/usr/bin/python3", "--version"], stdout="Python 3.12.0\n"),
                ),
                redirect_stdout(buf_wrong_bin),
            ):
                rc_fail = orchestrate.main(["preflight", "--json"])
            self.assertEqual(rc_fail, 1)
            fail_payload = json.loads(buf_wrong_bin.getvalue())
            self.assertFalse(fail_payload["ok"])
            self.assertFalse(fail_payload["codex_auth_present"])

    def test_challenge_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            plan = repo / "plan-brief.md"
            plan.write_text("## Proposal\nUse queue with {max_size: 10}.\n", encoding="utf-8")

            buf = io.StringIO()
            with (
                mock.patch.object(orchestrate, "resolve_git_bin", return_value=None),
                redirect_stdout(buf),
            ):
                rc = orchestrate.main(
                    ["challenge", "--workdir", str(repo), "--plan", str(plan), "--dry-run"]
                )
            self.assertEqual(rc, 0)

            runs = list((repo / ".dual-engine" / "runs").iterdir())
            self.assertEqual(len(runs), 1)
            run_dir = runs[0]
            prompt_text = (run_dir / "prompt.md").read_text(encoding="utf-8")
            self.assertIn("Use queue with {max_size: 10}.", prompt_text)
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "challenge")
            self.assertEqual(summary["sandbox"], "read-only")
            self.assertEqual(summary["verdict"], "SOLID")

    def test_review_dry_run_excludes_sensitive_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()

            def fake_run_git(_git_bin: str, _workdir: Path, args: list[str], timeout: int = 30):
                if args[:2] == ["rev-parse", "--show-toplevel"]:
                    return _cp(args, stdout=str(repo) + "\n")
                if args[:2] == ["rev-parse", "--verify"]:
                    return _cp(args, stdout="abc123\n")
                if args[:2] == ["diff", "--name-only"]:
                    return _cp(args, stdout="src/app.py\0.env\0.dual-engine/runs/x/prompt.md\0")
                if args[:2] == ["ls-files", "--others"]:
                    return _cp(args, stdout="keys/dev.key\0")
                if args[:2] == ["diff", "--stat"]:
                    return _cp(args, stdout=" src/app.py | 2 +-\n 1 file changed\n")
                if args[:2] == ["diff", "--no-color"]:
                    return _cp(args, stdout="diff --git a/src/app.py b/src/app.py\n+x = {1: 2}\n")
                return _cp(args)

            buf = io.StringIO()
            with (
                mock.patch.object(orchestrate, "resolve_git_bin", return_value="git"),
                mock.patch.object(orchestrate, "run_git", side_effect=fake_run_git),
                redirect_stdout(buf),
            ):
                rc = orchestrate.main(
                    [
                        "review",
                        "--workdir",
                        str(repo),
                        "--goal",
                        "Verify dict update",
                        "--verification",
                        "pytest passed",
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)
            run_dir = next((repo / ".dual-engine" / "runs").iterdir())
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "review")
            self.assertEqual(summary["sandbox"], "read-only")
            self.assertEqual(summary["verdict"], "APPROVE")
            self.assertEqual(summary["excluded_sensitive_files"], [".env", "keys/dev.key"])
            prompt_text = (run_dir / "prompt.md").read_text(encoding="utf-8")
            self.assertIn("Verify dict update", prompt_text)
            self.assertIn("+x = {1: 2}", prompt_text)

    def test_delegate_dry_run_scope_violation_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            brief = repo / "task-brief.md"
            brief.write_text("# Delegation Brief\n## Goal\nFix bug.\n", encoding="utf-8")

            snapshots = [
                {"src/core.py": {"status": " M", "sha256": "111"}},
                {
                    "src/core.py": {"status": " M", "sha256": "222"},
                    "README.md": {"status": " M", "sha256": "999"},
                },
            ]

            buf = io.StringIO()
            with (
                mock.patch.object(orchestrate, "resolve_git_bin", return_value="git"),
                mock.patch.object(orchestrate, "resolve_git_toplevel", return_value=repo),
                mock.patch.object(orchestrate, "snapshot_git_status", side_effect=snapshots),
                redirect_stdout(buf),
            ):
                rc = orchestrate.main(
                    [
                        "delegate",
                        "--workdir",
                        str(repo),
                        "--brief",
                        str(brief),
                        "--allow",
                        "src/core.py",
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 4)
            run_dir = next((repo / ".dual-engine" / "runs").iterdir())
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "delegate")
            self.assertEqual(summary["sandbox"], "workspace-write")
            self.assertEqual(summary["effort"], "xhigh")
            self.assertEqual(summary["exit_code"], 4)
            self.assertEqual(summary["touched_files"], ["README.md", "src/core.py"])
            self.assertEqual(summary["unexpected_files"], ["README.md"])
            self.assertTrue(summary["scope_violation"])


if __name__ == "__main__":
    unittest.main()
