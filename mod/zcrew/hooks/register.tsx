// zcrew mod: watches ZCode worker runs so the model does not have to.
//
// - agent-start: remember the run (title from the contract's OBJECTIVE, its
//   own time box from gate.timebox).
// - agent-wait: answered at once while the run works, with a note telling
//   Claude to end its turn (hands-free); a few quick answers per run at most.
// - every 15 s: agent-observe each live run through the same MCP connection,
//   no model call. A failed/timed_out snapshot carries its `failure` (cause +
//   advice) into the wake message, the notification and the pane; an observe
//   error fails a run at once only when the bridge no longer knows it
//   (run_lost), else after three errors in a row. When runs end: `zcrew gate
//   <run> --json`, then one prompt wakes Claude with the results, plus a native
//   notification. A run silent for 30 min is STALLED and wakes Claude once
//   without the gate; while runs are active one `zcrew capacity --json` per
//   tick draws the machine-wide cap (ช่าง 2/5) and toasts once when a 1302
//   backoff starts.
// - Codex runs (`zcrew cx run|fix --background`) never cross MCP: the tick
//   polls `zcrew cx status --json --active` for them instead (at most once a
//   minute when there is no Codex work). A finished Codex run takes the same
//   gate + wake path, with its report file named in the wake message.
// - drawing: a band above the prompt and a status-line entry while there is
//   news; a sidebar pane opens by itself only in the fullscreen layout.
// - status line (sci-fi HUD, the Claude Code Pulse widget concept): the 5-hour
//   window first (percent, meter, T- countdown to reset, burn rate from the mod's
//   own readings, a ⚠ "stop new work" warning when it will hit the limit before
//   reset), then 7D and context, then the crew counts with their DoD.
// - pane: the HUD (big 5H number, 48-segment ring, 7D, CTX) over the crew board, with the
//   workers' quota in one row under the header (`zcrew quota --json` at session start, then every
//   5 minutes);
//   each run has [คำสั่ง], which opens the contract viewer pane: what was sent to
//   the worker round by round (R1 contract, R2+ corrections) and each acceptance
//   criterion's verdict from the last gate, read from `zcrew contract --json`.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { RunView, Viewer } from '../types'
import {
  DEFAULT_CONTEXT_WINDOW, HANDS_FREE_LIMIT, SERVER, TERMINAL,
  addSample, agoText, bandRows, bandVisible, bar, boxFromConfig, boxOf, capSegs, clipRow, contextCrossed, contextPercent, contextText, contractRows, crewStatusText, detailOf, dodMarks, dodText, fitPath, fitText, fiveHourOf, gateSummary, glyphModeOf, glyphSegs, glyphText, handsFreeNote, hudRows, hudStatusText, iconOf, idleRows, isStaleReview, nudgeDue, nudgeMessage,
  isActive, isStalled, levelOf, liveJobs, liveOf, liveTotals, mergeCodex, minutes, notifyText, observeError, paneSections, parseContractView, parseFailure, parseSnapshot, pickRound, queueReason, quotaOf, quotaRows, todayOf, recordIdAtStart, recordIdOf, rule, stageColor, stageOf,
  titleOf, turnOver, verdictFor, waitsForVerdict, wakeMessage, widthOf, words,
} from './model'
import type { CapView, Card, GlyphMode, Lang, PaneGroupKey, QuotaView, Seg, TodayView, UsageSample, UsageView } from './model'

const PANE = 'zcrew'
const CONTRACT_PANE = 'zcrew-contract'
const CONTRACT_TIMEOUT_MS = 10_000
const TICK_MS = 15_000
const WAKE_DEBOUNCE_MS = 20_000
const GATE_TIMEOUT_MS = 600_000
const CAP_TIMEOUT_MS = 10_000
const TODAY_TIMEOUT_MS = 10_000
const TODAY_EVERY_MS = 5 * 60_000 // the idle pane's totals: at most one `zcrew stats` per 5 minutes
const QUOTA_EVERY_MS = 5 * 60_000 // the workers' quota: at most one `zcrew quota` per 5 minutes, it calls the providers
const CX_TIMEOUT_MS = 10_000
const QUOTA_TIMEOUT_MS = 10_000
const SHOW_TIMEOUT_MS = 5_000
// Column where the live card's row values (file, command, age) start.
const LABEL_W = 8
// How long after session start, or after a feed that had runs, the Codex feed
// is polled every tick; outside these windows one poll per minute suffices.
const CX_EAGER_MS = 2 * 60_000

const runs = atom({ plugin: 'zcrew', key: 'runs' } as const, {} as Record<string, RunView>)
const viewer = atom({ plugin: 'zcrew', key: 'viewer' } as const, {} as Viewer)

type Options = { language?: string; handsFree?: boolean; showUsage?: boolean; contextWindow?: number; python?: string; zcrewScript?: string; glyphs?: string }

// Module state: rebuilt on reload (the runs themselves live in $.state).
const ctx = {
  lang: 'th' as Lang,
  handsFree: true,
  showUsage: true,
  contextWindow: DEFAULT_CONTEXT_WINDOW,
  python: 'python',
  script: '',
  boxMs: boxFromConfig([]),
  isFullscreen: false,
  paneOpenedByUs: false,
  ticking: false,
  wakeTimer: undefined as { cancel: () => void } | undefined,
  quickWaits: new Map<string, number>(),
  observeErrors: new Map<string, number>(),
  gating: new Set<string>(),
  living: new Set<string>(),
  usage: undefined as UsageView | undefined,
  samples: [] as UsageSample[], // the 5-hour window's readings, for the burn rate
  cap: undefined as CapView | undefined,
  capping: false,
  lastBackoff: undefined as boolean | undefined,
  tickCount: 0,
  codexPolling: false,
  sessionStartAt: undefined as number | undefined,
  cwd: undefined as string | undefined, // the session folder, for commands that take a DIR
  lastCodexFeedAt: undefined as number | undefined, // the last feed that listed runs
  glyphOption: undefined as string | undefined,
  glyphs: 'full' as GlyphMode, // symbols the terminal can draw: set at session start (`safe` on Windows)
  today: undefined as TodayView | undefined, // the idle pane's totals, from `zcrew stats --days 1 --json`
  todayAt: 0,
  todayReading: false,
  quota: undefined as QuotaView | undefined, // the workers' quota from the last good `zcrew quota --json`; undefined draws no row
  quotaAt: 0, // the start of the last `zcrew quota`, successful or not
  quotaReading: false,
  dismissed: new Set<string>(), // cards taken off the board by [ปิดการ์ด]: never merged back from the Codex feed
}

// Every string the mod draws or sends to the person goes through here.
const gx = (text: string): string => glyphText(text, ctx.glyphs)

async function allRuns($: EngineInterface): Promise<RunView[]> {
  return Object.values(await read($, runs))
}

async function refreshChrome($: EngineInterface): Promise<void> {
  const list = await allRuns($)
  const now = await $.clock.now()
  const crew = crewStatusText(list, now, ctx.boxMs, ctx.cap, ctx.lang)
  $.ui.status(gx(ctx.showUsage ? hudStatusText(ctx.usage, ctx.samples, now, crew, ctx.lang) : crew))
}

// Every usage reading also feeds the burn rate: the mod keeps its own 5-hour samples.
async function noteUsage($: EngineInterface, usage: UsageView): Promise<void> {
  ctx.usage = usage
  const five = fiveHourOf(usage)
  if (five) ctx.samples = addSample(ctx.samples, await $.clock.now(), five.percent)
}

// [คำสั่ง] on a run: read `zcrew contract <run> --json` and open the viewer pane on its latest round.
async function openContract($: EngineInterface, run: RunView, round?: number): Promise<void> {
  await update($, viewer, () => ({ runId: run.runId, round, loading: true }))
  await $.ui.open({ id: CONTRACT_PANE, title: `contract · ${run.title}` })
  try {
    const res = await $.process.run(await zcrewArgv($, ['contract', run.runId, '--json']), {
      cwd: run.cwd, timeoutMs: CONTRACT_TIMEOUT_MS,
    })
    if (res.exitCode !== 0 || !parseContractView(res.stdout)) {
      await update($, viewer, v => ({ ...v, loading: false, error: (res.stderr || res.stdout || '').trim().slice(0, 200) }))
      return
    }
    await update($, viewer, v => ({ ...v, loading: false, error: undefined, json: res.stdout }))
  } catch {
    await update($, viewer, v => ({ ...v, loading: false, error: 'zcrew contract did not answer' }))
  }
}

async function showRound($: EngineInterface, round: number): Promise<void> {
  await update($, viewer, v => ({ ...v, round }))
}

async function patch($: EngineInterface, runId: string, change: Partial<RunView>): Promise<void> {
  await update($, runs, current => {
    const run = current[runId]
    return run ? { ...current, [runId]: { ...run, ...change } } : current
  })
}

async function homeDir($: EngineInterface): Promise<string | undefined> {
  return (await $.env.get('USERPROFILE')) ?? (await $.env.get('HOME'))
}

async function zcrewArgv($: EngineInterface, args: string[]): Promise<string[]> {
  let script = ctx.script
  if (!script) {
    const home = (await $.env.get('ZCREW_HOME')) ?? `${(await homeDir($)) ?? '~'}/.zcrew`
    script = `${home}/src/scripts/zcrew.py`
  }
  return [ctx.python, script, ...args]
}

async function loadBox($: EngineInterface, cwd: string | undefined): Promise<void> {
  const home = await homeDir($)
  const texts: (string | undefined)[] = []
  for (const file of [cwd && `${cwd}/.claude/zcode-commander.json`, home && `${home}/.zcode-commander/config.json`]) {
    if (!file) continue
    try {
      texts.push(String(await $.fs.read(file)))
    } catch {
      // absent is fine
    }
  }
  ctx.boxMs = boxFromConfig(texts)
}

async function runGate($: EngineInterface, run: RunView): Promise<void> {
  if (ctx.gating.has(run.runId)) return
  ctx.gating.add(run.runId)
  try {
    const done = await $.process.run(await zcrewArgv($, ['gate', run.runId, '--json']), {
      cwd: run.cwd, timeoutMs: GATE_TIMEOUT_MS,
    })
    const gate = gateSummary(parseSnapshot(done.stdout))
    if (gate) await patch($, run.runId, { gate })
  } catch {
    // no gate (zcrew missing, no record, timed out): the wake message says so
  } finally {
    ctx.gating.delete(run.runId)
  }
}

// One `zcrew show <threadId> --json --last 20` per run at a time: the live
// card's current file, last command and totals. zcrew missing or slow just
// leaves the card without those rows; the tick never waits on it.
async function readLive($: EngineInterface, run: RunView): Promise<void> {
  if (!run.threadId || ctx.living.has(run.runId)) return
  ctx.living.add(run.runId)
  try {
    const res = await $.process.run(await zcrewArgv($, ['show', run.threadId, '--json', '--last', '20']), {
      cwd: run.cwd, timeoutMs: SHOW_TIMEOUT_MS,
    })
    if (res.exitCode !== 0) return
    const live = liveOf(res.stdout, await $.clock.now())
    if (live) {
      await patch($, run.runId, { live })
      warnContext($, run, live.context)
    }
  } catch {
    // no feed this tick: the card keeps its rows from the last good one
  } finally {
    ctx.living.delete(run.runId)
  }
}

// One toast per worker as its context passes CONTEXT_WARN_PERCENT: `run.live` still holds the last reading.
function warnContext($: EngineInterface, run: RunView, tokens: number | undefined): void {
  if (!contextCrossed(contextPercent(run.live?.context, ctx.contextWindow), contextPercent(tokens, ctx.contextWindow))) return
  const percent = contextPercent(tokens, ctx.contextWindow)
  const k = (n: number) => `${Math.round(n / 1000)}k`
  const text = ctx.lang === 'th'
    ? `zcrew: ${run.title} — context ${percent}% (${k(tokens ?? 0)} จาก ${k(ctx.contextWindow)}) ควรเปิด thread ใหม่`
    : `zcrew: ${run.title} — context ${percent}% (${k(tokens ?? 0)} of ${k(ctx.contextWindow)}). Consider a fresh thread.`
  try { $.ui.toast(gx(text)) } catch { /* no toast surface */ }
}

async function wake($: EngineInterface): Promise<void> {
  ctx.wakeTimer = undefined
  const list = await allRuns($)
  const now = await $.clock.now()
  const ready = list.filter(r => turnOver(r, now) && !r.woke && !ctx.gating.has(r.runId))
  if (ready.length === 0) return
  for (const run of ready) await patch($, run.runId, { woke: true })
  if (ctx.handsFree) {
    try {
      await $.prompt.submit({ text: wakeMessage(ready, now) })
    } catch {
      // another plugin refused the prompt: the band and the notification still tell the person
    }
  }
  try {
    await $.ui.notify(gx(notifyText(ready, ctx.lang)), { title: 'zcrew' })
  } catch {
    // notifications turned off
  }
  if (!list.some(isActive)) $.ui.toast(gx(`zcrew: ${words(ctx.lang).allDone} ${list.length} ${words(ctx.lang).tasks}`))
}

async function observe($: EngineInterface, runId: string): Promise<Record<string, unknown> | undefined> {
  try {
    const res = await $.mcp.call(SERVER, 'agent-observe', { runId, refresh: false, maxEvents: 0, resultChars: 0 })
    const block = res.content.find(c => c.type === 'text') as { text?: string } | undefined
    if (res.isError) {
      const seen = (ctx.observeErrors.get(runId) ?? 0) + 1
      ctx.observeErrors.set(runId, seen)
      const verdict = observeError(String(block?.text ?? ''), seen)
      return verdict.failed ? { status: 'failed', failure: verdict.failure } : undefined
    }
    ctx.observeErrors.delete(runId) // one good observe clears the error count
    return parseSnapshot(res.structuredContent) ?? parseSnapshot(block?.text)
  } catch {
    return undefined // bridge busy or restarting: try again next tick
  }
}

// The record the thread shares (`<recordId>.json`), read for one run's own round: `zcrew gate --accept/--reject`
// appends to it, and every round of a thread is in the same file.
async function readVerdict($: EngineInterface, recordId: string, runId: string): Promise<string | undefined> {
  const home = await homeDir($)
  if (!home) return undefined
  try {
    return verdictFor(parseSnapshot(String(await $.fs.read(`${home}/.zcode-commander/gate/${recordId}.json`))), runId)
  } catch {
    return undefined
  }
}

async function scheduleWake($: EngineInterface, run: RunView, gate = true): Promise<void> {
  ctx.todayAt = 0 // a run ended: the idle totals are out of date
  if (gate) await runGate($, run)
  ctx.wakeTimer?.cancel()
  ctx.wakeTimer = $.clock.after(WAKE_DEBOUNCE_MS, () => void wake($))
}

// Finished runs that still wait for Claude's verdict get a reminder (all of them in one prompt) every
// REVIEW_NUDGE_MS, at most REVIEW_NUDGES times each; never while a wake is pending. Never throws.
async function nudge($: EngineInterface, now: number): Promise<void> {
  if (ctx.wakeTimer) return
  const list = await allRuns($)
  const due = nudgeDue(list, now, ctx.boxMs)
  if (due.length === 0) return
  const waiting = list.filter(r => waitsForVerdict(r, now, ctx.boxMs))
  for (const run of due) await patch($, run.runId, { nudges: (run.nudges ?? 0) + 1, nudgedAt: now })
  if (ctx.handsFree) {
    // only the runs that are due, so no run is prompted more than REVIEW_NUDGES times; the rest as a count
    try { await $.prompt.submit({ text: nudgeMessage(due, now, waiting.length - due.length) }) } catch { /* another plugin refused the prompt */ }
  }
  const text = ctx.lang === 'th' ? `zcrew: ${waiting.length} งานรอ Claude ตัดสิน` : `zcrew: ${waiting.length} run(s) waiting for Claude's decision`
  try { await $.ui.notify(gx(text), { title: 'zcrew' }) } catch { /* notifications off */ }
}

// [ให้ Claude ตรวจ] on a waiting card: the same reminder, for this run, now.
async function reviewNow($: EngineInterface, run: RunView): Promise<void> {
  const now = await $.clock.now()
  await patch($, run.runId, { nudgedAt: now })
  try { await $.prompt.submit({ text: nudgeMessage([run], now) }) } catch { /* another plugin refused the prompt */ }
}

// [ปิดการ์ด] on a stale card: off the board only; the gate record and the worker thread stay as they are.
// A Codex run stays in the `cx status --active` feed until it has a verdict, so the poll skips dismissed ids.
async function dismiss($: EngineInterface, runId: string): Promise<void> {
  ctx.dismissed.add(runId)
  await update($, runs, current => {
    if (!current[runId]) return current
    const rest = { ...current }
    delete rest[runId]
    return rest
  })
  await refreshChrome($)
}

// The idle pane's totals: one `zcrew stats --days 1 --json` for the session folder at a time,
// at most every TODAY_EVERY_MS (sooner once a run ends: todayAt is reset). Never throws.
async function readToday($: EngineInterface, now: number): Promise<void> {
  if (ctx.todayReading || now - ctx.todayAt < TODAY_EVERY_MS) return
  ctx.todayReading = true
  try {
    const args = ['stats', '--days', '1', '--json', '--limit', '3']
    const res = await $.process.run(await zcrewArgv($, ctx.cwd ? [...args, ctx.cwd] : [...args, '--all']), { timeoutMs: TODAY_TIMEOUT_MS })
    ctx.today = todayOf(res.stdout)
  } catch {
    ctx.today = undefined // zcrew missing or no ZCode db: the pane says there are no stats yet
  } finally {
    ctx.todayAt = now
    ctx.todayReading = false
  }
}

// One `zcrew capacity --json` at a time: the machine-wide cap for the band,
// and one toast + notification when a 1302 backoff starts. Never throws.
async function readCap($: EngineInterface): Promise<void> {
  if (ctx.capping) return
  ctx.capping = true
  try {
    const res = await $.process.run(await zcrewArgv($, ['capacity', '--json']), { timeoutMs: CAP_TIMEOUT_MS })
    const data = parseSnapshot(res.stdout)
    const cap = parseSnapshot(data?.cap)
    const used = data?.slots_in_use
    if (typeof cap?.cap !== 'number' || typeof used !== 'number') {
      ctx.cap = undefined
      return
    }
    ctx.cap = { used, cap: cap.cap, configured: typeof cap.configured === 'number' ? cap.configured : cap.cap, backoff: cap.backoff === true }
    if (ctx.cap.backoff && ctx.lastBackoff !== true) {
      const text = ctx.lang === 'th'
        ? `zcrew: เจอ 1302 — ลดเพดานเหลือ ${ctx.cap.cap} ชั่วคราว 10 นาที`
        : `zcrew: 1302 — cap lowered to ${ctx.cap.cap} for 10 min`
      try { $.ui.toast(gx(text)) } catch { /* no toast surface */ }
      try { await $.ui.notify(gx(text), { title: 'zcrew' }) } catch { /* notifications off */ }
    }
    ctx.lastBackoff = ctx.cap.backoff
  } catch {
    ctx.cap = undefined // zcrew missing, slow, or bad JSON: draw without the cap
  } finally {
    ctx.capping = false
  }
}

// One `zcrew quota --json` at a time, at most one per QUOTA_EVERY_MS (it reads the providers): the
// workers' quota for the pane's row, as readCap keeps the cap. A non-zero exit (a zcrew without
// the command), a throw or bad JSON is no data: a row that was there goes, so no old numbers
// stay. Never throws, and nothing waits on it — not even its own end.
async function readQuota($: EngineInterface, now: number): Promise<void> {
  if (ctx.quotaReading || now - ctx.quotaAt < QUOTA_EVERY_MS) return
  ctx.quotaReading = true
  let quota: QuotaView | undefined
  try {
    const res = await $.process.run(await zcrewArgv($, ['quota', '--json']), { timeoutMs: QUOTA_TIMEOUT_MS })
    quota = res.exitCode === 0 ? quotaOf(res.stdout) : undefined
  } catch {
    quota = undefined // zcrew missing, slow, or it threw: no data
  }
  ctx.quota = quota
  ctx.quotaAt = now // counted from when the read began: a slow one does not make the next due at once
  ctx.quotaReading = false
  try {
    await refreshChrome($) // the row is module state like the cap: the surfaces are told to draw again
  } catch {
    // the session ended while the command ran: nothing is left to draw
  }
}

// The Codex feed is cheap but not free: every tick while it may have news (an
// active Codex card, the first minutes of the session, or right after a feed
// that listed runs), otherwise one poll per minute.
function codexDue(list: RunView[], now: number): boolean {
  if (list.some(r => r.worker === 'codex' && isActive(r))) return true
  if (ctx.sessionStartAt !== undefined && now - ctx.sessionStartAt < CX_EAGER_MS) return true
  if (ctx.lastCodexFeedAt !== undefined && now - ctx.lastCodexFeedAt < CX_EAGER_MS) return true
  return ctx.tickCount % 4 === 0
}

// One `zcrew cx status --json --active` at a time, in the session folder when
// the mod knows it: the only view of Codex runs, which no MCP call reveals. A
// non-zero exit or unparsable output is no data: the cards keep their state
// and nothing throws.
async function pollCodex($: EngineInterface, now: number): Promise<void> {
  if (ctx.codexPolling) return
  ctx.codexPolling = true
  try {
    const args = ctx.cwd ? ['cx', 'status', ctx.cwd, '--json', '--active'] : ['cx', 'status', '--json', '--active']
    const res = await $.process.run(await zcrewArgv($, args), { timeoutMs: CX_TIMEOUT_MS })
    if (res.exitCode !== 0) return
    const feed = parseSnapshot(res.stdout)
    if (feed === undefined) return
    if (Array.isArray(feed.runs) && feed.runs.length > 0) ctx.lastCodexFeedAt = now
    let fresh: string[] = []
    let ended: string[] = []
    await update($, runs, current => {
      const merged = mergeCodex(current, feed, now)
      for (const id of ctx.dismissed) if (current[id] === undefined) delete merged[id]
      fresh = Object.keys(merged).filter(id => merged[id].worker === 'codex' && current[id] === undefined)
      ended = Object.keys(merged).filter(id => merged[id].worker === 'codex' && TERMINAL.has(merged[id].status)
        && (current[id] === undefined || !TERMINAL.has(current[id].status)))
      return merged
    })
    if (fresh.length > 0 && ctx.isFullscreen && !ctx.paneOpenedByUs) {
      const opened = await $.ui.open({ id: PANE, title: 'zcrew' }) // the same way a ZCode start opens it
      ctx.paneOpenedByUs = opened.isPlaced
    }
    const list = await read($, runs)
    for (const id of ended) {
      const run = list[id]
      if (run && !run.woke) void scheduleWake($, run) // gate + wake, as for a ZCode run that ends
    }
  } catch {
    // zcrew missing, slow, or the feed failed: keep the cards, try next tick
  } finally {
    ctx.codexPolling = false
  }
}

async function tick($: EngineInterface): Promise<void> {
  if (ctx.ticking) return
  ctx.ticking = true
  try {
    const now = await $.clock.now()
    ctx.tickCount += 1
    for (const run of await allRuns($)) {
      if (!isActive(run) || run.worker === 'codex') continue // Codex cards live on the feed, not on agent-observe
      const snap = await observe($, run.runId)
      if (!snap) continue
      const status = String(snap.status ?? run.status)
      const change: Partial<RunView> = {
        status,
        tools: Array.isArray(snap.activeTools) ? snap.activeTools.map(String) : [],
        phase: snap.phase ? String(snap.phase) : undefined,
        queue: queueReason(snap),
      }
      const failure = parseFailure(snap)
      if (failure) change.failure = failure
      const revision = typeof snap.revision === 'number' ? snap.revision : undefined
      if (revision !== undefined && revision !== run.lastRevision) {
        change.lastRevision = revision
        change.lastChangeAt = now
        // it moved again: no longer stalled, and its real end must wake Claude again
        if (run.stalled) Object.assign(change, { stalled: false, woke: false, endedAt: undefined })
      }
      if (status === 'running' && !run.runningSince) change.runningSince = now
      if (snap.threadId && !run.threadId) change.threadId = String(snap.threadId)
      if (TERMINAL.has(status)) change.endedAt = now
      if (status === 'background') {
        change.background = liveJobs(snap.backgroundTasks)
        if (!run.backgroundSince) change.backgroundSince = now
      }
      await patch($, run.runId, change)
      const next = { ...run, ...change }
      if (!TERMINAL.has(status) && next.threadId) void readLive($, next)
      if (TERMINAL.has(status) || (turnOver(next, now) && !run.woke && !run.endedAt)) {
        if (!TERMINAL.has(status)) await patch($, run.runId, { endedAt: now })
        void scheduleWake($, { ...next, endedAt: next.endedAt ?? now })
        continue
      }
      if (!next.stalled && isStalled(next, now)) {
        await patch($, run.runId, { stalled: true, endedAt: now })
        void scheduleWake($, { ...next, stalled: true, endedAt: now }, false)
      }
    }
    if (codexDue(await allRuns($), now)) await pollCodex($, now)
    const board = await allRuns($)
    for (const run of board) {
      // An accept can still follow a close. A Codex run decided between two polls leaves the feed before
      // the mod saw its end, so its record is read while the card still says running.
      if ((isActive(run) && run.worker !== 'codex') || (run.verdict && run.verdict !== 'closed')) continue
      // recorded by `zcrew gate --accept/--reject` (agent-close writes `closed`): every round of a thread reads
      // the thread's one record, and only its own round's verdict settles it
      const verdict = await readVerdict($, recordIdOf(run, board), run.runId)
      if (verdict && verdict !== run.verdict) await patch($, run.runId, { verdict, ...(isActive(run) ? { status: 'completed', endedAt: now } : {}) })
    }
    await nudge($, now)
    if ((await allRuns($)).some(isActive)) await readCap($)
    else await readToday($, now)
    void readQuota($, now) // not awaited: a slow provider never holds the tick (and its observes) up
    await refreshChrome($)
    const list = await allRuns($)
    if (ctx.paneOpenedByUs && list.length > 0 && !bandVisible(list, now)) {
      ctx.paneOpenedByUs = false
      await $.ui.close({ id: PANE })
    }
  } finally {
    ctx.ticking = false
  }
}

/** The run's own time box from its agent-start snapshot (`gate.timebox.seconds`), in ms. */
function timeboxMs(snap: Record<string, unknown>): number | undefined {
  const seconds = parseSnapshot(parseSnapshot(snap.gate)?.timebox)?.seconds
  return typeof seconds === 'number' && seconds > 0 ? seconds * 1000 : undefined
}

async function rememberStart($: EngineInterface, args: Record<string, unknown>, snap: Record<string, unknown>): Promise<string> {
  const runId = String(snap.runId)
  const now = await $.clock.now()
  const thread = args.threadId ? String(args.threadId) : undefined
  await update($, runs, current => {
    const board = Object.values(current)
    const earlier = thread ? board.find(r => r.threadId === thread) : undefined
    const run: Card = {
      runId,
      threadId: thread ?? (snap.threadId ? String(snap.threadId) : undefined),
      title: earlier?.title ?? titleOf(args.prompt),
      cwd: args.cwd ? String(args.cwd) : earlier?.cwd,
      status: String(snap.status ?? 'queued'),
      tools: [],
      startedAt: now,
      round: earlier ? earlier.round + 1 : 0,
      // every round shares the thread's gate record: the bridge names it, else the card it replaces hands it down
      recordId: recordIdAtStart(snap, earlier, board),
    }
    const boxMs = timeboxMs(snap) // each run's box comes from its own start, never the base's
    if (boxMs !== undefined) run.boxMs = boxMs
    const rest = { ...current }
    if (earlier) delete rest[earlier.runId] // a correction replaces its thread's card
    return { ...rest, [runId]: run }
  })
  if (ctx.isFullscreen && !ctx.paneOpenedByUs) {
    const opened = await $.ui.open({ id: PANE, title: 'zcrew' })
    ctx.paneOpenedByUs = opened.isPlaced
  }
  await refreshChrome($)
  return runId
}

async function markClosed($: EngineInterface, runId: string): Promise<void> {
  const board = await allRuns($)
  const card = board.find(r => r.runId === runId)
  if (!card) return
  // Claude often accepts and closes in one go, before a tick has read the accept
  const verdict = await readVerdict($, recordIdOf(card, board), runId) ?? 'closed'
  await update($, runs, current => {
    const run = current[runId]
    return run && !run.verdict ? { ...current, [runId]: { ...run, verdict } } : current
  })
  await refreshChrome($)
}

export const register: Register = (on, options) => {
  const opts = (options ?? {}) as Options
  ctx.lang = opts.language === 'en' ? 'en' : 'th'
  ctx.handsFree = opts.handsFree !== false
  ctx.showUsage = opts.showUsage !== false
  ctx.contextWindow = typeof opts.contextWindow === 'number' && opts.contextWindow > 0 ? opts.contextWindow : DEFAULT_CONTEXT_WINDOW
  ctx.python = opts.python?.trim() || 'python'
  ctx.script = opts.zcrewScript?.trim() || ''
  ctx.glyphOption = opts.glyphs

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    ctx.sessionStartAt = await $.clock.now()
    ctx.cwd = e.cwd ? String(e.cwd) : undefined
    ctx.glyphs = glyphModeOf(ctx.glyphOption, (await $.env.get('OS')) === 'Windows_NT')
    await loadBox($, e.cwd)
    await $.command.register({ name: 'zcrew', description: 'Show the ZCode worker runs zcrew is watching' })
    $.clock.every(TICK_MS, () => void tick($))
    void readQuota($, ctx.sessionStartAt) // the workers' quota for the pane: now, then from the tick every QUOTA_EVERY_MS
    try {
      const usage = await $.session.usage()
      await noteUsage($, { context: usage.context, rateLimits: usage.rateLimits })
    } catch {
      // nothing measured yet: session.measure will bring it
    }
    await refreshChrome($)
    return started
  })

  on('session.measure', async ($, e, next) => {
    try {
      await noteUsage($, { context: e.context, rateLimits: e.rateLimits })
      await refreshChrome($)
    } finally {
      return next(e) // the measurement passes through even if painting fails
    }
  })

  on('command.run', { command: 'zcrew' }, async $ => {
    await $.ui.open({ id: PANE, title: 'zcrew' })
    const list = await allRuns($)
    return { text: list.length ? `zcrew: ${list.length} run(s)` : words(ctx.lang).none }
  })

  on('tool.call', { tool: 'mcp__zcode_executor__agent-start' }, async ($, e, next) => {
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    const snap = parseSnapshot(ran.text)
    if (!snap?.runId) return ran
    const runId = await rememberStart($, e as unknown as Record<string, unknown>, snap)
    return ctx.handsFree ? { ...ran, context: [...(ran.context ?? []), handsFreeNote(runId)] } : ran
  }).catch(($, e, next) => next(e))

  on('tool.call', { tool: 'mcp__zcode_executor__agent-wait' }, async ($, e, next) => {
    const runId = String((e as unknown as Record<string, unknown>).runId ?? '')
    const known = (await read($, runs))[runId]
    const used = ctx.quickWaits.get(runId) ?? 0
    if (!ctx.handsFree || !known || !isActive(known) || used >= HANDS_FREE_LIMIT) return next(e)
    const ran = await next({ ...e, timeoutMs: 0 })
    if (ran.deny !== undefined || ran.isError) return ran
    if (TERMINAL.has(String(parseSnapshot(ran.text)?.status ?? ''))) return ran
    ctx.quickWaits.set(runId, used + 1)
    return { ...ran, context: [...(ran.context ?? []), handsFreeNote(runId)] }
  }).catch(($, e, next) => next(e))

  on('tool.call', { tool: 'mcp__zcode_executor__agent-close' }, async ($, e, next) => {
    const ran = await next(e)
    const runId = String((e as unknown as Record<string, unknown>).runId ?? '')
    if (runId && ran.deny === undefined && !ran.isError) await markClosed($, runId)
    return ran
  }).catch(($, e, next) => next(e))

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.viewport?.isFullscreen !== undefined) ctx.isFullscreen = e.viewport.isFullscreen
    const list = await allRuns($)
    const now = await $.clock.now()
    if (e.props.hasSurvey || !bandVisible(list, now)) return next(e)
    const rows = bandRows(list, now, ctx.boxMs, ctx.lang, e.props.maxRows, ctx.cap, ctx.contextWindow)
    if (rows.length === 0) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)
    return (
      <Box flexDirection="column">
        {rows.map((segs, i) => (
          <Box key={`l${i}`} flexDirection="row">
            {glyphSegs(segs, ctx.glyphs).filter(seg => seg.text.length > 0).map((seg, j) => (
              <Text key={`s${j}`} color={seg.color} bold={i === 0 || seg.bold} dimColor={seg.dim} wrap="truncate-end">{seg.text}</Text>
            ))}
            {i === 0 && !ctx.isFullscreen
              ? <Button key="open" plain label={` [${words(ctx.lang).details}]`} onPress={() => { void $.ui.open({ id: PANE, title: 'zcrew' }) }} />
              : null}
          </Box>
        ))}
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const list = await allRuns($)
    const now = await $.clock.now()
    const w = words(ctx.lang)
    const paneW = Math.max(24, e.props.bodyColumns || 40)
    const barW = Math.max(8, Math.min(20, paneW - 18))
    const padLabel = (label: string) => label + ' '.repeat(Math.max(1, LABEL_W - widthOf(label)))
    const segRow = (segs: Seg[], key: string) => (
      <Box key={key} flexDirection="row">
        {glyphSegs(segs, ctx.glyphs).map((seg, j) => <Text key={`s${j}`} color={seg.color} bold={seg.bold} dimColor={seg.dim} wrap="truncate-end">{seg.text}</Text>)}
      </Box>
    )
    const titles: Record<PaneGroupKey, string> = {
      active: w.paneWorking, attention: w.paneAttention, review: w.paneReview, done: w.paneDone,
    }
    const capList = ctx.cap ? glyphSegs(capSegs(ctx.cap, ctx.lang), ctx.glyphs).filter(seg => seg.text.length > 0) : []
    const head = 'ZCREW // HUD'
    // one column to spare: a row wider than the pane makes every Text in it wrap on its own (the cap fell apart vertically)
    const headPad = capList.length > 0 ? Math.max(1, paneW - 1 - widthOf(head) - widthOf(`${w.workers} `) - widthOf(capList.map(seg => seg.text).join(''))) : 0
    const workMs = list.reduce((sum, r) => sum + ((r.endedAt ?? now) - (r.runningSince ?? r.startedAt)), 0)
    // [คำสั่ง] / [orders]: the contract viewer for this run
    const ordersButton = (run: RunView) => (
      <Button key={`o${run.runId}`} plain label={` [${w.orders}]`} onPress={() => { void openContract($, run) }} />
    )
    const dodRow = (run: RunView) => run.gate?.dod ? (
      <Box key={`d${run.runId}`} flexDirection="row">
        <Text color="subtle">{'  '}{padLabel('DoD')}</Text>
        {glyphSegs(dodMarks(run.gate.dod), ctx.glyphs).map((seg, i) => <Text key={`m${i}`} color={seg.color}>{seg.text}</Text>)}
        <Text dimColor wrap="truncate-end"> {gx(dodText(run.gate.dod))}{gx(run.gate.verdict === 'INCONCLUSIVE' ? ' · INCONCLUSIVE' : '')}</Text>
      </Box>
    ) : null
    // the workers' quota, one row under the header: only what the last good `zcrew quota --json` said
    const quotaRow = ctx.quota ? (
      <Box key="quota" flexDirection="column" marginBottom={1}>
        {quotaRows(ctx.quota, ctx.lang, paneW - 1).map((segs, i) => segRow(clipRow(segs, paneW - 1), `q${i}`))}
      </Box>
    ) : null
    return (
      <Box flexDirection="column">
        <Box flexDirection="row" marginBottom={1}>
          <Text bold color="claude" wrap="truncate-end">{head}</Text>
          {capList.length > 0 ? (
            <>
              <Text wrap="truncate-end">{' '.repeat(headPad)}</Text>
              <Text color="subtle" wrap="truncate-end">{w.workers} </Text>
              {capList.map((seg, i) => <Text key={`c${i}`} color={seg.color} bold wrap="truncate-end">{seg.text}</Text>)}
            </>
          ) : null}
        </Box>
        {quotaRow}
        {ctx.showUsage ? (
          <Box flexDirection="column" marginBottom={1}>
            <Text color="subtle" wrap="truncate-end">{gx(rule(w.hudUsage, paneW - 1))}</Text>
            {hudRows(ctx.usage, ctx.samples, now, ctx.lang, paneW).map((segs, i) => segRow(segs, `h${i}`))}
          </Box>
        ) : null}
        {!list.some(isActive) ? (
          <Box flexDirection="column" marginBottom={1}>
            <Text color="subtle" wrap="truncate-end">{gx(rule(w.hudToday, paneW - 1))}</Text>
            {idleRows(ctx.today, now, ctx.lang, paneW - 1).map((segs, i) => segRow(segs, `t${i}`))}
          </Box>
        ) : null}
        <Text color="subtle" wrap="truncate-end">{gx(rule(w.hudCrew, paneW - 1))}</Text>
        {list.length === 0 ? <Text dimColor>{w.none}</Text> : null}
        {paneSections(list, now, ctx.boxMs).map((group, gi) => (
          <Box key={group.key} flexDirection="column" marginTop={gi > 0 ? 1 : 0}>
            <Text color="subtle">{gx(`· ${titles[group.key]}`)}</Text>
            {group.runs.map(run => {
              const stage = stageOf(run, now, ctx.boxMs)
              const title = `${run.worker === 'codex' ? 'Codex · ' : ''}${run.title}${run.round ? ` · R${run.round + 1}` : ''}`
              if (group.key !== 'active') { // one line: icon + title left, state right, then DoD and [orders]
                const state = detailOf(run, now, ctx.boxMs, ctx.lang)
                const left = gx(fitText(`${iconOf(run, now, ctx.boxMs)} ${title}`, Math.max(8, paneW - widthOf(gx(state)) - 2)))
                return (
                  <Box key={run.runId} flexDirection="column">
                    <Box flexDirection="row">
                      <Text bold color={stageColor(stage)} wrap="truncate-end">{left}</Text>
                      <Text wrap="truncate-end">{' '.repeat(Math.max(1, paneW - 1 - widthOf(left) - widthOf(gx(state))))}</Text>
                      <Text dimColor wrap="truncate-end">{gx(state)}</Text>
                    </Box>
                    {dodRow(run)}
                    <Box flexDirection="row">
                      {ordersButton(run)}
                      {waitsForVerdict(run, now, ctx.boxMs)
                        ? <Button key={`n${run.runId}`} plain label={` [${w.reviewNow}]`} onPress={() => { void reviewNow($, run) }} />
                        : null}
                      {isStaleReview(run, now, ctx.boxMs)
                        ? <Button key={`x${run.runId}`} plain label={` [${w.dismiss}]`} onPress={() => { void dismiss($, run.runId) }} />
                        : null}
                    </Box>
                  </Box>
                )
              }
              const since = run.runningSince ?? run.startedAt
              const boxMs = boxOf(run, ctx.boxMs)
              const fill = Math.min(1, (now - since) / boxMs)
              const live = run.live
              const hasLiveRow = live !== undefined && (live.editing !== undefined || live.command !== undefined || live.lastAt !== undefined)
              const command = live?.command
              return (
                <Box key={run.runId} flexDirection="column" marginBottom={1}>
                  <Text bold wrap="truncate-end" color={stageColor(stage)}>{gx(`${iconOf(run, now, ctx.boxMs)} ${title}`)}</Text>
                  {stage === 'running' || stage === 'near' ? (
                    <Text color={levelOf(fill * 100)} wrap="truncate-end">{gx(`  ${bar(fill, barW)} ${Math.round(fill * 100)}% · ⏱ ${minutes(now - since)}/${minutes(boxMs)} ${ctx.lang === 'th' ? w.min : 'min'}`)}</Text>
                  ) : null}
                  {live?.context !== undefined ? (
                    <Text color={levelOf(contextPercent(live.context, ctx.contextWindow) ?? 0)} wrap="truncate-end">{gx(`  ${padLabel(`◧ ${w.paneContext}`)}${contextText(live.context, ctx.contextWindow, ctx.lang)}`)}</Text>
                  ) : null}
                  {live?.editing !== undefined ? (
                    <Box flexDirection="row">
                      <Text color="subtle">{gx(`  ${padLabel(`✎ ${w.paneEdit}`)}`)}</Text>
                      <Text wrap="truncate-end">{gx(fitPath(live.editing, paneW - LABEL_W - 2))}</Text>
                    </Box>
                  ) : null}
                  {command !== undefined ? (
                    <Box flexDirection="row">
                      <Text color="subtle">{'  '}{padLabel(`$ ${w.paneRun}`)}</Text>
                      <Text wrap="truncate-end">{gx(fitText(command.text, paneW - LABEL_W - 4))}</Text>
                      {command.state === 'running'
                        ? <Text color="subtle">{gx('…')}</Text>
                        : command.state === 'fail'
                          ? <Text color="error">{gx(' ✗')}</Text>
                          : <Text color="success">{gx(' ✓')}</Text>}
                    </Box>
                  ) : null}
                  {live?.lastAt !== undefined ? (
                    <Text dimColor wrap="truncate-end">{gx(`  ${padLabel(`◷ ${w.paneLast}`)}${agoText(now - live.lastAt, ctx.lang)}${liveTotals(live, ctx.lang)}`)}</Text>
                  ) : null}
                  {!hasLiveRow ? <Text dimColor wrap="wrap">{gx(`  ${detailOf(run, now, ctx.boxMs, ctx.lang)}`)}</Text> : null}
                  {dodRow(run)}
                  <Box flexDirection="row">{ordersButton(run)}</Box>
                </Box>
              )
            })}
          </Box>
        ))}
        {list.length > 0 ? <Text dimColor>{gx(`${list.length} ${w.tasks} · ${w.workers} ${minutes(workMs)} ${ctx.lang === 'th' ? w.min : 'min'}`)}</Text> : null}
      </Box>
    )
  })

  // The contract viewer: what the commander sent this run's worker, round by round, like the Plan pane.
  // Buttons switch rounds (R1 = the contract, R2+ = the corrections); whether a plugin pane can take
  // the arrow keys is not known yet, so the rounds are buttons.
  on('ui.render', { component: 'Pane', requestId: CONTRACT_PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const w = words(ctx.lang)
    const state = await read($, viewer)
    const paneW = Math.max(24, e.props.bodyColumns || 40)
    if (state.loading) return <Text dimColor>{gx(w.loading)}</Text>
    const view = state.json ? parseContractView(state.json) : undefined
    if (!view) return <Text color="error" wrap="wrap">{w.noContract}{state.error ? `: ${state.error}` : ''}</Text>
    const pick = pickRound(view, state.round)
    const at = pick ? view.rounds.indexOf(pick) : -1
    const run = state.runId ? (await read($, runs))[state.runId] : undefined
    return (
      <Box flexDirection="column">
        <Box flexDirection="row">
          <Text bold color="claude">{gx(`CONTRACT // ${fitText(view.run, Math.max(8, paneW - 40))}`)}</Text>
          {view.rounds.map(r => (
            <Button key={`r${r.round}`} plain label={pick && r.round === pick.round ? ` [R${r.round}]*` : ` [R${r.round}]`} onPress={() => { void showRound($, r.round) }} />
          ))}
        </Box>
        {contractRows(view, pick?.round, paneW, ctx.lang).map((segs, i) => (
          <Box key={`c${i}`} flexDirection="row">
            {glyphSegs(clipRow(segs, paneW), ctx.glyphs).map((seg, j) => <Text key={`s${j}`} color={seg.color} bold={seg.bold} dimColor={seg.dim} wrap="truncate-end">{seg.text}</Text>)}
          </Box>
        ))}
        <Box flexDirection="row" marginTop={1}>
          {at > 0 ? <Button plain label={`[${w.prev}] `} onPress={() => { void showRound($, view.rounds[at - 1].round) }} /> : null}
          {at >= 0 && at < view.rounds.length - 1 ? <Button plain label={`[${w.next}] `} onPress={() => { void showRound($, view.rounds[at + 1].round) }} /> : null}
          {run ? <Button plain label={gx('[↻] ')} onPress={() => { void openContract($, run, state.round) }} /> : null}
          <Button plain label={`[${w.close}]`} onPress={() => { void $.ui.close({ id: CONTRACT_PANE }) }} />
        </Box>
      </Box>
    )
  })
}
