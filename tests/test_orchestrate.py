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

    def test_parse_verdict_and_severity_counts(self) -> None:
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
        self.assertEqual(orchestrate.parse_verdict(text), "CHANGES_REQUESTED")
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


class TestSubcommandsDryRun(unittest.TestCase):
    def test_preflight_json_mocked(self) -> None:
        buf = io.StringIO()
        with (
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
        self.assertEqual(payload["codex_bin"], "/usr/bin/codex")
        self.assertEqual(payload["codex_version"], "codex-cli 0.99.0")
        self.assertEqual(payload["git_bin"], "/usr/bin/git")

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
            repo = Path(tmp)

            def fake_run_git(_git_bin: str, _workdir: Path, args: list[str], timeout: int = 30):
                if args[:2] == ["rev-parse", "--verify"]:
                    return _cp(args, stdout="abc123\n")
                if args[:2] == ["diff", "--name-only"]:
                    return _cp(args, stdout="src/app.py\n.env\n.dual-engine/runs/x/prompt.md\n")
                if args[:2] == ["ls-files", "--others"]:
                    return _cp(args, stdout="keys/dev.key\n")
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
            repo = Path(tmp)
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
            self.assertEqual(rc, 0)
            run_dir = next((repo / ".dual-engine" / "runs").iterdir())
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "delegate")
            self.assertEqual(summary["sandbox"], "workspace-write")
            self.assertEqual(summary["effort"], "xhigh")
            self.assertEqual(summary["touched_files"], ["README.md", "src/core.py"])
            self.assertEqual(summary["unexpected_files"], ["README.md"])
            self.assertTrue(summary["scope_violation"])


if __name__ == "__main__":
    unittest.main()
