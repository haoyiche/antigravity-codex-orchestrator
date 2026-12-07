# Delegation Brief

> Fill this template before running L3 `delegate`. Keep scope tight and verification deterministic.

## Goal
- <1-3 sentences describing the exact bug fix or implementation target and acceptance criteria>

## Allowed Files (Strict Whitelist)
- `<relative/path/to/file1>`
- `<relative/path/to/file2>`

*(Only files listed here and passed via `--allow` may be modified or created. Any change outside this list will trigger `SCOPE_VIOLATION` and exit code `4`.)*

## Forbidden Zones
- Do NOT modify configuration, lockfiles, CI pipelines, unrelated modules, or auth/secret files.
- <Add task-specific off-limits files or directories>

## Context Pointers (Read-Only References)
- `<relative/path/to/spec_or_interface>:<line-range>` — <why relevant>
- `<relative/path/to/failing_test>` — <reproduction note>

## Constraints & Non-Goals
- Keep changes minimal and idiomatic to the surrounding codebase.
- Avoid defensive boilerplate: do NOT add redundant internal checks, speculative abstractions, or extra wrapper layers beyond what the real failure boundary requires.
- Preserve existing public APIs and unrelated comments/docstrings.
- Do NOT swallow exceptions, bypass checks, or weaken existing assertions.

## Verification Command
```bash
<exact test / lint / typecheck command Codex should run after editing>
```

## Required Report Format
Return a concise final report containing:
1. **Summary**: Root cause / change made (2-4 bullets)
2. **Modified Files**: Exact paths touched and why
3. **Verification Output**: Exact command run and observed pass/fail summary
4. **Residual Risks**: Any edge cases or follow-ups noticed
