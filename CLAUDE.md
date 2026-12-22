# Project guide for Claude Code (commander)

## What this project is

zcrew turns Claude Code or Codex into a commander that plans, delegates to ZCode (GLM) workers over MCP, reviews their diffs and runs the tests itself. It ships as a Windows installer plus a stdlib-only Python CLI (`zcrew`), and includes read-only views of worker activity (`zcrew runs/show/stats/watch` and `zcrew dashboard`).

## Architecture

- `scripts/zcrew.py` — CLI entry; dispatches to sibling modules loaded by path (`importlib`), not as a package.
- `scripts/commander.py` — `enable/disable/status/config`; writes the CLAUDE.md import block and the sha256-marked policy copy in `AGENTS.override.md`.
- `scripts/zcode_activity.py` — read-only reader over ZCode's SQLite db (`~/.zcode/cli/db/db.sqlite`, `mode=ro`) → `SessionSummary` / `Activity`.
- `scripts/activity_cli.py` — terminal views (`runs/show/stats/watch`); owns `ICONS`, `LABELS`, time formatting reused by the dashboard.
- `scripts/gate.py` — `zcrew gate`: mechanical review gate (scope / DO NOT / tests / VERIFY, plus a PASS / FAIL / INCONCLUSIVE / JUDGMENT verdict per acceptance criterion from its proof) over the contract record that `bridge_compat.patch_run_hooks` writes to `~/.zcode-commander/gate/` at `agent-start`. Config keys `gateMode` (`warn`|`off`) and `wrapUpSeconds` (time box; 0 = off). VERIFY runs queue machine-wide (`~/.zcode-commander/gate/verify.lock`; `--no-queue`).
- `scripts/lint.py` — `zcrew lint`: contract v2 check (PROMISE, TYPE, a proof per acceptance criterion, evidence that fits TYPE, correction budget); the logic is `bridge_compat.lint_contract`, which the bridge also runs at `agent-start` (config `contractLint`: `block` default | `warn` | `off`; `zcrew cx run/fix` too). Every round's prompt is kept in the gate record (`prompts`).
- `scripts/contract_view.py` — `zcrew contract`: a run's rounds (R1 contract, R2+ corrections), parsed contract and each criterion's last gate verdict (`lastGate`, written by `zcrew gate`); `--json` feeds the mod's contract viewer.
- `scripts/capacity.py` — `zcrew capacity`: the account's concurrency limit, estimated from 1302 errors in `model_usage` against workers busy (top-level turns); `--apply` writes `concurrencyLimit` to the user config. The cap itself is enforced in `bridge_compat.patch_worker_slots`: every run takes one of N exclusive `zcrew:worker-slot:*` leases in the upstream cross-process lease db, N = `concurrencyTarget`% of `concurrencyLimit` ≤ `maxWorkers`, minus one for 10 min after a 1302.
- `scripts/codex_hook.py` — Codex `Stop` hook (`.codex/hooks.json`, installed by `enable --commander codex`): waits on gate-record runs when the commander's last message has `[zcrew:wait]`, reports ended/stalled runs once with the gate result (`{"decision":"block"}`), never fails Codex.
- `mod/zcrew/` — Claude Code mod (TypeScript hooks module, no npm deps, no build): hands-free waiting on worker runs via `$.mcp.call(zcode_executor, agent-observe)`, auto band / status line / sidebar pane, runs `zcrew gate --json` and wakes Claude. Pure logic in `hooks/model.ts`; check with `claude plugin validate mod/zcrew` and `claude plugin test mod/zcrew`. Installed from `.claude-plugin/marketplace.json`.
- `scripts/dashboard.py` + `scripts/dashboard.html` — `http.server` on 127.0.0.1:8765, GET-only: `/`, `/api/sessions?limit=N`, `/api/sessions/<id>/activity?after=<cursor>`, `/api/quota` (Coding Plan quota: Z.ai's API when a key is set, else an estimate from the ZCode db; `scripts/zcode_quota.py`). Single self-contained HTML page, inline CSS/JS, polling.
- `scripts/bridge_compat.py`, `zcode_bridge_launcher.py` — shim/launcher for the upstream coder-mcp-bridge (pinned ref in `manifest.json`).
- `scripts/doctor.py`, `context_report.py` — readiness checks, context-budget report.
- `policy/COMMANDER.md` — commander policy source; `templates/` — starters for `enable --with-templates`.
- Boundaries: the ZCode db is **never written**; the dashboard binds 127.0.0.1 only, rejects foreign Host headers, sends a strict CSP (no external scripts/fonts/CDN), and renders server text via `textContent` only. Scope (`DIR` / `--all`) comes from the command line, never from the page.
- External systems: ZCode Desktop 3.14 (db + MCP), Claude Code / Codex CLIs, GitHub releases (`get.ps1`).

## Stack and conventions

- Language/runtime: Python 3.11+ (`tomllib`; dev machine 3.12), **standard library only**; PowerShell 5.1/7 for installers; vanilla HTML/CSS/JS (ES5-style, no build step) for the dashboard.
- Package manager: none — no third-party dependencies at runtime or in tests.
- Style: `from __future__ import annotations`, full type hints, dataclasses for records, small pure functions, comments only for non-obvious "why". Tests use `unittest` with fixtures built in temp dirs (see `tests/test_zcode_activity.py` `Fixture`). Conventional Commits.

## VERIFY — commands the reviewer runs on every worker result

Put these straight into each worker contract's VERIFY section, and run them yourself before you accept any result.

```text
install     (none — stdlib only)
test        python -m unittest discover -s tests
test (one)  python -m unittest discover -s tests -p "test_dashboard.py"
mod         sh mod/zcrew/tests/zcrew-model-test.sh   (model.test.ts with bun, any OS)
            claude plugin validate mod/zcrew && claude plugin test mod/zcrew   (hooks too; inside Claude Code)
lint        python -m py_compile scripts/*.py
build       (none)
run         python scripts/zcrew.py dashboard --no-open   → http://127.0.0.1:8765/
```

Baseline 2026-12-22: 740 tests, OK, 5 skipped (~60 s); mod model tests 79. CI (`.github/workflows/zcrew-ci.yml`) runs the Python tests on Windows and Ubuntu (Python 3.11 and 3.12) and the mod model tests on every PR.

## Never change without asking the user

- The dashboard JSON API shape (`/api/sessions`, `/api/sessions/<id>/activity`) and `SessionSummary` / `Activity` fields — `zcrew runs/show/watch` share them.
- Security posture of the dashboard: 127.0.0.1 bind, Host check, CSP, GET-only, read-only db access.
- Adding any dependency (pip, npm, CDN, web fonts) — the project is stdlib-only and offline by design.
- `policy/COMMANDER.md`, `AGENTS.override.md` (sha256-marked, generated by `zcrew enable`), `manifest.json` versions, `get.ps1` / `scripts/install.ps1`.

## Pull requests and releases

- Every change goes in through a PR from a branch, never as a local edit in `~/.zcrew/src` (`zcrew update` refuses to run over local changes, and a forced update drops them). The PR template's checklist is the definition of done: zcrew-ci green on both OSes, no test deleted, weakened or skipped, mod changes tested with `claude plugin test` on Windows, a reviewer who did not write the change, a CHANGELOG entry under "Unreleased".
- The owner merges. A worker never approves or merges its own change.
- Release: one PR that bumps `manifest.json` (asking first, as above), moves "Unreleased" in CHANGELOG.md under the new version with the date, and updates the test baseline in this file and in `AGENTS.md`. After it merges, the owner creates tag `vX.Y.Z` on that merge commit and the GitHub release "zcrew vX.Y.Z" with the CHANGELOG section as notes. The mod's own version is `mod/zcrew/.claude-plugin/plugin.json`; bump it when the mod changes.

## Delegation notes

- Workers read `AGENTS.md` in this repo. Keep the rules there, so each contract only has to describe the task.
- Parallel workers use `git worktree`s. They only see files that are committed, so commit `AGENTS.md` first.
- Model, reasoning level, worker count and correction budget come from `.claude/zcode-commander.json` if it exists, and from `~/.zcode-commander/config.json` otherwise.

<!-- zcode-commander:begin -->
@~/.claude/zcode-commander/COMMANDER.md
<!-- zcode-commander:end -->
