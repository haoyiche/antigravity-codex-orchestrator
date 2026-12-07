---
name: dual-engine
description: Hybrid L0-L3 dual-engine orchestrator combining Antigravity (primary driver) with local OpenAI Codex CLI for L1 adversarial plan challenge (`challenge`), L2 independent blind code review (`review`), and L3 contract-scoped delegation (`delegate`). Use when validating high-risk architectures, running a blind diff review before commit, or delegating hard algorithmic/concurrency bugs with strict file whitelists.
---

# Dual-Engine Orchestrator (Antigravity × Codex CLI)

Pair **Antigravity (Gemini)** (wide-context exploration, UI/browser work, fast low-boilerplate implementation, and final arbiter) with **local OpenAI Codex CLI** as an isolated red-team challenger (L1), blind bug-catcher without pushing defensive bloat (L2), and deep algorithmic/concurrency specialist (L3).

## 1. L0–L3 Routing Matrix

| Level | When to Use | Subcommand | Sandbox | Default Effort | Max Rounds |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **L0** | Routine coding, exploration, UI/frontend, browser tasks, docs | *(none — Antigravity direct)* | — | — | — |
| **L1** | Architecture choice, schema/protocol changes, high-risk refactors | `challenge` | `read-only` | `high` | 1 |
| **L2** | Key phase gate, complex logic, pre-commit blind diff review | `review` | `read-only` | `high` (`xhigh` optional) | **2** |
| **L3** | Hard algorithms, race conditions, bugs unresolved after 2 tries | `delegate` | `workspace-write` | `xhigh` | 1 (+ verification) |

## 2. Model & Environment Configuration

- Default model: `gpt-6.2-sol`
- Default reasoning effort: `high` for `challenge` and `review`; `xhigh` for `delegate` (valid choices: `low`, `medium`, `high`, `xhigh`, `max`, `ultra`).
- Override defaults per call via `--model <name>` and `--effort <level>`, or globally via environment variables:
  - `DUAL_ENGINE_CODEX_MODEL`
  - `DUAL_ENGINE_CODEX_EFFORT`

## 3. Preflight & Sandbox Note

All L1–L3 orchestration workflows and safety guardrails require **Python 3.9+** via `<skill_dir>/scripts/orchestrate.py`. *(Windows also ships `./scripts/run-codex.ps1` as a lightweight raw CLI wrapper for direct `exec`/`review`/`resume` calls without L2 diff filtering or L3 scope verification.)*

Run `preflight` before your first live invocation in a session:

```bash
python <skill_dir>/scripts/orchestrate.py preflight
```

*(Use `python3` on macOS/Linux. Because Codex CLI requires outbound network access and local CLI auth, invoke live `preflight`, `challenge`, `review`, and `delegate` calls with `BypassSandbox: true` when running inside a network-restricted agent sandbox.)*

## 4. L1 — Plan Challenge (`challenge`)

Use before committing to an irreversible or high-risk design.

1. Write a concise `plan-brief.md` (<= 1 page) covering: Context, Proposed Approach, Alternatives Considered, and Risks / Open Questions.
2. Invoke `challenge` (sandbox locked to `read-only`):

```bash
python <skill_dir>/scripts/orchestrate.py challenge \
  --workdir <repo_path> \
  --plan <path/to/plan-brief.md> \
  [--model gpt-6.2-sol] [--effort high]
```

3. Read `result.md`, evaluate Codex's `P0 Critical Flaws`, `Blind Spots`, and `Simplifications` against real codebase constraints, and present concrete trade-offs to the user before implementing.

## 5. L2 — Blind Review Gate (`review`)

Primary daily quality gate. Keep Codex strictly **context-isolated**: never forward conversation history or prior reasoning—only pass `--goal`, optional `--verification`, and the extracted `git diff`.

1. Ensure changes are visible in git (working tree, `--staged`, or `--base <git-ref>`).
2. Run `review` (sandbox locked to `read-only`, template: `references/blind-review-prompt.md`):

```bash
python <skill_dir>/scripts/orchestrate.py review \
  --workdir <repo_path> \
  --goal "<1-2 sentence objective summary>" \
  [--staged | --base main] \
  [--verification "<tests/lint summary>"] \
  [--effort high]
```

3. Interpret the structured output (`VERDICT: APPROVE | CHANGES_REQUESTED` + `P0 / P1 / P2`):
   - **Independently verify** every P0/P1 claim against the actual code; do not blindly accept false positives or speculative/over-defensive boilerplate suggestions.
   - Fix valid P0/P1 issues (P2 is optional and never blocks `APPROVE`).
   - **Convergence Cap (Hard Rule)**: Run at most **2 review rounds** per task. If `CHANGES_REQUESTED` persists after round 2, stop and escalate the unresolved findings to the user.

## 6. L3 — Contracted Delegation (`delegate`)

Escape hatch when Antigravity hits a wall (2 failed fix attempts) or faces a localized, high-complexity algorithmic/concurrency problem.

1. Draft a `task-brief.md` based on `references/delegate-brief.md` specifying Goal, **Allowed Files (Strict Whitelist)**, Forbidden Zones, Context Pointers, and Verification Command.
2. Run `delegate` (sandbox `workspace-write`) with explicit `--allow` paths:

```bash
python <skill_dir>/scripts/orchestrate.py delegate \
  --workdir <repo_path> \
  --brief <path/to/task-brief.md> \
  --allow src/core/engine.py --allow tests/test_engine.py \
  [--effort xhigh]
```

3. Inspect `summary.json` and `result.md`:
   - Check `scope_violation`: if `true` (runner exits with code `4`), review `unexpected_files` immediately and revert unauthorized edits.
   - Run the verification command directly yourself and inspect the full `git diff` before marking the task done.

## 7. Artifacts & Context Hygiene

- By default, every invocation writes artifacts under `<workdir>/.dual-engine/runs/<timestamp>-<mode>/` (and auto-registers `.dual-engine/` in the target repo's local `.git/info/exclude`). Override the root directory via `--runs-dir <path>` or `DUAL_ENGINE_RUNS_DIR`:
  - `summary.json` — exit code, duration, verdict/scope status, changed files
  - `result.md` — Codex's final structured response
  - `prompt.md` — exact assembled prompt sent to Codex
  - `stdout.log` / `stderr.log` — raw CLI output logs
- **Context Budget**: Read ONLY `summary.json` and `result.md` back into conversation context. Only inspect `stderr.log` when `exit_code != 0`.
- **Security Hygiene**: Never include `.env`, API keys, private keys, tokens, or `~/.codex/auth.json` inside briefs, goal strings, or diffs sent to Codex.
