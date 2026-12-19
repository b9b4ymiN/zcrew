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
// - status line: Claude usage (context fill, rate-limit windows, each with a
//   mini meter) from session.measure, ahead of the run counts while there is news.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { RunView } from '../types'
import {
  DEFAULT_CONTEXT_WINDOW, HANDS_FREE_LIMIT, SERVER, TERMINAL,
  agoText, bandRows, bandVisible, bar, boxFromConfig, boxOf, capSegs, chromeText, contextCrossed, contextPercent, contextText, detailOf, fitPath, fitText, gateSummary, handsFreeNote, iconOf,
  isActive, isStalled, levelOf, liveJobs, liveOf, liveTotals, mergeCodex, minutes, notifyText, observeError, paneSections, parseFailure, parseSnapshot, queueReason, recordIdOf, stageColor, stageOf,
  statusText, titleOf, turnOver, usageText, wakeMessage, widthOf, words,
} from './model'
import type { CapView, Lang, PaneGroupKey, UsageView } from './model'

const PANE = 'zcrew'
const TICK_MS = 15_000
const WAKE_DEBOUNCE_MS = 20_000
const GATE_TIMEOUT_MS = 600_000
const CAP_TIMEOUT_MS = 10_000
const CX_TIMEOUT_MS = 10_000
const SHOW_TIMEOUT_MS = 5_000
// Column where the live card's row values (file, command, age) start.
const LABEL_W = 8
// How long after session start, or after a feed that had runs, the Codex feed
// is polled every tick; outside these windows one poll per minute suffices.
const CX_EAGER_MS = 2 * 60_000

const runs = atom({ plugin: 'zcrew', key: 'runs' } as const, {} as Record<string, RunView>)

type Options = { language?: string; handsFree?: boolean; showUsage?: boolean; contextWindow?: number; python?: string; zcrewScript?: string }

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
  cap: undefined as CapView | undefined,
  capping: false,
  lastBackoff: undefined as boolean | undefined,
  tickCount: 0,
  codexPolling: false,
  sessionStartAt: undefined as number | undefined,
  cwd: undefined as string | undefined, // the session folder, for commands that take a DIR
  lastCodexFeedAt: undefined as number | undefined, // the last feed that listed runs
}

async function allRuns($: EngineInterface): Promise<RunView[]> {
  return Object.values(await read($, runs))
}

async function refreshChrome($: EngineInterface): Promise<void> {
  const list = await allRuns($)
  const now = await $.clock.now()
  $.ui.status(chromeText(ctx.showUsage ? usageText(ctx.usage, now, ctx.lang) : undefined, statusText(list, now, ctx.boxMs, ctx.cap, ctx.lang)))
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
  try { $.ui.toast(text) } catch { /* no toast surface */ }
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
    await $.ui.notify(notifyText(ready, ctx.lang), { title: 'zcrew' })
  } catch {
    // notifications turned off
  }
  if (!list.some(isActive)) $.ui.toast(`zcrew: ${words(ctx.lang).allDone} ${list.length} ${words(ctx.lang).tasks}`)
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

async function readVerdict($: EngineInterface, runId: string): Promise<string | undefined> {
  const home = await homeDir($)
  if (!home) return undefined
  try {
    const record = parseSnapshot(String(await $.fs.read(`${home}/.zcode-commander/gate/${runId}.json`)))
    const verdicts = Array.isArray(record?.verdicts) ? (record?.verdicts as Record<string, unknown>[]) : []
    const last = verdicts[verdicts.length - 1]
    return last?.verdict ? String(last.verdict) : undefined
  } catch {
    return undefined
  }
}

async function scheduleWake($: EngineInterface, run: RunView, gate = true): Promise<void> {
  if (gate) await runGate($, run)
  ctx.wakeTimer?.cancel()
  ctx.wakeTimer = $.clock.after(WAKE_DEBOUNCE_MS, () => void wake($))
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
      try { $.ui.toast(text) } catch { /* no toast surface */ }
      try { await $.ui.notify(text, { title: 'zcrew' }) } catch { /* notifications off */ }
    }
    ctx.lastBackoff = ctx.cap.backoff
  } catch {
    ctx.cap = undefined // zcrew missing, slow, or bad JSON: draw without the cap
  } finally {
    ctx.capping = false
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
    for (const run of await allRuns($)) {
      if (isActive(run) || run.verdict) continue
      const verdict = await readVerdict($, recordIdOf(run)) // recorded by `zcrew gate --accept/--reject`; all Codex rounds share the base's record
      if (verdict) await patch($, run.runId, { verdict })
    }
    if ((await allRuns($)).some(isActive)) await readCap($)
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
    const earlier = thread ? Object.values(current).find(r => r.threadId === thread) : undefined
    const run: RunView = {
      runId,
      threadId: thread ?? (snap.threadId ? String(snap.threadId) : undefined),
      title: earlier?.title ?? titleOf(args.prompt),
      cwd: args.cwd ? String(args.cwd) : earlier?.cwd,
      status: String(snap.status ?? 'queued'),
      tools: [],
      startedAt: now,
      round: earlier ? earlier.round + 1 : 0,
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
  await update($, runs, current => {
    const run = current[runId]
    return run && !run.verdict ? { ...current, [runId]: { ...run, verdict: 'closed' } } : current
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

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    ctx.sessionStartAt = await $.clock.now()
    ctx.cwd = e.cwd ? String(e.cwd) : undefined
    await loadBox($, e.cwd)
    await $.command.register({ name: 'zcrew', description: 'Show the ZCode worker runs zcrew is watching' })
    $.clock.every(TICK_MS, () => void tick($))
    try {
      const usage = await $.session.usage()
      ctx.usage = { context: usage.context, rateLimits: usage.rateLimits }
    } catch {
      // nothing measured yet: session.measure will bring it
    }
    await refreshChrome($)
    return started
  })

  on('session.measure', async ($, e, next) => {
    ctx.usage = { context: e.context, rateLimits: e.rateLimits }
    try {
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
    if (runId) await markClosed($, runId)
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
            {segs.filter(seg => seg.text.length > 0).map((seg, j) => (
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
    const { Box, Text } = $.ui.resolve(e)
    const list = await allRuns($)
    const now = await $.clock.now()
    const w = words(ctx.lang)
    if (list.length === 0) return <Text dimColor>{w.none}</Text>
    const paneW = Math.max(24, e.props.bodyColumns || 40)
    const barW = Math.max(8, Math.min(20, paneW - 18))
    const padLabel = (label: string) => label + ' '.repeat(Math.max(1, LABEL_W - widthOf(label)))
    const titles: Record<PaneGroupKey, string> = {
      active: w.paneWorking, attention: w.paneAttention, review: w.paneReview, done: w.paneDone,
    }
    const capList = ctx.cap ? capSegs(ctx.cap, ctx.lang).filter(seg => seg.text.length > 0) : []
    const headPad = capList.length > 0 ? Math.max(1, paneW - widthOf('ZCREW') - widthOf(capList.map(seg => seg.text).join(''))) : 0
    const workMs = list.reduce((sum, r) => sum + ((r.endedAt ?? now) - (r.runningSince ?? r.startedAt)), 0)
    return (
      <Box flexDirection="column">
        <Box flexDirection="row" marginBottom={1}>
          <Text bold>ZCREW</Text>
          {capList.length > 0 ? (
            <>
              <Text>{' '.repeat(headPad)}</Text>
              {capList.map((seg, i) => <Text key={`c${i}`} color={seg.color} bold>{seg.text}</Text>)}
            </>
          ) : null}
        </Box>
        {paneSections(list, now, ctx.boxMs).map((group, gi) => (
          <Box key={group.key} flexDirection="column" marginTop={gi > 0 ? 1 : 0}>
            <Text color="subtle">━ {titles[group.key]} {'━'.repeat(Math.max(1, paneW - widthOf(titles[group.key]) - 3))}</Text>
            {group.runs.map(run => {
              const stage = stageOf(run, now, ctx.boxMs)
              const title = `${run.worker === 'codex' ? 'Codex · ' : ''}${run.title}${run.round ? ` · ${w.round} ${run.round}` : ''}`
              if (group.key !== 'active') { // one line: icon + title left, state right
                const state = detailOf(run, now, ctx.boxMs, ctx.lang)
                const left = fitText(`${iconOf(run, now, ctx.boxMs)} ${title}`, Math.max(8, paneW - widthOf(state) - 2))
                return (
                  <Box key={run.runId} flexDirection="row">
                    <Text bold color={stageColor(stage)} wrap="truncate-end">{left}</Text>
                    <Text>{' '.repeat(Math.max(1, paneW - widthOf(left) - widthOf(state)))}</Text>
                    <Text dimColor wrap="truncate-end">{state}</Text>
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
                  <Text bold wrap="truncate-end" color={stageColor(stage)}>{iconOf(run, now, ctx.boxMs)} {title}</Text>
                  {stage === 'running' || stage === 'near' ? (
                    <Text color={levelOf(fill * 100)}>{'  '}{bar(fill, barW)} {Math.round(fill * 100)}% · {minutes(now - since)}/{minutes(boxMs)} {ctx.lang === 'th' ? w.min : 'min'}</Text>
                  ) : null}
                  {live?.context !== undefined ? (
                    <Text color={levelOf(contextPercent(live.context, ctx.contextWindow) ?? 0)} wrap="truncate-end">{'  '}{padLabel(`◧ ${w.paneContext}`)}{contextText(live.context, ctx.contextWindow, ctx.lang)}</Text>
                  ) : null}
                  {live?.editing !== undefined ? (
                    <Box flexDirection="row">
                      <Text color="subtle">{'  '}{padLabel(`✎ ${w.paneEdit}`)}</Text>
                      <Text wrap="truncate-end">{fitPath(live.editing, paneW - LABEL_W - 2)}</Text>
                    </Box>
                  ) : null}
                  {command !== undefined ? (
                    <Box flexDirection="row">
                      <Text color="subtle">{'  '}{padLabel(`$ ${w.paneRun}`)}</Text>
                      <Text wrap="truncate-end">{fitText(command.text, paneW - LABEL_W - 4)}</Text>
                      {command.state === 'running'
                        ? <Text color="subtle">…</Text>
                        : command.state === 'fail'
                          ? <Text color="error"> ✗</Text>
                          : <Text color="success"> ✓</Text>}
                    </Box>
                  ) : null}
                  {live?.lastAt !== undefined ? (
                    <Text dimColor wrap="truncate-end">{'  '}{padLabel(`◷ ${w.paneLast}`)}{agoText(now - live.lastAt, ctx.lang)}{liveTotals(live, ctx.lang)}</Text>
                  ) : null}
                  {!hasLiveRow ? <Text dimColor wrap="wrap">{'  '}{detailOf(run, now, ctx.boxMs, ctx.lang)}</Text> : null}
                </Box>
              )
            })}
          </Box>
        ))}
        <Text dimColor>{list.length} {w.tasks} · {w.workers} {minutes(workMs)} {ctx.lang === 'th' ? w.min : 'min'}</Text>
      </Box>
    )
  })
}
