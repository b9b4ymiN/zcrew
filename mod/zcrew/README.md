# zcrew mod for Claude Code

Watches the ZCode worker runs your commander starts, so Claude does not have to.

- **Hands-free waiting.** While a run works, `agent-wait` is answered at once with a note telling Claude to end its turn. The mod checks each run every 15 s through the same MCP connection (`agent-observe`, no model call). When runs end it runs `zcrew gate <run> --json`, then wakes Claude with one `[zcrew]` message carrying the results. You can talk to Claude while workers run.
- **Codex runs.** Runs dispatched with `zcrew cx` (the Codex CLI as a worker) get cards tagged `Codex` on the band, pane and wake message. The mod polls `zcrew cx status --json --active` for the session folder — every tick while Codex work is active, else once a minute — and when a Codex run ends it runs the gate and wakes Claude, naming the report file.
- **Always in view, no commands.** A band above the prompt shows what matters (working / to review / failed / near the time box), each count and row in its own color (running in the `claude` color, attention red, near-box amber, details dimmed). A status-line entry keeps the count, and in the fullscreen layout a sidebar pane opens by itself with one card per run, its time bar going green → amber → red as the box fills (each run's own `TIMEBOX`). A failed run shows why (GLM quota used up and when it resets, 1302, z.ai error, app-server died, run lost after a bridge restart). Outside fullscreen, press `[details]` on the band or type `/zcrew`.
- **Runs waiting for your verdict don't hang.** A finished run stays on the board until Claude records `zcrew gate RUN --accept/--reject` or calls agent-close. Every round of a thread writes into one gate record (the file named after the thread's first run), and a card takes only its own round's verdict from it: a reject of round 1 does not settle round 2. A run closed with agent-close shows `ปิดแล้ว` (`closed`) in a dim colour and is not counted as accepted. The card shows how long it has waited; after 15 minutes the mod reminds Claude about the runs that are due, in one prompt, at most twice per run and never for a stale card; after 2 hours it says the run is stale. `[ให้ Claude ตรวจ]` sends the reminder for that run now, and `[ปิดการ์ด]` on a stale card takes it off the board (the gate record and the worker thread stay).
- **Idle pane.** With no worker running, the pane shows the last 24 hours for the session folder (done, first pass, failed, from `zcrew stats --days 1 --json`, at most every 5 minutes) and the three newest finished tasks with how they ended.
- **Sci-fi HUD status line.** The 5-hour window comes first, then 7D, context and the crew: `◢ 5H 29% ▰▰▰▱▱▱▱▱▱▱ T-02:41 · burn 6%/h → ถึงรีเซ็ต ~45% │ 7D 79% │ CTX 15% │ ▶ 1 ทำอยู่  DoD 3/4`. `T-` counts down to the window's reset; the burn rate comes from the mod's own readings of the window over the last 30 minutes (none until it has a few minutes of them). When the burn says the window will run out before it resets, the line turns into a warning: `⚠ 5H 91% … → ชน ≈14:20 · ชนลิมิตก่อนรีเซ็ต · หยุดส่งงานใหม่`. `showUsage` turns the usage part off.
- **HUD pane.** In the pane, the 5-hour percent in block digits beside RESET and BURN, a 48-segment ring (two rows of 24), 7D and CTX meters, then the crew board. Each run shows its DoD from the last gate (`✓✓✓○ DoD 3/4 · 1 ?`: ✓ pass, ✗ fail, ○ inconclusive, ◇ yours to judge) — from `zcrew gate`, never from the worker's report.
- **Worker quota.** One row under the pane's header says what each worker has left, e.g. `GLM เหลือ 62% · Codex เหลือ 58% · agy หมด รีเซ็ต 12:15 (06:58)`, from `zcrew quota --json` at session start and then every 5 minutes (the command calls the providers, so not every tick). The percent is rounded down and turns amber at 20% or less; a worker that is out is red with the time it resets (the weekday in front when that is more than a day away); one the command could not read is dim (`ไม่ทราบ`, or `key ใช้ไม่ได้` / `ไม่มี key` when its key is the reason); `~` marks a number read over an hour before the rest. A narrow pane wraps it between workers. The dim time at the end is when the command read them. A failed read draws no row (never old numbers), and neither does a zcrew without the `quota` command.
- **Contract viewer.** `[คำสั่ง]` (`[orders]`) on any run opens a pane with what the commander sent that worker, like the Plan pane: OBJECTIVE, PROMISE, TYPE, SCOPE / DO NOT, each acceptance criterion with its proof and gate verdict, and the text of each round — R1 the contract, R2+ the corrections — with buttons to switch rounds. It reads `zcrew contract <run> --json` (zcrew 0.17.0+); runs started before 0.17.0 list their rounds without text.
- **Notifications** when runs end and when everything is done.
- **Forgotten background jobs.** A run whose turn ended but whose background jobs (a dev server, a watcher) keep it open is flagged, and after 90 s Claude is told which jobs to stop.
- **Queues, cap and stalls.** A run waiting because the machine's worker cap is full shows as `⏳ รอคิว (เต็มเพดาน)` (`waiting for the folder` when another commander holds the folder). While runs are active the band and status line carry the machine-wide cap as one dot per worker slot (`ช่าง ●●○○○ 2/5`; the dots turn amber while a 1302 backoff lowers the cap — one toast when the backoff starts). A run silent for 30 min is flagged STALLED and wakes Claude once to check it; if it moves again the flag lifts and its real end still wakes Claude.

## Install

```
/plugin install zcrew --marketplace b9b4ymiN/zcrew
```

Answer `y` to add the marketplace, then pick a scope. Options (`/config`): `language` (`th` / `en`), `handsFree` (on by default), `showUsage` (on by default), `python` (default `python`), `zcrewScript` (default: `ZCREW_HOME` or `~/.zcrew`, then `src/scripts/zcrew.py`), `glyphs` (`auto` by default: `safe` on Windows, where VS Code's terminal font draws some symbols as empty boxes or a wrong sign, `full` elsewhere; `ascii` for plain ASCII).

Needs zcrew 0.9.1 or newer (`zcrew gate`; the Codex-run cards need 0.12.0, `zcrew cx`; the contract viewer and DoD need 0.17.0, `zcrew contract`; the quota row needs `zcrew quota`) and the `zcode_executor` MCP server that `zcrew` installs. Logic stays in the `zcrew` CLI; the mod only calls it and draws, so turning the mod off returns to the policy's own waiting.

## Develop

```
claude plugin validate mod/zcrew
claude plugin test mod/zcrew
claude --plugin-dir mod/zcrew
```

No build step and no npm dependencies: Claude Code loads the TypeScript directly.
