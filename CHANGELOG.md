# Changelog

All notable changes to the Claude Commander × ZCode Executor Kit are recorded here.

## Unreleased

## 0.19.0 — 2026-12-23

Cards no longer hang at "รอ Claude ตัดสิน" after the verdict, each worker's remaining quota is visible, and parallel workers reuse three worktrees per project instead of filling the disk. Mod 0.10.0: after `zcrew update`, run `/plugin marketplace update zcrew` and `/plugin update zcrew@zcrew`, then restart Claude Code.

### Added

- **`zcrew worktree`: parallel workers no longer fill the disk with worktrees.** `add TASK` gives a task one of 3 slots per project and reuses a slot whose last task is merged, build output included. `list` shows every worktree's size and why it must be kept. `clean` lists what can go and deletes only with `--yes`: never uncommitted, hidden or unmerged work, a worktree whose run is not finished, has no verdict yet or was sent back (7 days, or until a later run there is accepted), or ignored files that are not build output (`--drop-ignored` for those). Branches are kept. With `gateMode: off` there are no run records, so a run that waits for review is not seen. The commander policy now uses the slots.
- **`zcrew quota [--json]`: how much quota each worker has left** and when it resets, with the time it was read. GLM comes from Z.ai's quota API (a refused key is now named as such instead of "unexpected response"), Codex from its own session files, without a network call. agy cannot be asked without spending its quota: it shows as out until the reset named in the last quota error of a `zcrew ag` run, else as unknown.
- **The mod's pane shows it** (mod 0.10.0), e.g. `GLM เหลือ 62% · Codex เหลือ 58% · agy หมด รีเซ็ต 12:15 (06:58)`, read at session start and every 5 minutes.

### Changed

- **`zcrew gate RUN --accept` no longer runs the same VERIFY twice.** When the code, the contract and the round are the same as in the last gate (at most 24 hours ago), the decision takes its results over and says so. Changed code is checked again; a failed result is tried again unless you override or reject; a plain `zcrew gate RUN` always runs everything. Files git ignores do not count as a change; with submodules or nested checkouts nothing is reused. When files change while VERIFY runs, the gate says so and keeps nothing for reuse. It cannot tell in a repository with submodules or nested checkouts, and gives no warning there.
- **`agent-close` on a run nobody decided is recorded as `closed`** in the gate record: closed, not accepted. A later `--accept` still counts.

### Fixed

- **`zcrew ag` reported a run as completed when agy was out of quota.** agy sends its quota warning as a normal answer and ends the turn; such a run is now failed, with the warning as its error.
- **Cards hung at "รอ Claude ตัดสิน" after the verdict was recorded** (mod 0.9.1). Every round of a ZCode thread shares the record named after its first run, but the mod looked for a file named after the correction. A card now reads the thread's record and only its own round's verdict. A run that was only closed shows "ปิดแล้ว" and no longer counts as accepted.
- **VERIFY commands starting with `sh` or `bash` failed on Windows** ("'sh' is not recognized"): the gate runs them through Git Bash.
- **Four mod tests had gone stale** in 0.18.0, which CI cannot see because it runs only the model tests: `claude plugin test mod/zcrew` passes again.
- **`--no-verify` made proven criteria INCONCLUSIVE** and so blocked the accept after a full gate. It keeps the proven result now.
- **A verdict could be lost** when another process wrote the same gate record at that moment (a slow gate, `zcrew cx`/`ag`, the bridge). Every writer now changes the record as it is on disk, under a lock.
- **`zcrew gate OLD_RUN --accept` settled the correction** that followed it, because the rounds share one record. It is refused and names the latest run. `--self` with `--accept`/`--reject` is refused too: it records nothing.
- **A failed `agent-close`** no longer marks the card closed, and a Codex run decided between two polls no longer stays "running".
- **A Codex correction after a reject disappeared** from the mod's feed and from the Codex Stop hook, because the reject of the earlier round counted for it.

## 0.18.0 — 2026-12-22

The zcrew mod (0.9.0) no longer leaves finished runs hanging at "รอ Claude ตัดสิน", shows useful numbers while idle, and draws symbols Windows terminals can show. The repo gets CI on Windows and Ubuntu, and Python 3.11 is now required.

### Added

- **CI.** `zcrew-ci` runs the Python tests on Windows and Ubuntu (Python 3.11 and 3.12) and the mod's model tests (bun) on every pull request and push to main. `mod/zcrew/tests/zcrew-model-test.sh` runs the model tests outside Claude Code.
- **Pull request template** with the definition of done, and release steps in CLAUDE.md.
- **Idle pane.** With no worker running, the zcrew pane shows the last 24 hours for the session folder (done, first pass, failed) and the three newest finished tasks, instead of an empty board. It reads `zcrew stats --days 1 --json` at most every 5 minutes, and again soon after a run ends.
- **`glyphs` option for the mod** (`auto` | `full` | `safe` | `ascii`). VS Code's terminal font on Windows lacks some HUD symbols and draws them as empty boxes or a wrong sign (◻, ◎ shown as €). `auto`, the default, uses `safe` on Windows: symbols from the WGL4 set Windows terminal fonts carry. `ascii` keeps to plain ASCII.

### Changed

- **Python 3.11 or newer is required** (was 3.10). The installer's Codex step (`codex_config.py apply`, which sets the MCP timeouts in `~/.codex/config.toml`) reads TOML with `tomllib`, which exists only from Python 3.11, so on 3.10 it failed to import; `get.ps1`, the installer and the docs now say 3.11.

### Fixed

- **Runs hung at "รอ Claude ตัดสิน".** The mod woke Claude once per finished run; if Claude was busy, or reviewed without recording a verdict, the card waited for the rest of the session. Now the card shows how long it has waited, the mod reminds Claude after 15 minutes (the runs that are due in one prompt, at most twice per run, never for a stale card), marks the card stale after 2 hours, and offers `[ให้ Claude ตรวจ]` and, when stale, `[ปิดการ์ด]`. The commander policy says every finished run ends with accept, reject or agent-close. Mod 0.9.0.
- **A Codex test failed on Windows runners** whose temp folder is an 8.3 short path (`RUNNER~1`): the test now compares against the resolved long path, as `zcrew cx` reports it.
- **A PATH test failed on Linux and macOS** (`test_add_expands_variables_for_comparison`): PATH entries are compared with Windows `%VAR%` expansion (`ntpath.expandvars`) on every OS, not the host's.
- **Stale baselines in CLAUDE.md and AGENTS.md** (363 tests): now 740. CLAUDE.md lists the dashboard's `/api/quota`.
- **The pane header fell apart vertically** ("ช่าง", the slot squares and "1/5" on separate lines) when it was one column wider than the pane: every text in the row wrapped on its own. The row now keeps a column to spare and truncates instead of wrapping.

## 0.17.1 — 2026-12-20

Workers can use models released after the ZCode installer, like GLM-5.4.

### Fixed

- **Models released after the ZCode installer were refused** (`Provider Registry 中不存在 Model: …/GLM-5.4`). The launcher, `zcrew config` and `zcrew doctor` always read the model table of the installer. They now read the newest one: ZCode Desktop downloads newer tables into `~/.zcode/v2/runtime/provider/`, and one with the same schema and a higher revision wins. Restart Claude Code or Codex after updating, so the bridge starts again.

## 0.17.0 — 2026-12-20

Contract v2 (from the THPForge RULES.md standard: close work from what was promised, never from what was done), and the Claude Code mod (0.8.0) redrawn as a sci-fi HUD with a contract viewer.

### Added

- **Every round's prompt is kept.** The bridge stores the commander's text for each agent-start in the gate record (`prompts`: R1 the contract, R2+ the corrections; 64000 characters each). Before, only round 1's parsed contract was kept, so corrections could not be reviewed later. Codex runs (`zcrew cx run/fix`) keep them too.
- **Contract v2 and `zcrew lint`.** A contract names its PROMISE (or `none - <reason>`) and TYPE, and every acceptance criterion its proof after `proof:` (`test NAME`, a `` `command` ``, `gate CHECK`, or a value to read back); the evidence must fit TYPE (a bug names a repro, a refactor pins its output, a feature names what must not change, perf gives before/after numbers, storage reads back). `zcrew lint FILE` checks it; the bridge runs the same check at `agent-start` and refuses the run while it fails (`contractLint`: `block`, the default; `warn` only reports; `off`). A third correction on one thread is refused: open a new thread with a full contract.
- **Per-criterion gate verdicts.** `zcrew gate` gives each acceptance criterion PASS / FAIL / INCONCLUSIVE / JUDGMENT: proof commands run (once, sharing VERIFY's results), a named test must exist in the code and pass in VERIFY's output, `gate tests` takes that check's result. A proof that could not run is INCONCLUSIVE, never PASS; a FAIL makes MECHANICAL FAIL; `--accept` with an INCONCLUSIVE criterion needs `--override`. The report has `acceptance`, `dod` counts and `verdict` (PASS / ISSUES / INCONCLUSIVE); the last result is kept in the record.
- **`zcrew contract RUN`**: what was sent to the worker round by round, with each criterion's verdict (`--json` for the mod).
- **Mod 0.8.0: HUD status line** (5-hour window first with T- countdown, burn rate from its own readings, a ⚠ stop-new-work warning when the window will run out before reset, then 7D, CTX, the crew and its DoD), **HUD pane** (block digits, 48-segment ring, DoD per run) and **contract viewer** (`[คำสั่ง]` on a run: the contract, its criteria with verdicts, and each round's text, rounds switched by buttons).
- `policy/COMMANDER.md` v4, `AGENTS.md` rules 9-10 and `examples/worker-contract.md` describe contract v2.

### Changed

- **Old (v1) contracts are refused at agent-start by default.** Set `"contractLint": "warn"` in `.claude/zcode-commander.json` or `~/.zcode-commander/config.json` to keep v1 contracts running while you move to v2.
- The status line text changed shape (`◆ 42% ctx   ◆ 23% 5h` became `◢ 5H 23% ▰▰▱▱▱▱▱▱▱▱ │ … │ CTX 42%`).

Not yet seen in a running Claude Code app: the HUD pane, the viewer pane and its buttons are checked by the mod's model tests only (`claude plugin test mod/zcrew` was not run on this change), and whether a plugin pane takes arrow keys is unknown, so the rounds are buttons. Update with `zcrew update`, then `/plugin marketplace update zcrew` and `/plugin update zcrew@zcrew`.

## 0.16.0 — 2026-12-19

The Claude Code mod (0.7.0) shows how full each worker's context is.

### Added

- **Per-worker context gauge.** The pane gets a `◧ context ▰▰▰▰▱ 85% · 170k` row per worker, colored green, yellow or red; the band flags the hottest active worker with `⚠ ctx NN%` from 85%; a toast fires once per worker when it crosses 85%. The data is `last_context_tokens`, which `zcrew show --json` already prints, so no extra process runs.
- New mod option `contextWindow` (tokens, default 500000: GLM-5.3 in ZCode's `zcode-builtin.json`). With no usable window the gauge shows the token count only, never a guessed percent. Set it to 150000 to follow COMMANDER.md's "start a fresh thread past ~150k" rule instead of the model's real window.

Not yet seen in a running Claude Code app with a live worker: checked by the mod's tests and a real `zcrew show` payload only. Update the mod with `/plugin marketplace update zcrew`, then `/plugin update zcrew@zcrew`.

## 0.15.1 — 2026-11-24

### Fixed

- **Codex Stop hook failed on every turn on Windows.** Codex runs hook commands through PowerShell there, and PowerShell cannot parse `"python.exe" "zcrew.py" codex-hook stop` (ParserError: Unexpected token). `zcrew codex-hook install` / `zcrew enable --commander codex` now also write `commandWindows` (`& "python.exe" "zcrew.py" codex-hook stop; exit $LASTEXITCODE`). Existing installs are upgraded in place: run `zcrew codex-hook install` in the project again, then trust the changed hook in Codex (`/hooks`).

## 0.15.0 — 2026-11-12

An experimental third kind of worker: Google's Antigravity CLI, driven over its native Agent Client Protocol (`agy acp`). Opt-in, foreground only; ZCode and Codex are unchanged.

### Added

- **`zcrew ag` — Antigravity ACP worker (pilot).** `zcrew ag run CONTRACT.md` sends a worker contract to `agy acp --sandbox --disable-telemetry` in mode `auto`; `zcrew ag fix RUN CORRECTION.md` resumes the same ACP session in a fresh process, so the worker keeps its context. `zcrew ag gate RUN` is the usual review gate (SCOPE / DO NOT / tests / VERIFY) and refuses `--accept` on a run that did not complete; `zcrew ag status` lists the repo's runs. Permission requests are denied and the round is marked `blocked`, never successful. Reports and reduced event logs stay outside the repo in `~/.zcode-commander/ag/`.
- `zcrew ag doctor`: checks the CLI and the SDK, then a live `initialize` + `new_session` handshake with no model call — agy version, session resume, offered modes, account tier. `--offline` skips the handshake.
- Needs Antigravity CLI 1.5.5+ signed in, and the optional SDK in the Python that runs zcrew: `python -m pip install "agent-client-protocol>=1.0,<2"`. zcrew itself stays stdlib-only; without the SDK every other command works as before. Guide: [docs/ANTIGRAVITY-ACP.md](docs/ANTIGRAVITY-ACP.md).

Live-tested on Windows 11 with agy 1.5.5 and SDK 1.0.0 (run, gate, fix via resume, timeout, permission denial). Not yet tested live: Ctrl+C mid-turn. Mode `default` does not stop file edits, and writes outside the repo are invisible to the gate — use a committed or throwaway working tree.

## 0.14.0 — 2026-11-07

The Claude Code mod (0.6.0) gets a new look: numbers first on the status line, and a sectioned worker pane that shows what each worker is really doing.

### Added

- **Live worker cards in the pane.** Each running ZCode worker shows the file it is editing (`✎`), its last command with ✓/✗ (`$`), how long ago it last acted and its totals (`◷`), plus a time bar with % of its own time box. The pane is split into sections (Working / Needs you / To review / Done; Thai: กำลังทำ / ต้องดู / รอตรวจ / เสร็จแล้ว); finished runs take one line.
- `zcrew show SESSION --json --last N`: only the newest N activity items plus whole-session counts (`files_edited`, `commands`, `errors`) and `last_at_ms`, as compact ASCII JSON. The mod polls it once per tick per running worker. Without `--last` the output is unchanged.

### Changed

- Status line and band redesigned, no emoji: `◆ 81% ctx   ◆ 85% 5h ⟳18:10   ◆ 86% 7d ⟳18:00  ┃  ▶ 1 ทำอยู่  ✓ 2 ผ่าน  ◼◻◻◻◻ 1/5`. The reset time shows only past 80%. Claude Code's status line takes plain text, so colours stay on the band and pane.

## 0.13.0 — 2026-11-07

Fixes driven by 60 days of real logs across projects (466 worker tasks, 421 gate records): fewer false gate alarms, a named cause for every failed run, and a capacity estimate that survives outliers. Closes the rest of issue #2.

### Fixed

- **`zcrew gate` no longer runs file names as VERIFY commands.** A backticked file or folder inside a VERIFY bullet ("delete `.next` and `tsconfig.tsbuildinfo` first") used to be executed and fail. Such items are now skipped, listed in `gate.warnings` at agent-start and under JUDGMENT. Replayed over 829 recorded VERIFY items: exactly 12 dropped, the other 817 unchanged.
- **POSIX-style VERIFY commands run on Windows.** `rm -rf …`, `PORT=4541 npm run …` and `test -f …` failed under cmd.exe; they now run through Git for Windows' bash (never WSL's `System32\bash.exe`), and the result says `(via bash)`. Without Git Bash the FAIL carries a hint. VERIFY runs get `stdin=DEVNULL`.
- **Failed runs say why.** agent-start / agent-wait / agent-observe add a `failure` object (`kind`, `message`, `advice`, `resetsAt`) to failed and timed-out runs: GLM quota (1308–1321, reset shown in local time), 1302, 1305, z.ai network/5xx, model timeout, app-server exit, run lost. When the run's own error is opaque, the newest model error ZCode logged for that session is used (read-only).
- **The mod no longer calls an observe error "failed".** In the logs, 10 of 18 runs reported as "failed after 0 min" had no model error at all. A run the bridge no longer knows (bridge restart) is now `run lost` with advice; any other agent-observe error fails a run only after three in a row.
- **`zcrew capacity` estimated "about 1 at once"** because one stray 1302 decided the minimum. 1302s inside a server-side burst (≥20 within ±30 min) and ones with at most one worker busy are now ignored, and the estimate is the median busy count minus one (this machine: 4 instead of 1). The output lists what was ignored.
- **No UnicodeEncodeError on a cp1252 console or pipe** (issue #2 B): zcrew replaces characters the console cannot show.

### Changed

- `zcrew gate`: test files a worker adds outside SCOPE give a `scope-tests` WARN instead of failing `scope` (DO NOT still fails them). A JUDGMENT line names VERIFY commands the worker's own session never ran (over 50 recent runs: 5 flagged, each confirmed by hand).
- zcrew mod 0.5.0: the wake message, notification, band and pane show the failure cause (Thai: `โควต้า GLM หมด · รีเซ็ต 15:00`), and for a used-up quota Claude is told to tell the user. Each run's time bar uses its own `TIMEBOX` from agent-start (issue #2 A2).
- The Codex Stop hook adds a `Cause:` line for failed ZCode runs.

## 0.12.0 — 2026-11-07

Codex joins the crew as a worker (`zcrew cx`), and the Claude Code mod (0.4.0) follows those runs too.

### Added

- **`zcrew cx` — the Codex CLI as a worker.** Until now Codex could only be a commander. A worker contract can now be routed to Codex through the OpenAI Codex plugin for Claude Code (`codex@openai-codex`, its `codex-companion.mjs`; needs Node and the Codex CLI signed in).
  - `zcrew cx run CONTRACT.md [--write] [--effort E] [--background] [--allow-dirty] [--report PATH]` sends the contract to Codex; `--background` enqueues through the companion and returns at once. `--allow-dirty` exists because the gate cannot review SCOPE files that were already dirty.
  - `zcrew cx fix RUN CORRECTION.md [--effort E] [--background]` runs the correction on the same Codex thread (`.r2`, `.r3` run ids), falling back to a fresh thread with the original contract and the last report when the thread cannot be resumed.
  - `zcrew cx audit PROMPT.md [--effort E] [--report PATH]` is a read-only review, foreground.
  - `zcrew cx gate RUN [--json] [--accept "..."|--reject "..."]` is the same mechanical gate as ZCode runs; every round is a gate record with `"worker": "codex"`.
  - `zcrew cx status [DIR] [--json] [--active]` lists the repo's Codex runs and settles finished background jobs once (report file, thread id, exit); `--json` is the ASCII JSON feed the mod reads. Reports go to `<repo>/.cx/`.
- **zcrew mod 0.4.0: Codex runs.** The mod polls `zcrew cx status --json --active` for the session folder (every tick while Codex work is active, else once a minute) and shows Codex cards with a `Codex` tag on the band, pane and wake message. When a Codex run ends it runs the gate and wakes Claude, naming the report file.

### Fixed

- The Codex Stop hook now skips gate records written for Codex workers instead of waiting on them: such records used to stay "queued" forever or claim an unrelated ZCode session. A Codex commander checks its Codex workers with `zcrew cx status`.
- `<repo>/.cx/` ignores itself (`.cx/.gitignore` = `*`), so the report folder stays out of git and `zcrew gate` never counts it as the worker's changes.
- Issue #2 A1: `TIMEBOX:` is accepted anywhere in the prompt, and the effective time box is reported back.
- Issue #2 C: contract headings accept a parenthetical note such as `SCOPE (files)`, with a near-miss warning.
- Issue #2 D: `zcrew gate` no longer counts commits added after agent-start as the worker's changes; new `--base REV` flag to diff against a chosen base. Issue #2 stays open: A2 (per-run time box in the mod, new defaults) and B (UnicodeEncodeError on cp1252 consoles) are not in this release.
- A flaky Windows test in test_gate (two records sharing one mtime tick) no longer depends on mtime resolution.

### Changed

- `policy/COMMANDER.md` gains a short *Codex as a worker (optional)* section after *Parallel workers*: same contract and review rules, `zcrew cx gate` as the review gate, corrections through `zcrew cx fix`, and with the mod end the turn after a background dispatch instead of polling.

## 0.11.0 — 2026-10-13

The Claude Code mod (0.3.0) shows Claude's own usage, the worker cap and stuck runs.

### Added

- **Usage in the status line.** Context fill and the 5-hour / weekly rate-limit windows, with mini meters (`ctx ▰▰▱▱▱ 42% │ 5h ▰▱▱▱▱ 23% │ 7d ▰▰▰▱▱ 61%`), always shown, with the reset time once a window passes 80%. Read from `session.measure`, no polling. `showUsage` turns it off.
- **Queue and cap on the band.** A queued run says whether it waits for a worker slot (cap full) or for a folder another commander holds. The band and status line show the machine-wide cap from `zcrew capacity --json` (`ช่าง ●●○○○ 2/5`), and one toast/notification fires when a 1302 backoff lowers it.
- **Stalled runs.** A running run with no activity for 30 min is flagged and wakes Claude once with a STALLED note (check with `agent-observe`, cancel, restart), like the Codex Stop hook. If it moves again, its real end wakes Claude as usual.

### Changed

- The band is drawn in theme-colored segments; the pane gets a cap header, stage colors and a time bar colored by how much of the time box is used.

## 0.10.1 — 2026-10-13

agent-start answers at once again on Windows.

### Fixed

- **agent-start hung for minutes on Windows** (since 0.10.0). The gate's `git_snapshot` ran `git` with the bridge's stdin inherited; on Windows that child cannot start while the bridge's serve loop is blocked reading the same pipe, so the response only went out when the commander's next MCP message arrived (6–8 min in practice). Claude Code also sends one tool call at a time to a server, so a second parallel `agent-start` waited behind the first and the worker cap was never really exercised. The shim now runs `git` with `stdin=DEVNULL` (agent-start: ~50 ms), and a test checks that every `subprocess` call in the shim sets `stdin`.
- The gate read `OBJECTIVE: text` on one line as a missing section and warned "contract is missing". Inline section text now counts.
- Run-hook tests stubbed `threading.Thread` globally, which broke `subprocess` on Windows; they now stub only the shim's watcher thread.

## 0.10.0 — 2026-10-12

A worker cap measured from your plan, and hands-free waiting for Codex.

### Added

- **Worker cap from the plan's concurrency limit.** Z.ai publishes no concurrency number for the Coding Plan, and it moves with load; past it requests fail with `1302`. `zcrew capacity [--days N] [--json]` matches each 1302 in ZCode's `model_usage` with the number of workers that were busy at that moment, estimates the limit, and shows 1302/1305/1308 counts, busy average and peak, and how often the cap was reached. `--apply` (or `--apply --limit N [--target PCT]`) writes it to `~/.zcode-commander/config.json`.
  - The bridge shim enforces the cap machine-wide, across every commander process. Each run takes one of N exclusive `zcrew:worker-slot:*` leases in the upstream bridge's cross-process lease db. N = `concurrencyTarget`% (default 80) of `concurrencyLimit`, never above `maxWorkers`, and one lower for 10 min after a fresh 1302. Runs over the cap stay queued (`resource.waiting`) and start by themselves. A crashed bridge's slots are reclaimed. `ZCODE_COMMANDER_WORKER_SLOTS=off` disables it.
  - New config keys `concurrencyLimit` (0–50, 0 = not measured) and `concurrencyTarget` (50–100). `maxWorkers` now goes up to 10, and the per-bridge `AGENT_MCP_MAX_CONCURRENCY` default is 10. `zcrew doctor` prints the cap in force.
- **Codex Stop hook** (`zcrew codex-hook`; installed into `.codex/hooks.json` by `zcrew enable --commander codex`, removed by `disable`). It gives a Codex commander the hands-free waiting the Claude Code mod gives Claude.
  - When the commander's last message ends with `[zcrew:wait]`, the hook waits up to 45 min for the project's worker runs (worktrees included), then wakes it with what ended, including the `zcrew gate` result.
  - A run that stalled (no activity for 30 min) is reported too. Each event is reported once.
  - Any failure lets Codex stop normally. Codex asks the user to trust the hook once.
- Gate records carry `roundStartedAt`, so a correction is not mistaken for finished before its turn starts.

- zcrew mod: a run whose turn ended but whose background jobs (a dev server, a watcher) keep it open is flagged on the band, and after 90 s Claude is woken with the job ids and the `agent-control cancel-background` call to stop them. Until now such a run looked busy until its whole-run timeout.
- `zcrew gate` queues VERIFY machine-wide: one gate runs its VERIFY commands at a time, so parallel workers' test suites (browsers, builds) do not slow each other down or turn flaky. It waits at most 15 min, then runs anyway; a lock older than 2 h is taken over; `--no-queue` skips it.

### Fixed

- `zcrew stats` counted every turn after the first as a commander correction, so ZCode's own turns (a retry right after a failed turn, the time-box wrap-up interrupt) showed up as corrections and pushed first pass toward 0%. A turn that starts within 15 s of the previous one is now counted as ZCode's own: the new `FIX` column and the `corrections` / `first pass` lines count only the rest, and the corrections line notes how many turns ZCode started itself (`auto_turns` in `--json`).
- Gaps of more than 30 min between turns (an overnight break, a stalled commander) are reported on an `idle gaps` line and left out of `ZCode share` (`idle_ms` in `--json`, per task and in the summary).

### Changed

- `policy/COMMANDER.md`:
  - The worker cap and `zcrew capacity`. Independent tasks start together and the bridge queues the rest. A `zcrew:worker-slot` blocker means wait, not cancel.
  - With the Codex hook: no `agent-wait`; end the turn with `[zcrew:wait]`.
  - Do not message a running worker (it cancels the turn). A run `idle` for 30 min is stuck: observe, cancel, restart.
  - Size a task to the time box. Give steps in one contract or as separate tasks, not as correction rounds. Start a new thread past ~150k context or after 2 corrections.
- `policy/COMMANDER.md`: pick the thought level per task (`high` for mechanical work that follows an existing pattern, the configured level otherwise; when unsure, keep the configured level).

## 0.9.1 — 2026-10-11

A time box for workers, a review gate, and a Claude Code mod that watches them.

### Added

- **zcrew mod for Claude Code** (`mod/zcrew/`, install with `/plugin install zcrew --marketplace b9b4ymiN/zcrew`).
  - Hands-free waiting: while a run works, `agent-wait` is answered at once with a note telling Claude to end its turn (two quick answers per run at most, then waits block as before). The mod observes each run every 15 s over the same MCP connection, with no model call; when runs end it runs `zcrew gate <run> --json` and wakes Claude with one `[zcrew]` prompt carrying the results, plus a native notification.
  - Always in view: a band above the prompt (summary, then only the runs that need someone: gate failed, near the time box, waiting for review), a status-line count, and a sidebar pane that opens by itself in the fullscreen layout (`/zcrew` or `[details]` elsewhere). Thai by default (`language` option).
  - Thin by design: the logic stays in the `zcrew` CLI; the mod calls it and draws.
- `zcrew stats` shows `ZCode tokens` per task (from `turn_usage`, when the ZCode build records them) and the average final context.
- **Time box.** A worker run that is still going after `wrapUpSeconds` (new config key, default 1200; 0 turns it off; always at least 120 s before the run's own timeout) gets one `interrupt` asking it to stop experimenting and write its REPORT, instead of being cancelled with nothing to show. The first prompt of a thread also gets a short time-box notice (open-ended tasks: at most 3 approaches, then report). A `TIMEBOX: 40m` line in a contract overrides the default. Implemented in the bridge shim (`bridge_compat.patch_run_hooks`), so it works for Claude Code and Codex alike.
- **`zcrew gate [RUN|THREAD]`** (review gate, warn mode). At `agent-start` the shim records the worker contract (SCOPE, DO NOT, VERIFY, ACCEPTANCE CRITERIA), the git base commit and the files already modified, in `~/.zcode-commander/gate/`. `zcrew gate` then checks what a program can check: changed files against the `backticked` SCOPE and DO NOT patterns, removed tests / skip markers / deleted test files (warning), and every `backticked` VERIFY command (full output to a log file, only the failing lines printed). Acceptance criteria written as plain text are listed for the reviewer's judgment, and a failing check comes with a draft correction ("round N of `maxCorrectionRounds`"). `--accept` / `--reject` record the reviewer's verdict (accepting a failed check needs `--override "reason"`); `--self` is the same check for a worker, recording nothing.
  - `agent-start` results carry a `gate` hint (and warn when the contract lacks sections); `agent-close` warns while no verdict exists. Nothing is blocked. `gateMode: "off"` or `ZCODE_COMMANDER_RUN_HOOKS=off` disables the hooks.
- `zcrew stats` shows `workers busy` (average and peak number of tasks open at once).
- New config keys `wrapUpSeconds` and `gateMode` (validated by `zcrew config`).

### Changed

- `policy/COMMANDER.md`: `zcrew gate` is the evidence step (its VERIFY run counts as the commander's own, so the same commands are not run twice; the diff is still read for the judgment criteria) and decisions are recorded with `--accept` / `--reject`; with the zcrew mod, a `[zcrew]` note means end the turn instead of polling; contracts write SCOPE / DO NOT paths and VERIFY commands in backticks, and open-ended tasks get a stop rule.

### Fixed

- `zcrew stats` no longer counts a task that failed on its only turn as a first pass, and adds a `failed tasks` line (count and ZCode time spent on them; `failed` / `failed_work_ms` in `--json`).

## 0.9.0 — 2026-10-11

See where the time of each worker task goes.

### Added

- `zcrew stats [DIR] [--all] [--days N] [--limit N] [--json]` sums up recent worker tasks from ZCode's own `turn_usage` rows (read-only): per task the elapsed time, the time ZCode spent working, the time between turns (commander review and corrections), and the number of turns. Below the table: finished tasks, first-pass share, corrections per task, median time per task, ZCode's share of elapsed time, and tool errors. A turn is one message on the thread, so `turns - 1` is the correction count. ZCode does not record the commander's verdict, so first pass is an estimate. Sub-agent sessions are left out because their time is already inside the parent's turns.

## 0.8.0 — 2026-09-28

A dashboard you can read at a glance.

### Added

- `zcrew dashboard` shows the remaining ZCode Coding Plan quota in its status bar (5-hour window, weekly, and monthly tools/MCP), with the reset time.
  - With `ZCODE_BIGMODEL_USAGE_API_KEY` set (the same variable ZCode reads; `ZCODE_BIGMODEL_USAGE_QUOTA_URL` overrides the URL), the server asks Z.ai's quota API, caches the answer for 60 s, and labels it `[API]`. This is the dashboard's only outbound call, and it happens only when the key is set.
  - The key never reaches the browser, a response, or a log. Redirects are refused, and a URL override must be https (plain http only to loopback).
  - Without a key, or when the API fails, it shows a local estimate labelled `[est.]`: tokens and requests in the last 5 hours, and `LIMITED until HH:mm` after a rate limit.
  - New endpoint: `GET /api/quota`.
- Every activity row now has a `category` field: `read`, `edit`, `run`, `web`, `agent` or `msg`. The dashboard colors and filters by it. The field is additive, so `zcrew runs/show/watch` are unchanged.
- `tests/bench_dashboard.py` measures the dashboard endpoints so changes can be compared against `tests/bench_baseline.json`.

### Changed

- The dashboard page is redesigned as a developer console: session list on the left, a deploy-log style activity stream with category tags, filter chips, "Errors only" and "Follow running", and a status bar. Keyboard: `j/k`, `/`, `1–6`, `e`, `f`, `?`. The design is recorded in `DESIGN.md`.
- Quota in the status bar shows what is left: a colored meter per window (green, amber below 20%, red below 10%), "68% left" and a reset countdown. Clicking it opens a detail panel with the 5-hour, weekly and monthly tools windows, the source and when it was last updated. On narrow screens the status bar stays pinned to the bottom.
- The session sidebar can be hidden with the title-bar button or `b`, and the choice is remembered. Log rows are lightly tinted by activity type, and scrollbars match the dark theme.
- An unchanged poll no longer rebuilds the page. DOM mutations in the list and log dropped from about 633 per 10 s to 0.

## 0.7.0 — 2026-09-27

Live view of the crew.

### Added

- `zcrew watch [DIR] [--all] [--interval S] [--since MIN]` follows ZCode workers live in the terminal. Each worker gets a stable label (`w1`, `w2`, …), and each line is one action: file read or edited, command and its outcome, assistant message, turn end. A session's backlog is limited to `--since` minutes before it was first seen.
- `zcrew dashboard [DIR] [--all] [--port N] [--no-open]` shows the same in a local browser page: session cards and a live activity timeline.
  - It binds to `127.0.0.1` only, accepts GET only, and rejects other Host headers (DNS-rebinding guard).
  - It sends a strict CSP, `nosniff` and `no-referrer`, and no CORS headers. Untrusted text is inserted with `textContent` only.
  - Sessions outside DIR return 404 unless `--all` is given.
- `zcrew runs [DIR] [--all] [--limit N] [--json]` lists worker runs, and `zcrew show SESSION [--json]` prints one run (an id prefix is enough).
- `scripts/zcode_activity.py` is a read-only reader over ZCode's own database (`~/.zcode/cli/db/db.sqlite`, opened with `mode=ro`). The bridge is untouched.
  - It also shows runs started from the ZCode app and runs in parallel worktrees.
  - It never shows reasoning or full tool output.
  - Summaries use one batched scan: 1,899 sessions take 1.5 s instead of 6 s, and a watch poll takes about 20 ms.
  - A self-check compares the fast byte-prefix classification with real JSON parsing on recent rows. If ZCode changes its storage format, the reader switches to an exact mode and prints a one-line note instead of showing wrong numbers. A schema change gives a clear error instead of a crash.

### Changed

- The policy's *Progress visibility* section points users to `zcrew watch` / `zcrew dashboard` instead of restarting the ZCode app.
- Output piped into a command that closes early (`| head`) now exits quietly.

## 0.6.0 — 2026-09-27

Context economy, part 2.

### Added

- `zcrew context [DIR] [--session ID|PATH] [--top N] [--json] [--commander claude|codex]` reports where a commander session's context went:
  - first, peak and last context tokens (turns de-duplicated by API message id);
  - tool-output characters per tool and per MCP server;
  - hints derived from the numbers.

  It reads Claude Code transcripts (`~/.claude/projects/<slug>/*.jsonl`) or Codex rollouts (`~/.codex/sessions`, matched by `cwd`). The output contains only numbers and tool names. It is read-only.

### Changed

- The policy gains a **Context hygiene** section:
  - redirect long command output to a log file and read the verdict or tail;
  - read file ranges, not whole files, and locate with codegraph or grep first;
  - delegate broad exploration to a subagent;
  - review with `git diff --stat` then per-file diffs;
  - ask workers for short reports;
  - summarize after large investigations.

  The evidence rules are unchanged.

## 0.5.0 — 2026-09-27

> Validation update (after release): the Codex review → same-thread correction loop has now been validated live, with 3 `agent-wait` calls instead of the earlier 18. See SPEC §27.2.

**Codex can act as commander**, alone or alongside Claude Code. ZCode is always the worker.

### Added

- `zcrew enable --commander claude|codex|both` (default `claude`, unchanged behaviour).
  - Codex gets the commander policy inlined into `AGENTS.override.md`, inside a marked block that carries the policy sha256.
  - Codex prefers `AGENTS.override.md` to `AGENTS.md` in the same folder, and ZCode reads only `AGENTS.md`, so the roles never mix.
- `zcrew status` reports Claude/Codex activation. It flags a stale Codex policy copy, and re-running `enable` refreshes it in place.
- `zcrew disable [--commander X]` restores files byte for byte.
- `scripts/codex_config.py` sets `startup_timeout_sec = 60`, `tool_timeout_sec = 180` and `default_tools_approval_mode = "approve"` for `zcode_executor` in `~/.codex/config.toml`. It backs the file up first and validates the result with tomllib.
- The installer, `get.ps1` and `zcrew update` register the MCP server in Claude Code and/or Codex (`-Commander` / `ZCREW_COMMANDER`: `auto|claude|codex|both`). `uninstall` removes it from both.
- doctor checks the Claude and Codex registrations:
  - `[INFO]` when a CLI is not installed;
  - `[WARN]` when a CLI is installed but not registered, or when its timeout is too low;
  - `[FAIL]` when a registration is broken, or when no commander is registered.

- **Compact bridge output.** `bridge_compat.py` trims repeated boilerplate from `agent-start/wait/observe/control/close/recover` run snapshots before they reach the commander. It drops timestamps, resource paths, `permissionPolicy`, `native`, and zero or empty fields. It keeps `runId`/`status`/`revision`/`threadId`/`result`, error fields, `sessionTokens`, and `resourceLease` when a run is queued. Replayed on a real session, `agent-wait` output shrinks by 70% (77% for non-terminal waits); no result text or required field is lost. Set `ZCODE_COMMANDER_COMPACT=off` to disable it.
- **Economical waiting.** The policy waits with `afterRevision: 999999999`, which gives one `agent-wait` per 60 s instead of one per streaming event. Measured: a single call covered a 70-revision run.

### Changed

- Policy v3 is commander-neutral. It tells Codex to read `CLAUDE.md` and `AGENTS.md` itself, and notes that the bridge's cross-process leases serialize workers from two commanders in the same folder.
- At least one of Claude Code or Codex is now required, instead of Claude Code specifically.

## 0.4.0 — 2026-09-26

### Added

- Project instruction templates in `templates/`:
  - `CLAUDE.md` is for the commander. It covers architecture, boundaries and VERIFY commands, plus the zcrew block.
  - `AGENTS.md` is for the ZCode workers. It covers the worker rules and the report format, and ZCode loads it automatically from the working directory and its parents.
- `zcrew enable --with-templates` creates the missing files from those templates and never overwrites existing ones.
  - `disable` deletes a template file only if it is unedited, which it checks with a sha256 stored in a sidecar file.
  - `status` shows the template state.
- The installer copies the templates to `~/.zcode-commander/templates`.

### Changed

- The policy tells Claude to keep contracts task-specific when the project has an `AGENTS.md`. It also says to take VERIFY commands from the project `CLAUDE.md`, and to commit `AGENTS.md` before starting parallel worktrees.

## 0.3.0 — 2026-09-26

Public release as **zcrew**.

### Added

- `get.ps1`: installs everything with one command (`irm https://raw.githubusercontent.com/b9b4ymiN/zcrew/main/get.ps1 | iex`).
  - Checks the prerequisites and lists anything missing.
  - Clones the repo into `~/.zcrew/src`.
  - Bootstraps the ZCode CLI config automatically when `model.main` is missing.
  - Adds the `zcrew` command to the user PATH, preserving the registry value type and any `%VAR%` entries.
- `zcrew` CLI (`scripts/zcrew.py`) with the commands `enable`, `disable`, `status`, `config`, `doctor`, `update`, `uninstall` and `version`.
- `install.ps1` / `uninstall.ps1`: new `-SkipMcpRegistration` switch; `install.ps1` also gains `-SkipDoctor`.
- Apache-2.0 `LICENSE`.
- An English README written for the public repo; the Thai guide moved to `docs/README.th.md`.

### Changed

- The policy no longer assumes a personal knowledge MCP; `brain` is used only when one is available.
- The doctor's CLI-config hint now points to `zcrew update`.
- Internal names are unchanged for compatibility: the MCP server `zcode_executor`, `~/.zcode-commander`, and the policy path.

## 0.2.0 — 2026-09-26

First release validated end-to-end on the target Windows workstation (ZCode 3.14.0). See `SPEC-RFD.md` §26 for evidence.

### Added

- `scripts/bridge_compat.py`: a shim that runs the upstream bridge unchanged and fixes ZCode 3.14 compatibility:
  - disables `runtimeModel`;
  - pushes the account-provider snapshot;
  - answers provider runtime-header requests;
  - derives `options.reasoningLevel` from `thoughtLevel`.

  The account-provider logic is ported from `william0wang/zcode-acp` (Apache-2.0); see `NOTICE`.
- `scripts/commander.py`:
  - `enable` / `disable` / `status`: per-project activation through a marked import block in `<project>/CLAUDE.md`, with byte-exact removal;
  - `config`: prints the effective model/limits config and validates it.
- `config/default-config.json`. The installer seeds `~/.zcode-commander/config.json` once and never overwrites it.
- doctor additions:
  - ZCode version pin (`3.14.0` tested; other versions give a non-fatal `[WARN]`);
  - an app-server smoke test that makes no model call;
  - a check that `model.main` is set in the CLI config;
  - a list of desktop providers (secrets redacted);
  - a structured bridge probe;
  - a commander config check.
- Unit tests (`tests/`, stdlib `unittest`, 119 tests).
- `NOTICE` with third-party attribution.

### Changed

- **Policy v2 (`policy/COMMANDER.md`):**
  - Per-project only.
  - The flow is brief (plain-language questions, brain first) → 200–300 word plan with phases, tasks and DoD → user approval gate → autonomous ZCode delegate/review/same-thread-correction loop → per-task report.
  - Adds config-driven model/limits, a worktree swarm of up to 5 workers with merge-back and re-verify, progress one-liners, and a pointer to the ZCode app history.
- **Installer:**
  - pins the bridge commit (`-BridgeRef`) and checks exit codes;
  - is compatible with Windows PowerShell 5.1;
  - no longer edits the user-global `~/.claude/CLAUDE.md`;
  - copies the shim and `commander.py`.
- **Launcher:**
  - sets `ZCODE_APP_PATH`, `ZCODE_BUILTIN_PROVIDER_CONFIG_FILE` and `ZCODE_PERSONAL_PROVIDER_CONFIG_FILE`;
  - discovers ZCode under `Program Files`/`ProgramW6432`;
  - defaults to 5 concurrent workers;
  - starts the bridge through the compat shim.
- **Uninstall** removes the legacy global import line only if it is present, and never rewrites the global `CLAUDE.md` otherwise.

### Known limitations

- Windows only. Validated on ZCode 3.14.0 and on the individual GLM Coding Plan only.
- ZCode runs cannot be watched live inside the ZCode app. Their history appears in the app after a restart.
- Worktree sessions may not appear in the app's task list.
- A new session in an enabled project following the v2 policy by itself has not been validated yet.

## 0.1.1 — 2026-09-26

Documentation baseline release.

### Added

- `SPEC-RFD.md` documenting the origin, goals, architecture, responsibility split, acceptance model, prior art, Windows constraints, validation criteria, phased roadmap, and design decisions.
- `CHANGELOG.md` to preserve version-level decisions and changes.

### Changed

- Updated `README.md` to point to the SPEC/RFD as the design baseline.
- Updated `manifest.json` version to `0.1.1`.

### Implementation behavior

- No intended runtime behavior change from `0.1.0`.
- The next milestone remains real Windows end-to-end validation.

## 0.1.0 — 2026-09-26

Initial prototype.

### Added

- Windows-aware ZCode bridge launcher.
- Claude Commander policy.
- Installer, diagnostics, and uninstall utilities.
- Worker Contract example.
- `coder-mcp-bridge` reuse as the MCP control plane.
- Initial research notes.
