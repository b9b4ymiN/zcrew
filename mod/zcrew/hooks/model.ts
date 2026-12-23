// Pure logic of the zcrew mod: no `$`, so every rule here is testable on its own.
import type { Dod, Live, RunView } from '../types'

export type Lang = 'th' | 'en'

export const SERVER = 'zcode_executor'
export const TOOL_START = `mcp__${SERVER}__agent-start`
export const TOOL_WAIT = `mcp__${SERVER}__agent-wait`
export const TOOL_CLOSE = `mcp__${SERVER}__agent-close`
export const TERMINAL = new Set(['completed', 'failed', 'cancelled', 'timed_out', 'closed'])
export const DEFAULT_BOX_MS = 1200 * 1000
export const NEAR_BOX = 0.85 // share of the time box after which a run is flagged
export const LINGER_MS = 2 * 60 * 1000 // how long finished news stays on the band
export const HANDS_FREE_LIMIT = 2 // quick wait answers per run before letting waits block again
export const OBSERVE_ERRORS_TO_FAIL = 3 // agent-observe errors in a row before an ailing run is called failed
// A run whose turn ended but whose background jobs live on stays `background`
// (not terminal) until they stop or the run times out; after this long Claude
// is told, so a forgotten dev server does not hold the task open.
export const BACKGROUND_GRACE_MS = 90 * 1000
// A running run whose engine revision has not moved for this long is stalled.
export const STALL_MS = 30 * 60 * 1000
export const CONTEXT_WARN_PERCENT = 85 // a worker's context share at which Claude is told once
export const DEFAULT_CONTEXT_WINDOW = 500_000 // GLM-5.3, from ZCode's zcode-builtin.json; userConfig `contextWindow` overrides
const LIVE_JOB = new Set(['pending', 'queued', 'starting', 'running', 'waiting', 'blocked'])

const WORDS = {
  th: {
    running: 'ทำอยู่', review: 'รอตรวจ', accepted: 'ผ่าน', rejected: 'ส่งแก้', failed: 'ล้ม', attention: 'ต้องดู',
    left: 'เหลือ ~', min: 'นาที', allDone: 'เสร็จหมด', tasks: 'งาน', nearBox: 'ใกล้หมดเวลา',
    gateFail: 'ตรวจอัตโนมัติไม่ผ่าน', gatePass: 'ตรวจอัตโนมัติผ่าน', waitClaude: 'รอ Claude ตัดสิน',
    round: 'แก้รอบ', first: 'รอบแรก', details: 'รายละเอียด', none: 'ยังไม่มีงานของช่าง',
    read: 'กำลังอ่านไฟล์', edit: 'กำลังแก้ไฟล์', run: 'กำลังรันคำสั่ง', search: 'กำลังค้นหา',
    think: 'กำลังคิด', queued: 'รอคิว', stopping: 'กำลังหยุดและเขียนรายงาน', web: 'กำลังค้นเว็บ',
    finished: 'เสร็จ', today: 'รวม', workers: 'ช่าง',
    queuedFull: 'รอคิว (เต็มเพดาน)', waitFolder: 'รอโฟลเดอร์ว่าง', silent: 'เงียบ',
    lingering: 'งานเสร็จแต่มีโปรเซสค้าง',
    paneWorking: 'กำลังทำ', paneAttention: 'ต้องดู', paneReview: 'รอตรวจ', paneDone: 'เสร็จแล้ว',
    paneContext: 'บริบท', paneEdit: 'แก้', paneRun: 'รัน', paneLast: 'ล่าสุด', paneFiles: 'ไฟล์', paneTimes: 'ครั้ง',
    hudWindow: '5H WINDOW', hudReset: 'RESET', hudBurn: 'BURN', hudHit: 'ชน', hudStop: 'ชนลิมิตก่อนรีเซ็ต · หยุดส่งงานใหม่',
    hudAtReset: 'ถึงรีเซ็ต ~', hudUsage: 'USAGE', hudCrew: 'CREW', hudToday: 'LAST 24H', hudNoUsage: 'ยังไม่มีข้อมูล usage',
    orders: 'คำสั่ง', close: 'ปิด', closed: 'ปิดแล้ว', reviewNow: 'ให้ Claude ตรวจ', dismiss: 'ปิดการ์ด', stale: 'ค้าง', hours: 'ชม.', prev: 'ก่อน', next: 'ถัดไป', correction: 'ข้อความแก้งาน', firstContract: 'คำสั่งแรก',
    notKept: '(ไม่ได้เก็บไว้: run นี้เริ่มก่อน zcrew จะเก็บคำสั่งทุกรอบ)', notGated: 'ยังไม่ได้ gate',
    moreLines: 'บรรทัดเพิ่ม', loading: 'กำลังโหลด contract…', noContract: 'อ่าน contract ไม่ได้',
    v1: '(contract v1: ไม่ได้ระบุ)',
    quotaLeft: 'เหลือ', quotaOut: 'หมด', quotaReset: 'รีเซ็ต', quotaUnknown: 'ไม่ทราบ', quotaKeyRefused: 'key ใช้ไม่ได้', quotaNoKey: 'ไม่มี key',
    failures: {
      quota: 'โควต้า GLM หมด', concurrency: 'worker เกินโควต้าพร้อมกัน (1302)', overload: 'z.ai ขัดข้อง',
      network: 'z.ai ขัดข้อง', model_timeout: 'โมเดลไม่ตอบ', app_server_exited: 'ZCode app-server ล่ม',
      run_lost: 'run หาย (bridge restart)', timed_out: 'หมดเวลา', other: 'ล้ม',
    },
  },
  en: {
    running: 'working', review: 'to review', accepted: 'accepted', rejected: 'sent back', failed: 'failed', attention: 'needs you',
    left: '~', min: 'min left', allDone: 'all done', tasks: 'tasks', nearBox: 'near time box',
    gateFail: 'gate failed', gatePass: 'gate passed', waitClaude: 'waiting for Claude',
    round: 'fix round', first: 'first run', details: 'details', none: 'no worker runs yet',
    read: 'reading files', edit: 'editing files', run: 'running a command', search: 'searching',
    think: 'thinking', queued: 'queued', stopping: 'stopping to report', web: 'searching the web',
    finished: 'done', today: 'total', workers: 'workers',
    queuedFull: 'queued (worker cap full)', waitFolder: 'waiting for the folder', silent: 'silent',
    lingering: 'done, but background jobs still run',
    paneWorking: 'Working', paneAttention: 'Needs you', paneReview: 'To review', paneDone: 'Done',
    paneContext: 'context', paneEdit: 'edit', paneRun: 'run', paneLast: 'last', paneFiles: 'files', paneTimes: 'runs',
    hudWindow: '5H WINDOW', hudReset: 'RESET', hudBurn: 'BURN', hudHit: 'hits', hudStop: 'hits the limit before reset · stop new work',
    hudAtReset: 'at reset ~', hudUsage: 'USAGE', hudCrew: 'CREW', hudToday: 'LAST 24H', hudNoUsage: 'no usage data yet',
    orders: 'orders', close: 'close', closed: 'closed', reviewNow: 'review now', dismiss: 'dismiss', stale: 'stale', hours: 'h', prev: 'prev', next: 'next', correction: 'correction', firstContract: 'first contract',
    notKept: '(not kept: this run started before zcrew kept every round)', notGated: 'not gated yet',
    moreLines: 'more lines', loading: 'loading the contract…', noContract: 'cannot read the contract',
    v1: '(v1 contract: none named)',
    quotaLeft: 'left', quotaOut: 'out', quotaReset: 'resets', quotaUnknown: 'unknown', quotaKeyRefused: 'key refused', quotaNoKey: 'no key',
    failures: {
      quota: 'GLM quota used up', concurrency: 'too many workers at once (1302)', overload: 'z.ai error',
      network: 'z.ai error', model_timeout: 'model timed out', app_server_exited: 'ZCode app-server died',
      run_lost: 'run lost (bridge restart)', timed_out: 'timed out', other: 'failed',
    },
  },
} as const

export const words = (lang: Lang) => WORDS[lang] ?? WORDS.th

/** JSON object out of an MCP text result, or undefined. */
export function parseSnapshot(value: unknown): Record<string, unknown> | undefined {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as Record<string, unknown>
  if (typeof value !== 'string') return undefined
  try {
    const data = JSON.parse(value)
    return data && typeof data === 'object' && !Array.isArray(data) ? data : undefined
  } catch {
    return undefined
  }
}

/** The failure a failed / timed_out snapshot carries, when the bridge names its cause. */
export function parseFailure(snap: Record<string, unknown> | undefined): RunView['failure'] {
  const f = parseSnapshot(snap?.failure)
  if (!f || typeof f.kind !== 'string' || typeof f.message !== 'string' || typeof f.advice !== 'string') return undefined
  const failure: NonNullable<RunView['failure']> = { kind: f.kind, message: f.message, advice: f.advice }
  if (typeof f.resetsAt === 'string' && f.resetsAt.length > 0) failure.resetsAt = f.resetsAt
  return failure
}

/** A short human label for why a run failed: the notification and the pane lead with it. */
export function failureLabel(failure: NonNullable<RunView['failure']>, lang: Lang): string {
  const w = words(lang)
  const label = (w.failures as Record<string, string>)[failure.kind] ?? w.failures.other
  if (failure.kind === 'quota' && failure.resetsAt) {
    return lang === 'th' ? `${label} · รีเซ็ต ${failure.resetsAt}` : `${label} · resets ${failure.resetsAt}`
  }
  return label
}

/** The task's name: the first line under OBJECTIVE, else the first line of the prompt. */
export function titleOf(prompt: unknown, limit = 48): string {
  const lines = String(prompt ?? '').split(/\r?\n/).map(l => l.trim())
  const at = lines.findIndex(l => /^(#+\s*)?\**OBJECTIVE\**:?\**$/.test(l))
  const pick = (at >= 0 ? lines.slice(at + 1) : lines).find(l => l.length > 0) ?? 'task'
  const text = pick.replace(/^[-*]\s+/, '')
  return text.length <= limit ? text : text.slice(0, limit - 1) + '…'
}

/** Plain-language activity from the run's active tools and phase. */
export function activityOf(run: Pick<RunView, 'tools' | 'status' | 'phase'>, lang: Lang): string {
  const w = words(lang)
  if (run.status === 'queued') return w.queued
  if (run.status === 'stopping' || run.phase === 'interrupting-for-guidance') return w.stopping
  const tools = run.tools.join(' ')
  if (/Edit|Write|MultiEdit|NotebookEdit/.test(tools)) return w.edit
  if (/Bash|PowerShell|Shell/.test(tools)) return w.run
  if (/Grep|Glob/.test(tools)) return w.search
  if (/Read/.test(tools)) return w.read
  if (/Web/.test(tools)) return w.web
  return w.think
}

export function bar(fraction: number, width = 10): string {
  const filled = Math.max(0, Math.min(width, Math.round(fraction * width)))
  return '█'.repeat(filled) + '░'.repeat(width - filled)
}

/** A mini meter of a fill: 42 at width 5 -> `▰▰▱▱▱`, clamped to the width. */
export function meter(percent: number, width = 5): string {
  const filled = Math.max(0, Math.min(width, Math.round(percent / 100 * width)))
  return '▰'.repeat(filled) + '▱'.repeat(width - filled)
}

/** How full a meter or a time box reads: fine under 60, warm under 85, hot from 85. */
export function levelOf(percent: number): 'success' | 'warning' | 'error' {
  if (percent < 60) return 'success'
  if (percent < 85) return 'warning'
  return 'error'
}

/** Worker-slot dots: filled up to the cap, never past it. */
export function slots(used: number, cap: number): string {
  const filled = Math.max(0, Math.min(cap, used))
  return '●'.repeat(filled) + '○'.repeat(Math.max(0, cap - filled))
}

/** Worker-slot squares for the status line: `◼◼◻◻◻`, filled up to the cap, never past it. */
export function slotSquares(used: number, cap: number): string {
  const filled = Math.max(0, Math.min(cap, used))
  return '◼'.repeat(filled) + '◻'.repeat(Math.max(0, cap - filled))
}

export const minutes = (ms: number) => Math.max(0, Math.round(ms / 60000))

const THAI_MARK = /[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]/g

/** Rough terminal width of a string: Thai combining marks take no column. */
export const widthOf = (text: string): number => text.replace(THAI_MARK, '').length

export const isActive = (run: RunView) => !TERMINAL.has(run.status)

/** Live background jobs from a snapshot's `backgroundTasks`. */
export function liveJobs(value: unknown): { taskId: string; description: string }[] {
  if (!Array.isArray(value)) return []
  return value
    .filter(j => j && typeof j === 'object' && LIVE_JOB.has(String((j as Record<string, unknown>).status ?? '').toLowerCase()))
    .map(j => {
      const job = j as Record<string, unknown>
      return { taskId: String(job.taskId ?? ''), description: String(job.description ?? job.toolName ?? '').slice(0, 80) }
    })
    .filter(j => j.taskId)
}

/** Why a queued run waits: the machine's worker cap is full, or another commander holds the folder. */
export function queueReason(snap: Record<string, unknown> | undefined): 'slot' | 'folder' | undefined {
  const lease = snap?.resourceLease
  if (!lease || typeof lease !== 'object' || (lease as Record<string, unknown>).acquired === true) return undefined
  const blockers = (lease as Record<string, unknown>).blockers
  if (!Array.isArray(blockers) || blockers.length === 0) return undefined
  const held = blockers.some(b => String((b as Record<string, unknown>)?.key ?? '').startsWith('zcrew:worker-slot:'))
  return held ? 'slot' : 'folder'
}

/** A running run is stalled when its revision has not moved for STALL_MS (queued runs never are). */
export function isStalled(run: Pick<RunView, 'status' | 'lastChangeAt'>, now: number): boolean {
  return run.status === 'running' && run.lastChangeAt !== undefined && now - run.lastChangeAt >= STALL_MS
}

/**
 * What an agent-observe error means: a run the bridge no longer knows failed at
 * once (bridge restart; nothing will bring it back), any other error only after
 * OBSERVE_ERRORS_TO_FAIL in a row — one transient error is not a failed run.
 */
export function observeError(text: string, consecutive: number): { failed: false } | { failed: true; failure: NonNullable<RunView['failure']> } {
  const message = text.slice(0, 160)
  if (/run not found|run_not_found|Session not found/i.test(text)) {
    return {
      failed: true,
      failure: {
        kind: 'run_lost', message,
        advice: 'The bridge no longer knows this run (bridge restart); check the worktree, then start a new run.',
      },
    }
  }
  if (consecutive >= OBSERVE_ERRORS_TO_FAIL) {
    return { failed: true, failure: { kind: 'other', message, advice: 'agent-observe kept failing; check the run with agent-observe yourself.' } }
  }
  return { failed: false }
}

/** A Codex round id: `codex_<stamp>_<hex>` is round 1; `<base>.r2`, `.r3` … are corrections of it. */
function codexRound(runId: string): { base: string; round: number } {
  const at = runId.lastIndexOf('.r')
  const n = Number(runId.slice(at + 2))
  return at > 0 && Number.isInteger(n) && n >= 2 ? { base: runId.slice(0, at), round: n } : { base: runId, round: 1 }
}

/** A card plus the gate record its verdicts are kept in: agent-start sets it, a correction inherits it from the card it replaces. */
export type Card = RunView & { recordId?: string }

/** The record the bridge named in an agent-start result (`gate.record`: the file name without `.json`), when it did. */
export function gateRecordOf(snap: Record<string, unknown> | undefined): string | undefined {
  const record = parseSnapshot(snap?.gate)?.record
  return typeof record === 'string' && record.length > 0 ? record : undefined
}

/**
 * The gate record a run's verdicts live in. Every round of a thread shares the
 * one file named after its first run (`<base>.json`): the card's own record id
 * when it has one, else the first run the board knows for its thread, else the
 * run itself. Codex ids carry their base (`<base>.r2` is a correction of
 * `<base>`), which wins over anything else.
 */
export function recordIdOf(run: RunView, board: RunView[] = []): string {
  if (run.worker === 'codex') return codexRound(run.runId).base
  const own = (run as Card).recordId
  if (own) return own
  const thread = run.threadId === undefined ? [] : board.filter(r => r.threadId === run.threadId)
  return thread.length > 0 ? recordIdOf([...thread].sort((a, b) => a.round - b.round)[0]) : run.runId
}

/**
 * The record id a new card starts with: the one the bridge named, else what
 * the thread's earlier card resolved to (an older bridge names nothing).
 * Undefined for a thread's first card: its file is named after itself.
 */
export function recordIdAtStart(snap: Record<string, unknown>, earlier: RunView | undefined, board: RunView[]): string | undefined {
  return gateRecordOf(snap) ?? (earlier ? recordIdOf(earlier, board) : undefined)
}

type VerdictEntry = { round?: number; verdict: string }

/**
 * The verdict a gate record holds for one run of its thread: the newest entry
 * whose `round` is the run's index in `runIds` (an entry without a `round`
 * counts for any). A record without `runIds` speaks with its last verdict; one
 * that has them says nothing for a run it does not list or a round without a
 * verdict of its own — round 0's reject does not settle round 1.
 */
export function verdictFor(record: Record<string, unknown> | undefined, runId: string): string | undefined {
  const entries: VerdictEntry[] = []
  for (const item of Array.isArray(record?.verdicts) ? record.verdicts as unknown[] : []) {
    const entry = parseSnapshot(item)
    const verdict = entry?.verdict
    if (typeof verdict === 'string' && verdict.length > 0) {
      entries.push({ verdict, ...(typeof entry?.round === 'number' && Number.isInteger(entry.round) ? { round: entry.round } : {}) })
    }
  }
  const last = entries[entries.length - 1]
  if (!last) return undefined
  const ids = Array.isArray(record?.runIds) ? record.runIds.map(String) : undefined
  const at = ids === undefined ? -1 : ids.indexOf(runId)
  if (ids === undefined) return last.verdict
  if (at < 0) return undefined
  const mine = entries.filter(e => e.round === undefined || e.round === at)
  return mine.length > 0 ? mine[mine.length - 1].verdict : undefined
}

const CODEX_TERMINAL = new Set(['completed', 'failed', 'cancelled'])

const when = (value: unknown): number | undefined => (typeof value === 'number' && Number.isFinite(value) ? value : undefined)

/**
 * Cards for Codex runs, which no MCP tool call reveals: `zcrew cx status --json
 * --active` is their only source. A new runId becomes a card, a correction
 * replaces its base's card, an end sticks once, and cards the feed no longer
 * lists are left alone (the feed filters by age and verdict, not by liveness).
 */
export function mergeCodex(current: Record<string, RunView>, feed: unknown, now: number): Record<string, RunView> {
  const data = parseSnapshot(feed)
  const entries = Array.isArray(data?.runs) ? (data.runs as unknown[]) : []
  let next = current
  for (const entry of entries) {
    const e = parseSnapshot(entry)
    if (!e?.runId || String(e.worker ?? '') !== 'codex') continue
    const runId = String(e.runId)
    const prev = next[runId]
    if (prev && prev.worker !== 'codex') continue // never displace a ZCode card
    const { base, round: idRound } = codexRound(runId)
    // a stale round of a base we already hold a newer card for never comes back
    if (Object.keys(next).some(id => id !== runId && next[id].worker === 'codex'
      && codexRound(id).base === base && codexRound(id).round > idRound)) continue
    const fed = e.status === undefined ? undefined : String(e.status)
    const status = fed && fed !== 'unknown' ? fed : prev?.status ?? fed ?? 'unknown'
    const run: RunView = {
      runId,
      worker: 'codex',
      threadId: e.threadId ? String(e.threadId) : prev?.threadId,
      title: e.title ? String(e.title) : prev?.title ?? runId,
      cwd: e.cwd ? String(e.cwd) : prev?.cwd,
      status,
      tools: [],
      startedAt: when(e.roundStartedAt) ?? when(e.startedAt) ?? prev?.startedAt ?? now,
      round: typeof e.round === 'number' && e.round >= 1 ? Math.max(0, Math.trunc(e.round) - 1) : prev?.round ?? 0,
      report: e.report ? String(e.report) : prev?.report,
      warning: e.warning ? String(e.warning) : prev?.warning,
    }
    const verdict = e.verdict ? String(e.verdict) : prev?.verdict
    if (verdict) run.verdict = verdict
    if (prev?.gate) run.gate = prev.gate // re-merges never undo what the gate already found
    if (prev?.woke) run.woke = prev.woke
    if (prev?.nudges !== undefined) run.nudges = prev.nudges // reminders sent survive every re-merge
    if (prev?.nudgedAt !== undefined) run.nudgedAt = prev.nudgedAt
    if (prev?.endedAt !== undefined) run.endedAt = prev.endedAt
    else if (CODEX_TERMINAL.has(status)) run.endedAt = when(e.endedAt) ?? now
    const rest = { ...next }
    for (const other of Object.keys(rest)) {
      const card = rest[other]
      if (other !== runId && card.worker === 'codex') {
        const o = codexRound(other)
        if (o.base === base && o.round < idRound) delete rest[other]
      }
    }
    next = { ...rest, [runId]: run }
  }
  return next
}

/** The machine's worker cap, as `zcrew capacity --json` reports it. */
export type CapView = { used: number; cap: number; configured: number; backoff: boolean }

export function capText(cap: CapView, lang: Lang): string {
  return `${slotSquares(cap.used, cap.cap)} ${cap.used}/${cap.cap}${cap.backoff ? ' ⚠1302' : ''}`
}

/** The worker's turn is over: terminal, stalled, or only background jobs keep the run open past the grace. */
export function turnOver(run: RunView, now: number): boolean {
  if (!isActive(run)) return true
  if (run.stalled) return true
  return run.status === 'background' && run.backgroundSince !== undefined && now - run.backgroundSince >= BACKGROUND_GRACE_MS
}

/** A run's own time box when its contract set one (agent-start `gate.timebox`), else the configured default. */
export function boxOf(run: Pick<RunView, 'boxMs'>, defaultBoxMs: number): number {
  return typeof run.boxMs === 'number' && run.boxMs > 0 ? run.boxMs : defaultBoxMs
}

/** Where a run stands, for ordering and icons: attention first. `closed` is a run put away without a verdict of pass or fail. */
export function stageOf(run: RunView, now: number, boxMs: number): 'attention' | 'near' | 'queued' | 'running' | 'review' | 'accepted' | 'rejected' | 'closed' {
  if (run.verdict === 'closed') return 'closed'
  if (run.verdict === 'accept') return 'accepted'
  if (run.verdict === 'reject') return 'rejected'
  if (run.stalled) return 'attention'
  if (run.status === 'background') return 'attention'
  if (run.status === 'queued') return 'queued'
  if (isActive(run)) {
    const since = run.runningSince ?? run.startedAt
    return now - since >= boxOf(run, boxMs) * NEAR_BOX ? 'near' : 'running'
  }
  if (run.status !== 'completed' || run.gate?.mechanical === 'FAIL') return 'attention'
  return 'review'
}

const ICON = { attention: '✗', near: '▲', queued: '⏸', running: '▶', review: '◎', accepted: '✓', rejected: '↩', closed: '○' } as const
const ORDER = { attention: 0, near: 1, queued: 2, running: 3, review: 4, rejected: 5, accepted: 6, closed: 7 } as const

export function sorted(runs: RunView[], now: number, boxMs: number): RunView[] {
  return [...runs].sort((a, b) =>
    ORDER[stageOf(a, now, boxMs)] - ORDER[stageOf(b, now, boxMs)] || b.startedAt - a.startedAt)
}

/** Detail for one run: what it is doing, or what it waits for. */
export function detailOf(run: RunView, now: number, boxMs: number, lang: Lang): string {
  const w = words(lang)
  const stage = stageOf(run, now, boxMs)
  if (stage === 'queued') {
    if (run.queue === 'slot') return w.queuedFull
    if (run.queue === 'folder') return w.waitFolder
    return w.queued
  }
  if (stage === 'running' || stage === 'near') {
    const since = run.runningSince ?? run.startedAt
    const left = `${minutes(now - since)}/${minutes(boxOf(run, boxMs))} ${lang === 'th' ? w.min : 'min'}`
    return `${stage === 'near' ? w.nearBox + ' ' : ''}${left} · ${activityOf(run, lang)}`
  }
  if (stage === 'attention') {
    if (run.stalled) return `${w.silent} ${minutes(now - (run.lastChangeAt ?? run.startedAt))} ${lang === 'th' ? w.min : 'min'}`
    if (run.status === 'background') return `${w.lingering} ${run.background?.length ?? ''}`.trim()
    if (run.status !== 'completed') return run.failure ? failureLabel(run.failure, lang) : `${w.failed} (${run.status})`
    return `${waitText(run, now, lang)}${w.gateFail}: ${run.gate?.summary ?? ''}`.trim()
  }
  if (stage === 'review') {
    // the wait goes first: a narrow pane cuts the end of the line
    return `${waitText(run, now, lang)}${run.gate ? `${w.gatePass} · ` : ''}${w.waitClaude}`
  }
  if (stage === 'closed') return w.closed
  return stage === 'accepted' ? w.accepted : w.rejected
}

export function iconOf(run: RunView, now: number, boxMs: number): string {
  return ICON[stageOf(run, now, boxMs)]
}

/** Whether the band has anything to say right now. */
export function bandVisible(runs: RunView[], now: number): boolean {
  return runs.some(r => isActive(r) || !r.verdict || now - (r.endedAt ?? 0) < LINGER_MS)
}

/** One theme-key color per stage, so the band and the pane draw a run the same way. */
export function stageColor(stage: string): string | undefined {
  const colors: Record<string, string> = {
    attention: 'error', near: 'warning', queued: 'subtle', running: 'claude',
    review: 'suggestion', accepted: 'success', rejected: 'suggestion', closed: 'subtle',
  }
  return colors[stage]
}

/** One span of a band row: its text plus how to draw it. */
export type Seg = { text: string; color?: string; bold?: boolean; dim?: boolean }

/** The cap the band tail and the pane header share: `◼◼◻◻◻ 2/5` (+ ` ⚠1302` on backoff). */
export function capSegs(cap: CapView, lang: Lang): Seg[] {
  const filled = Math.max(0, Math.min(cap.cap, cap.used))
  return [
    { text: '◼'.repeat(filled), color: cap.backoff ? 'warning' : 'success' },
    { text: '◻'.repeat(Math.max(0, cap.cap - filled)), color: 'subtle' },
    { text: ` ${cap.used}/${cap.cap}`, color: 'subtle' },
    ...(cap.backoff ? [{ text: ' ⚠1302', color: 'warning' }] : []),
  ]
}

/** Size notes the activity feed appends to a file summary: ` (+3 -1)`, ` (12 lines)`, ` !! err`. */
const EDIT_NOTE = / \(\+\d+ -\d+\)( !! .*)?$/
const WRITE_NOTE = / \(\d+ lines\)( !! .*)?$/

/**
 * Live activity out of `zcrew show <threadId> --json --last N`: the newest file
 * edited or written (notes stripped) and the newest command with its outcome,
 * plus the whole-session counts. Anything but a well-formed feed is undefined.
 */
export function liveOf(json: unknown, now: number): Live | undefined {
  const data = parseSnapshot(json)
  if (!data || !Array.isArray(data.activity)) return undefined
  const items = data.activity as unknown[]
  let editing: string | undefined
  let command: Live['command'] | undefined
  for (let i = items.length - 1; i >= 0; i--) { // newest last: walk back for the newest of each
    const item = parseSnapshot(items[i])
    if (!item) continue
    const kind = String(item.kind ?? '')
    const summary = typeof item.summary === 'string' ? item.summary : ''
    if (editing === undefined && summary && (kind === 'file_edit' || kind === 'file_write')) {
      editing = summary.replace(EDIT_NOTE, '').replace(WRITE_NOTE, '')
    }
    if (command === undefined && summary && kind === 'command') {
      const status = String(item.status ?? '')
      const state = status === 'running' ? 'running' : status === 'error' || status === 'failed' ? 'fail' : 'ok'
      command = { text: summary, state }
    }
    if (editing !== undefined && command !== undefined) break
  }
  const counts = parseSnapshot(data.counts)
  const count = (value: unknown) => (typeof value === 'number' && Number.isFinite(value) && value >= 0 ? Math.trunc(value) : 0)
  const live: Live = { files: count(counts?.files_edited), commands: count(counts?.commands), errors: count(counts?.errors) }
  if (editing !== undefined) live.editing = editing
  if (command !== undefined) live.command = command
  const context = data.last_context_tokens
  if (typeof context === 'number' && Number.isFinite(context) && context >= 0) live.context = Math.trunc(context)
  if (typeof data.last_at_ms === 'number' && Number.isFinite(data.last_at_ms)) live.lastAt = Math.min(data.last_at_ms, now)
  return live
}

/** Share of the window a context fills, 0-100; undefined without a count or a usable window. */
export function contextPercent(tokens: number | undefined, window: number): number | undefined {
  if (tokens === undefined || !Number.isFinite(window) || window <= 0) return undefined
  return Math.min(100, Math.round(tokens / window * 100))
}

const tokenText = (n: number) => (n < 1000 ? String(n) : `${Math.round(n / 1000)}k`)

/** `▰▱▱▱▱ 19% · 93k`; only the tokens when the window is unknown; empty with no count. */
export function contextText(tokens: number | undefined, window: number, _lang: Lang): string {
  if (tokens === undefined) return ''
  const percent = contextPercent(tokens, window)
  return percent === undefined ? tokenText(tokens) : `${meter(percent)} ${percent}% · ${tokenText(tokens)}`
}

/** True when a reading moves from under the warning share to at or over it (a first hot reading counts). */
export function contextCrossed(before: number | undefined, after: number | undefined): boolean {
  if (after === undefined || after < CONTEXT_WARN_PERCENT) return false
  return before === undefined || before < CONTEXT_WARN_PERCENT
}

/** Totals tail for the live card's last row: ` · แก้ 3 ไฟล์ · รัน 5 ครั้ง`, empty when nothing happened yet. */
export function liveTotals(live: Pick<Live, 'files' | 'commands'>, lang: Lang): string {
  const w = words(lang)
  const parts = [
    live.files > 0 ? (lang === 'th' ? `${w.paneEdit} ${live.files} ${w.paneFiles}` : `${live.files} ${w.paneFiles}`) : '',
    live.commands > 0 ? (lang === 'th' ? `${w.paneRun} ${live.commands} ${w.paneTimes}` : `${live.commands} ${w.paneTimes}`) : '',
  ].filter(part => part.length > 0)
  return parts.length > 0 ? ` · ${parts.join(' · ')}` : ''
}

/** A path kept under `width` by trimming the front, after a slash when it can: `…/hooks/model.ts`. */
export function fitPath(path: string, width: number): string {
  const w = Math.max(1, Math.trunc(width))
  if (path.length <= w) return path
  const tail = path.slice(path.length - (w - 1))
  const slash = tail.indexOf('/')
  return '…' + (slash > 0 ? tail.slice(slash) : tail)
}

/** Text kept under `width` by trimming the end with an ellipsis. */
export function fitText(text: string, width: number): string {
  const w = Math.max(1, Math.trunc(width))
  return text.length <= w ? text : text.slice(0, w - 1) + '…'
}

/** Age in plain words: `12 วิที่แล้ว` / `3 นาทีที่แล้ว`. */
export function agoText(ms: number, lang: Lang): string {
  const seconds = Math.max(0, Math.round(ms / 1000))
  if (seconds < 60) return lang === 'th' ? `${seconds} วิที่แล้ว` : `${seconds}s ago`
  return lang === 'th' ? `${minutes(ms)} นาทีที่แล้ว` : `${minutes(ms)} min ago`
}

/** The pane's sections, in draw order: working first, finished last; empty ones drop out. */
export type PaneGroupKey = 'active' | 'attention' | 'review' | 'done'
export type PaneGroup = { key: PaneGroupKey; runs: RunView[] }

export function paneSections(runs: RunView[], now: number, boxMs: number): PaneGroup[] {
  const groups: Record<PaneGroupKey, RunView[]> = { active: [], attention: [], review: [], done: [] }
  for (const run of sorted(runs, now, boxMs)) {
    const stage = stageOf(run, now, boxMs)
    if (stage === 'running' || stage === 'near' || stage === 'queued') groups.active.push(run)
    else if (stage === 'attention') groups.attention.push(run)
    else if (stage === 'review') groups.review.push(run)
    else groups.done.push(run) // accepted | rejected | closed
  }
  return (['active', 'attention', 'review', 'done'] as const)
    .filter(key => groups[key].length > 0)
    .map(key => ({ key, runs: groups[key] }))
}

/** The band as colored rows: one summary line, then the runs that need someone, most urgent first. */
export function bandRows(runs: RunView[], now: number, boxMs: number, lang: Lang, maxRows: number, cap?: CapView, contextWindow = 0): Seg[][] {
  const w = words(lang)
  if (runs.length === 0) return []
  const stages = runs.map(r => stageOf(r, now, boxMs))
  const count = (...s: string[]) => stages.filter(x => s.includes(x)).length
  const working = count('running', 'near')
  const tail: Seg[] = cap ? [{ text: '   ', color: 'subtle' }, ...capSegs(cap, lang)] : []
  const parts: Seg[] = []
  if (working) parts.push({ text: `▶ ${working} ${w.running}`, color: stageColor('running') })
  if (count('queued')) parts.push({ text: `⏸ ${count('queued')} ${w.queued}`, color: stageColor('queued') })
  if (count('review')) parts.push({ text: `◎ ${count('review')} ${w.review}`, color: stageColor('review') })
  if (count('attention')) parts.push({ text: `✗ ${count('attention')} ${w.attention}`, color: stageColor('attention') })
  if (count('accepted')) parts.push({ text: `✓ ${count('accepted')} ${w.accepted}`, color: stageColor('accepted') })
  const hot = Math.max(0, ...runs.filter(isActive).map(r => contextPercent(r.live?.context, contextWindow) ?? 0))
  if (hot >= CONTEXT_WARN_PERCENT) parts.push({ text: `⚠ ctx ${hot}%`, color: 'warning' })
  if (working === 0 && count('queued') === 0 && count('review', 'attention') === 0) {
    return [[{ text: 'zcrew  ' }, { text: `✓ ${w.allDone} ${runs.length} ${w.tasks}`, color: 'success' }, ...tail]]
  }
  const head: Seg[] = [{ text: 'zcrew  ' }]
  parts.forEach((part, i) => {
    if (i > 0) head.push({ text: ' · ', color: 'subtle' })
    head.push(part)
  })
  head.push(...tail)
  const rows: Seg[][] = [head]
  for (const run of sorted(runs, now, boxMs)) {
    if (rows.length >= Math.max(1, Math.min(3, maxRows))) break
    const stage = stageOf(run, now, boxMs)
    if (stage === 'attention' || stage === 'near' || stage === 'queued' || stage === 'review') {
      rows.push([
        { text: '  ' },
        { text: `${iconOf(run, now, boxMs)} `, color: stageColor(stage) },
        ...(run.worker === 'codex' ? [{ text: 'Codex ', color: 'subtle' }] : []),
        { text: run.title },
        { text: ' — ', color: 'subtle' },
        { text: detailOf(run, now, boxMs, lang), dim: true },
      ])
    }
  }
  return rows
}

/** The band as plain lines: what the segments join to, for any string-only surface. */
export function bandLines(runs: RunView[], now: number, boxMs: number, lang: Lang, maxRows: number, cap?: CapView): string[] {
  return bandRows(runs, now, boxMs, lang, maxRows, cap).map(row => row.map(seg => seg.text).join(''))
}

/** The pinned status-line text, or undefined to clear it. */
export function statusText(runs: RunView[], now: number, boxMs: number, cap?: CapView, lang: Lang = 'th'): string | undefined {
  if (!bandVisible(runs, now)) return undefined
  const w = words(lang)
  const stages = runs.map(r => stageOf(r, now, boxMs))
  const n = (s: string) => stages.filter(x => x === s).length
  const bits = [
    n('running') + n('near') ? `▶ ${n('running') + n('near')} ${w.running}` : '',
    n('queued') ? `⏸ ${n('queued')} ${w.queued}` : '',
    n('review') ? `◎ ${n('review')} ${w.review}` : '',
    n('attention') ? `✗ ${n('attention')} ${w.attention}` : '',
    n('accepted') ? `✓ ${n('accepted')} ${w.accepted}` : '',
  ].filter(Boolean)
  if (!bits.length) return undefined
  return `${bits.join('  ')}${cap ? `  ${capText(cap, lang)}` : ''}`
}

/** What the status line needs of `$.session.usage()` / `session.measure`. */
export type UsageView = {
  context?: { percent?: number }
  rateLimits?: { kind: string; percentUsed: number; resetsAt?: string }[]
}

/** Rate-limit windows worth a place on the status line. */
const WINDOW_LABEL: Record<string, string> = { five_hour: '5h', seven_day: '7d' }

/** The status line's usage segment: `◆ <n>% <label>` per window, its reset clock once past 80%. */
export function usageText(usage: UsageView | undefined, now: number, lang: Lang): string | undefined {
  const parts: string[] = []
  const percent = usage?.context?.percent
  if (typeof percent === 'number') parts.push(`◆ ${Math.round(percent)}% ctx`)
  for (const limit of usage?.rateLimits ?? []) {
    const label = WINDOW_LABEL[limit.kind]
    if (!label) continue
    let text = `◆ ${Math.round(limit.percentUsed)}% ${label}`
    if (limit.percentUsed >= 80 && limit.resetsAt) {
      const at = new Date(limit.resetsAt)
      if (!Number.isNaN(at.getTime())) {
        text += ` ⟳${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`
      }
    }
    parts.push(text)
  }
  return parts.length ? parts.join('   ') : undefined
}

/** The whole status line: the usage segment, then the zcrew one. */
export function chromeText(usagePart: string | undefined, zcrewPart: string | undefined): string | undefined {
  const parts = [usagePart, zcrewPart].filter(p => p !== undefined)
  return parts.length ? parts.join('  ┃  ') : undefined
}

/** A gate report's DoD counts (contract v2: one verdict per acceptance criterion), or undefined. */
export function dodOf(report: Record<string, unknown> | undefined): Dod | undefined {
  const d = parseSnapshot(report?.dod)
  const n = (k: string) => (typeof d?.[k] === 'number' ? (d[k] as number) : 0)
  if (!d || n('total') <= 0) return undefined
  return { passed: n('passed'), failed: n('failed'), inconclusive: n('inconclusive'), judgment: n('judgment'), total: n('total') }
}

/** One line of the gate's JSON report for Claude, with its DoD counts and verdict when the gate gave them. */
export function gateSummary(report: Record<string, unknown> | undefined): NonNullable<RunView['gate']> | undefined {
  if (!report || typeof report.mechanical !== 'string') return undefined
  const checks = Array.isArray(report.checks) ? (report.checks as Record<string, unknown>[]) : []
  const failing = checks.filter(c => c.status === 'FAIL').map(c => `${c.name}: ${c.detail}`)
  const warns = checks.filter(c => c.status === 'WARN').map(c => `${c.name}: ${c.detail}`)
  const summary = (failing.length ? failing : warns).join('; ').slice(0, 240)
  const gate: NonNullable<RunView['gate']> = { mechanical: report.mechanical, summary }
  const dod = dodOf(report)
  if (dod) gate.dod = dod
  if (typeof report.verdict === 'string') gate.verdict = report.verdict
  return gate
}

/** `DoD 3/4` plus what is not a pass: `DoD 2/4 · 1 fail · 1 ?` (? = inconclusive, ◇ = yours to judge). */
export function dodText(dod: Dod | undefined): string {
  if (!dod) return ''
  const bits = [`DoD ${dod.passed}/${dod.total}`]
  if (dod.failed) bits.push(`${dod.failed} fail`)
  if (dod.inconclusive) bits.push(`${dod.inconclusive} ?`)
  if (dod.judgment) bits.push(`${dod.judgment} ◇`)
  return bits.join(' · ')
}

/** DoD marks, one per criterion: ✓ pass, ✗ fail, ○ inconclusive, ◇ for the reviewer. */
export function dodMarks(dod: Dod | undefined): Seg[] {
  if (!dod) return []
  return [
    { text: '✓'.repeat(dod.passed), color: 'success' },
    { text: '✗'.repeat(dod.failed), color: 'error' },
    { text: '○'.repeat(dod.inconclusive), color: 'warning' },
    { text: '◇'.repeat(dod.judgment), color: 'subtle' },
  ].filter(seg => seg.text.length > 0)
}

/** The prompt that wakes Claude when runs end (English: it is for the model). */
export function wakeMessage(finished: RunView[], now: number): string {
  const lines = ['[zcrew] Worker run(s) ended while you were idle. Continue the review:']
  for (const run of finished) {
    if (run.stalled) {
      const silent = minutes(now - (run.lastChangeAt ?? run.startedAt))
      lines.push(`- ${run.runId} "${run.title}": STALLED, no worker activity for ${silent} min. Check it with agent-observe, then cancel it (agent-control) and start it again.`)
      continue
    }
    const took = minutes((run.endedAt ?? now) - run.startedAt)
    const gate = run.gate
      ? `gate MECHANICAL ${run.gate.mechanical}${run.gate.summary ? ` (${run.gate.summary})` : ''}`
        + (run.gate.dod ? `, ${dodText(run.gate.dod)}` : '')
        + (run.gate.verdict === 'INCONCLUSIVE' ? ' - INCONCLUSIVE: a proof could not run, that is not a pass' : '')
      : 'gate not run (run it yourself)'
    lines.push(`- ${run.runId} "${run.title}"${run.worker === 'codex' ? ' [Codex]' : ''}: ${run.status} after ${took} min${run.failure ? `: ${run.failure.message}` : ''}; ${gate}.`)
    if (run.failure) {
      lines.push(`  ${run.failure.advice}`)
      if (run.failure.kind === 'quota') {
        const reset = run.failure.resetsAt ? ` and resets at ${run.failure.resetsAt}` : ''
        lines.push(`  Tell the user now, in their language: the GLM quota is used up${reset}; they can reset it themselves.`)
      }
    }
    if (run.worker === 'codex' && run.report) lines.push(`  Its worker report (read it instead of agent-wait): ${run.report}`)
    if (run.worker === 'codex' && run.warning) lines.push(`  The feed warns: ${run.warning}`)
    if (run.status === 'background' && run.background?.length) {
      const jobs = run.background.map(j => `${j.taskId}${j.description ? ` (${j.description})` : ''}`).join(', ')
      lines.push(`  Its turn ended but background job(s) still run and keep the run open: ${jobs}. Unless you need them, stop each with agent-control {"runId": "${run.runId}", "action": "cancel-background", "taskId": "<id>"}.`)
    }
  }
  if (finished.some(r => !r.stalled && r.worker !== 'codex')) {
    lines.push(
      'Review each with `zcrew gate <runId>` (its VERIFY results count as evidence), fetch the worker result with agent-wait (resultChars > 0) if you need its REPORT, then accept with `zcrew gate <runId> --accept "..."` or send a correction to the same thread.',
    )
  }
  if (finished.some(r => !r.stalled && r.worker === 'codex')) {
    lines.push(
      'Review the Codex run(s) above with `zcrew gate <runId>` (its VERIFY results count as evidence) and the report file named on their lines — there is no agent-wait for a Codex run — then accept with `zcrew gate <runId> --accept "..."` or start a correction round.',
    )
  }
  return lines.join('\n')
}

/** The reminder added to a quick agent-wait answer while the mod watches the run. */
export function handsFreeNote(runId: string): string {
  return `[zcrew] The zcrew mod is watching ${runId}. Do not wait or poll: start any other independent task, then end your turn. A [zcrew] message will wake you when the run ends, with its gate result.`
}

/** Native notification text for runs that just ended. */
export function notifyText(finished: RunView[], lang: Lang): string {
  const w = words(lang)
  return finished
    .map(r => {
      const done = r.status === 'completed'
      const tail = done
        ? (r.gate?.mechanical === 'FAIL' ? w.gateFail : w.waitClaude)
        : r.failure ? failureLabel(r.failure, lang) : w.failed
      return `${done && r.gate?.mechanical !== 'FAIL' ? '✅' : '❌'} ${r.title} — ${tail}`
    })
    .join('\n')
}

/** Time box from zcrew config files (project over user), in milliseconds. */
export function boxFromConfig(texts: (string | undefined)[]): number {
  for (const text of texts) {
    const data = parseSnapshot(text)
    const value = data?.wrapUpSeconds
    if (typeof value === 'number' && value > 0) return value * 1000
  }
  return DEFAULT_BOX_MS
}


// --- sci-fi HUD (the Claude Code Pulse widget concept: A usage first, B light crew board) ---

/** One reading of the 5-hour window, kept by the mod itself: the burn rate comes from these. */
export type UsageSample = { at: number; percent: number }
export const BURN_WINDOW_MS = 30 * 60_000 // burn rate over the last half hour
export const BURN_MIN_SPAN_MS = 10 * 60_000 // fewer minutes than this: no rate yet (one 1% tick over 3 min would read as 20%/h)
export const MAX_SAMPLES = 240
export const RING_SEGMENTS = 48
export const HUD_HOT_PERCENT = 85

/** The 5-hour window from `session.measure` / `session.usage()`: its percent and reset time (epoch ms). */
export function fiveHourOf(usage: UsageView | undefined): { percent: number; resetsAt?: number } | undefined {
  const limit = usage?.rateLimits?.find(l => l.kind === 'five_hour')
  if (!limit || typeof limit.percentUsed !== 'number' || !Number.isFinite(limit.percentUsed)) return undefined
  const at = limit.resetsAt ? new Date(limit.resetsAt).getTime() : NaN
  return { percent: limit.percentUsed, ...(Number.isFinite(at) ? { resetsAt: at } : {}) }
}

/** The samples with one more reading. A lower percent means the window reset: start over. */
export function addSample(samples: UsageSample[], at: number, percent: number): UsageSample[] {
  const last = samples[samples.length - 1]
  if (last && percent < last.percent - 0.5) return [{ at, percent }]
  if (last && last.at === at) return [...samples.slice(0, -1), { at, percent }]
  const kept = samples.filter(s => at - s.at <= 2 * BURN_WINDOW_MS)
  return [...kept, { at, percent }].slice(-MAX_SAMPLES)
}

/** Percent per hour over the last BURN_WINDOW_MS, from the oldest to the newest sample in it. */
export function burnRate(samples: UsageSample[], now: number): number | undefined {
  const recent = samples.filter(s => now - s.at <= BURN_WINDOW_MS)
  if (recent.length < 2) return undefined
  const first = recent[0]
  const last = recent[recent.length - 1]
  const span = last.at - first.at
  if (span < BURN_MIN_SPAN_MS) return undefined
  return Math.max(0, ((last.percent - first.percent) / span) * 3_600_000)
}

/** Where the 5-hour window is heading: reset countdown, burn rate, when it would hit 100%. */
export type Runway = { percent: number; resetIn?: number; rate?: number; hitAt?: number; atReset?: number; hitsBeforeReset: boolean }

export function runwayOf(usage: UsageView | undefined, samples: UsageSample[], now: number): Runway | undefined {
  const five = fiveHourOf(usage)
  if (!five) return undefined
  const rate = burnRate(samples, now)
  const resetIn = five.resetsAt !== undefined ? Math.max(0, five.resetsAt - now) : undefined
  const runway: Runway = { percent: five.percent, hitsBeforeReset: five.percent >= 100 }
  if (resetIn !== undefined) runway.resetIn = resetIn
  if (rate !== undefined) {
    runway.rate = rate
    if (rate > 0 && five.percent < 100) runway.hitAt = now + ((100 - five.percent) / rate) * 3_600_000
    if (resetIn !== undefined) runway.atReset = Math.min(100, five.percent + rate * (resetIn / 3_600_000))
    if (runway.hitAt !== undefined && five.resetsAt !== undefined && runway.hitAt < five.resetsAt) runway.hitsBeforeReset = true
  }
  return runway
}

/** `T-02:41`: hours and minutes left, rounded up so T-00:00 means now. */
export function countdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 60_000))
  return `T-${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

/** A local clock time, `14:20`. */
export function clockOf(at: number): string {
  const d = new Date(at)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

const BIG: Record<string, [string, string, string]> = {
  '0': ['█▀█', '█ █', '▀▀▀'], '1': ['▀█ ', ' █ ', '▀▀▀'], '2': ['▀▀█', '█▀▀', '▀▀▀'], '3': ['▀▀█', ' ▀█', '▀▀▀'],
  '4': ['█ █', '▀▀█', '  ▀'], '5': ['█▀▀', '▀▀█', '▀▀▀'], '6': ['█▀▀', '█▀█', '▀▀▀'], '7': ['▀▀█', '  █', '  ▀'],
  '8': ['█▀█', '█▀█', '▀▀▀'], '9': ['█▀█', '▀▀█', '▀▀▀'],
}

/** A whole number 0-100 as three rows of block digits (`29` -> `▀▀█ █▀█` / `█▀▀ ▀▀█` / `▀▀▀ ▀▀▀`). */
export function bigNumber(n: number): [string, string, string] {
  const digits = String(Math.max(0, Math.min(100, Math.round(n)))).split('')
  const rows: [string[], string[], string[]] = [[], [], []]
  for (const d of digits) BIG[d].forEach((row, i) => rows[i].push(row))
  return [rows[0].join(' '), rows[1].join(' '), rows[2].join(' ')]
}

/** The 48-segment ring as two rows of 24 (`▰` used, `▱` left); the first row fills first. */
export function ring(percent: number, segments = RING_SEGMENTS): [string, string] {
  const half = Math.floor(segments / 2)
  const filled = Math.max(0, Math.min(segments, Math.round((percent / 100) * segments)))
  const row = (from: number) => {
    const on = Math.max(0, Math.min(half, filled - from))
    return '▰'.repeat(on) + '▱'.repeat(half - on)
  }
  return [row(0), row(half)]
}

/** How hot the window reads: red once it will hit the limit before reset or passes 85%. */
export function runwayLevel(runway: Runway): 'claude' | 'warning' | 'error' {
  if (runway.hitsBeforeReset || runway.percent >= HUD_HOT_PERCENT) return 'error'
  if (runway.percent >= 60 || (runway.atReset ?? 0) >= HUD_HOT_PERCENT) return 'warning'
  return 'claude'
}

/** The burn tail shared by the status line and the pane: `burn 6%/h → ถึงรีเซ็ต ~45%` or the stop warning. */
export function burnText(runway: Runway, lang: Lang): string {
  const w = words(lang)
  if (runway.rate === undefined) return ''
  let text = `${Math.round(runway.rate)}%/h`
  if (runway.hitsBeforeReset) text += ` → ${w.hudHit} ≈${runway.hitAt !== undefined ? clockOf(runway.hitAt) : 'now'} · ${w.hudStop}`
  else if (runway.atReset !== undefined) text += ` → ${w.hudAtReset}${Math.round(runway.atReset)}%`
  return text
}

/**
 * The sci-fi status line: the 5-hour window first (number, 10-cell meter, T- countdown, burn rate,
 * the stop warning when it will hit the limit before reset), then 7D and context, then the crew.
 * `$.ui.status` takes plain text, so the alarm is the ⚠ mark and words, not a color.
 */
export function hudStatusText(usage: UsageView | undefined, samples: UsageSample[], now: number, crew: string | undefined, lang: Lang): string | undefined {
  const parts: string[] = []
  const runway = runwayOf(usage, samples, now)
  if (runway) {
    let five = `${runway.hitsBeforeReset ? '⚠' : '◢'} 5H ${Math.round(runway.percent)}% ${meter(runway.percent, 10)}`
    if (runway.resetIn !== undefined) five += ` ${countdown(runway.resetIn)}`
    const burn = burnText(runway, lang)
    if (burn) five += ` · burn ${burn}`
    parts.push(five)
  }
  const seven = usage?.rateLimits?.find(l => l.kind === 'seven_day')
  if (seven && typeof seven.percentUsed === 'number') parts.push(`7D ${Math.round(seven.percentUsed)}%`)
  const ctxPercent = usage?.context?.percent
  if (typeof ctxPercent === 'number') parts.push(`CTX ${Math.round(ctxPercent)}%`)
  if (crew) parts.push(crew)
  return parts.length ? parts.join(' │ ') : undefined
}

/** The crew part of the status line: the run counts plus the DoD of the runs gated so far. */
export function crewStatusText(runs: RunView[], now: number, boxMs: number, cap: CapView | undefined, lang: Lang): string | undefined {
  const counts = statusText(runs, now, boxMs, cap, lang)
  if (!counts) return undefined
  const gated = runs.filter(r => r.gate?.dod && !r.verdict)
  if (gated.length === 0) return counts
  const sum = gated.reduce((d, r) => {
    const g = r.gate?.dod as Dod
    return { passed: d.passed + g.passed, failed: d.failed + g.failed, inconclusive: d.inconclusive + g.inconclusive, judgment: d.judgment + g.judgment, total: d.total + g.total }
  }, { passed: 0, failed: 0, inconclusive: 0, judgment: 0, total: 0 } as Dod)
  return `${counts}  ${dodText(sum)}`
}

/** The pane's USAGE block as colored rows: big 5H number beside RESET / BURN, the ring, then 7D and CTX. */
export function hudRows(usage: UsageView | undefined, samples: UsageSample[], now: number, lang: Lang, width: number): Seg[][] {
  const w = words(lang)
  const runway = runwayOf(usage, samples, now)
  const rows: Seg[][] = []
  if (!runway) {
    rows.push([{ text: w.hudNoUsage, dim: true }])
  } else {
    const color = runwayLevel(runway)
    const big = bigNumber(runway.percent)
    const bigW = widthOf(big[0]) + 2
    const pad = (text: string) => text + ' '.repeat(Math.max(1, bigW + 3 - widthOf(text)))
    const burn = burnText(runway, lang)
    const side: Seg[][] = [
      [{ text: w.hudWindow, color: 'subtle' }],
      [{ text: `${w.hudReset} `, color: 'subtle' }, { text: runway.resetIn !== undefined ? countdown(runway.resetIn) : '—', color, bold: true }],
      [{ text: `${w.hudBurn}  `, color: 'subtle' }, { text: burn || '—', color: runway.hitsBeforeReset ? 'error' : 'warning' }],
    ]
    big.forEach((line, i) => {
      rows.push([{ text: pad(i === 1 ? `${line} %` : line), color, bold: true }, ...side[i]])
    })
    const [a, b] = ring(runway.percent)
    rows.push([{ text: a.replace(/▱+$/, ''), color }, { text: a.match(/▱*$/)?.[0] ?? '', color: 'subtle' }])
    rows.push([{ text: b.replace(/▱+$/, ''), color }, { text: b.match(/▱*$/)?.[0] ?? '', color: 'subtle' }, { text: `   ${RING_SEGMENTS} seg`, dim: true }])
  }
  const tail: Seg[] = []
  const seven = usage?.rateLimits?.find(l => l.kind === 'seven_day')
  if (seven && typeof seven.percentUsed === 'number') {
    tail.push({ text: `7D  ${Math.round(seven.percentUsed)}% ${meter(seven.percentUsed, 10)}`, color: levelOf(seven.percentUsed) })
  }
  const ctxPercent = usage?.context?.percent
  if (typeof ctxPercent === 'number') {
    if (tail.length) tail.push({ text: '  ' })
    tail.push({ text: 'CTX ', color: 'subtle' }, { text: `${Math.round(ctxPercent)}% ${meter(ctxPercent, 5)}`, color: levelOf(ctxPercent) })
  }
  if (tail.length) rows.push(tail)
  return rows.map(row => clipRow(row, width))
}

/** A row cut to the pane's width, segment by segment. */
export function clipRow(row: Seg[], width: number): Seg[] {
  const out: Seg[] = []
  let used = 0
  for (const seg of row) {
    const room = width - used
    if (room <= 0) break
    const text = widthOf(seg.text) <= room ? seg.text : fitText(seg.text, room)
    out.push({ ...seg, text })
    used += widthOf(text)
  }
  return out
}

/** `━ TITLE ━━━━` across the pane. */
export function rule(title: string, width: number): string {
  return `━ ${title} ${'━'.repeat(Math.max(1, width - widthOf(title) - 3))}`
}

// --- contract viewer: what the commander sent a worker, round by round (`zcrew contract --json`) ---

export type ContractCriterion = { n: number; text: string; proof: string; status?: string; detail?: string }
export type ContractRound = { round: number; runId?: string; at?: number; kind: string; text?: string; truncated?: boolean }
export type ContractView = {
  run: string; version: number; type?: string; objective: string[]; promise: string[]; scope: string[]; doNot: string[]
  verify: string[]; acceptance: ContractCriterion[]; rounds: ContractRound[]; dod?: Dod; gateVerdict?: string
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : [])

/** The `zcrew contract --json` output as the viewer needs it, or undefined when it is not one. */
export function parseContractView(json: unknown): ContractView | undefined {
  const d = parseSnapshot(json)
  if (!d || !Array.isArray(d.rounds)) return undefined
  const last = parseSnapshot(d.lastGate)
  const rounds: ContractRound[] = (d.rounds as unknown[]).map((r, i) => {
    const x = parseSnapshot(r) ?? {}
    return {
      round: typeof x.round === 'number' ? x.round : i + 1,
      ...(x.runId ? { runId: String(x.runId) } : {}),
      ...(typeof x.at === 'number' ? { at: x.at } : {}),
      kind: String(x.kind ?? (i ? 'correction' : 'contract')),
      ...(typeof x.text === 'string' ? { text: x.text } : {}),
      ...(x.truncated === true ? { truncated: true } : {}),
    }
  })
  const acceptance: ContractCriterion[] = (Array.isArray(d.acceptance) ? d.acceptance : []).map((a, i) => {
    const x = parseSnapshot(a) ?? {}
    return {
      n: typeof x.n === 'number' ? x.n : i + 1, text: String(x.text ?? ''), proof: String(x.proof ?? ''),
      ...(typeof x.status === 'string' ? { status: x.status } : {}),
      ...(typeof x.detail === 'string' ? { detail: x.detail } : {}),
    }
  })
  const view: ContractView = {
    run: String(d.run ?? ''), version: typeof d.version === 'number' ? d.version : 1,
    objective: strings(d.objective), promise: strings(d.promise), scope: strings(d.scope), doNot: strings(d.do_not),
    verify: strings(d.verify), acceptance, rounds,
  }
  if (typeof d.type === 'string') view.type = d.type
  const dod = dodOf(last)
  if (dod) view.dod = dod
  if (typeof last?.verdict === 'string') view.gateVerdict = last.verdict
  return view
}

const AC_MARK: Record<string, Seg> = {
  PASS: { text: '✓', color: 'success' }, FAIL: { text: '✗', color: 'error' },
  INCONCLUSIVE: { text: '○', color: 'warning' }, JUDGMENT: { text: '◇', color: 'subtle' },
}

/** The round to show: the one asked for when it exists, else the latest. */
export function pickRound(view: ContractView, round: number | undefined): ContractRound | undefined {
  return view.rounds.find(r => r.round === round) ?? view.rounds[view.rounds.length - 1]
}

/** The contract viewer's rows: OBJECTIVE, PROMISE, TYPE, SCOPE / DO NOT, the DoD (each criterion with its
 *  proof and the gate's verdict), then the chosen round's text, at most `maxText` lines of it. */
export function contractRows(view: ContractView, round: number | undefined, width: number, lang: Lang, maxText = 40): Seg[][] {
  const w = words(lang)
  const rows: Seg[][] = []
  const line = (text: string, seg: Partial<Seg> = {}) => rows.push(clipRow([{ text, ...seg }], width))
  line(rule('OBJECTIVE', width), { color: 'subtle' })
  for (const t of view.objective.length ? view.objective : ['—']) line(t)
  line(rule('PROMISE', width), { color: 'subtle' })
  if (view.promise.length) view.promise.forEach(t => line(t, { color: 'claude' }))
  else line(w.v1, { dim: true })
  rows.push(clipRow([{ text: rule('TYPE', 8), color: 'subtle' }, { text: ` ${view.type ?? '—'}` }], width))
  line(rule('SCOPE / DO NOT', width), { color: 'subtle' })
  for (const t of view.scope) rows.push(clipRow([{ text: '✓ ', color: 'success' }, { text: t }], width))
  for (const t of view.doNot) rows.push(clipRow([{ text: '✗ DO NOT ', color: 'error' }, { text: t }], width))
  const dodHead = view.dod ? ` ${view.dod.passed}/${view.dod.total}` : ` · ${w.notGated}`
  line(rule(`DoD (ACCEPTANCE → PROOF)${dodHead}`, width), { color: 'subtle' })
  for (const ac of view.acceptance) {
    const mark = (ac.status && AC_MARK[ac.status]) || { text: '·', color: 'subtle' }
    rows.push(clipRow([mark, { text: ` ${ac.n} ${ac.text}` }], width))
    const why = ac.status && ac.status !== 'PASS' && ac.detail ? ` · ${ac.status} · ${ac.detail}` : ''
    rows.push(clipRow([{ text: `    proof: ${ac.proof || '—'}`, dim: true }, ...(why ? [{ text: why, color: mark.color }] : [])], width))
  }
  const pick = pickRound(view, round)
  if (pick) {
    const label = pick.round > 1 ? w.correction : w.firstContract
    line(rule(`R${pick.round} · ${label}${pick.runId ? ` · ${pick.runId}` : ''}`, width), { color: 'claude' })
    if (pick.text === undefined) line(w.notKept, { dim: true })
    else {
      const lines = pick.text.split(/\r?\n/)
      lines.slice(0, maxText).forEach(t => line(t.length ? t : ' '))
      if (lines.length > maxText) line(`… ${lines.length - maxText} ${w.moreLines} (zcrew contract ${view.run} --round ${pick.round})`, { dim: true })
      if (pick.truncated) line('… (cut at 64000 characters)', { dim: true })
    }
  }
  return rows
}

// --- glyphs: a terminal font without a symbol draws an empty box or a wrong sign -------------
// (seen in VS Code's terminal on Windows: ◻ as an empty box, ◎ as €). `safe` keeps to symbols in
// the WGL4 set that Windows terminal fonts carry; `ascii` keeps to plain ASCII. Thai text is kept.

export type GlyphMode = 'full' | 'safe' | 'ascii'

const SAFE_GLYPHS: Record<string, string> = {
  '✓': '√', '✅': '√', '✗': '×', '❌': '×', '▶': '►', '◢': '►', '◎': '•', '◇': '◊', '⏸': '…', '↩': '←',
  '⚠': '‼', '◆': '♦', '◼': '■', '◻': '□', '▰': '■', '▱': '□', '━': '─', '┃': '│', '⟳': '→', '↻': '↕',
  '⏱': '·', '◧': '▌', '◷': '·', '✎': '»',
}

const ASCII_GLYPHS: Record<string, string> = {
  '√': 'v', '×': 'x', '►': '>', '•': 'o', '◊': '*', '…': '...', '←': '<', '‼': '!', '♦': '*', '■': '#', '□': '.',
  '─': '-', '│': '|', '→': '>', '↕': 'r', '·': '.', '▌': '|', '»': '>', '▀': '"', '█': '#', '░': '.', '▲': '^',
  '○': 'o', '●': '*', '—': '-', '≈': '~',
}

/** The userConfig `glyphs` value: `auto` (the default) means `safe` on Windows, `full` elsewhere. */
export function glyphModeOf(option: unknown, windows: boolean): GlyphMode {
  if (option === 'full' || option === 'safe' || option === 'ascii') return option
  return windows ? 'safe' : 'full'
}

/** Text with every symbol swapped for one the mode can draw; `full` returns it unchanged. */
export function glyphText(text: string, mode: GlyphMode): string {
  if (mode === 'full' || !text) return text
  let out = ''
  for (const ch of text) {
    const safe = SAFE_GLYPHS[ch] ?? ch
    out += mode === 'ascii' ? (ASCII_GLYPHS[safe] ?? safe) : safe
  }
  return out
}

export function glyphSegs(segs: Seg[], mode: GlyphMode): Seg[] {
  return mode === 'full' ? segs : segs.map(seg => ({ ...seg, text: glyphText(seg.text, mode) }))
}

/** One line for the glyph test: every symbol the mod draws, as the mode draws it. */
export function glyphSample(mode: GlyphMode): string {
  return glyphText('✓ ✗ ▶ ▲ ⏸ ◎ ◇ ↩ ⚠ ◆ ◢ ◼◻ ▰▱ █░ ▀ ●○ ━ ┃ │ ⟳ ↻ ⏱ ◧ ◷ ✎ · — … → ≈', mode)
}

// --- the idle pane: what is worth a look while no worker runs ---------------------------------

/** The last 24 hours of worker tasks in the session folder, from `zcrew stats --days 1 --json` (numbers only). */
export type TodayView = {
  finished: number; firstPass: number; failed: number; unfinished: number; errors: number
  recent: { title: string; status: string; endedAt: number; corrections: number }[]
}

export function todayOf(json: unknown): TodayView | undefined {
  const data = parseSnapshot(json)
  const s = parseSnapshot(data?.summary)
  if (!data || !s) return undefined
  const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0)
  const tasks = Array.isArray(data.tasks) ? (data.tasks as unknown[]) : []
  const recent = tasks
    .map(t => parseSnapshot(t))
    .filter((t): t is Record<string, unknown> => !!t && TERMINAL.has(String(t.status ?? '')))
    .map(t => ({ title: String(t.title ?? '').split('\n')[0], status: String(t.status), endedAt: n(t.ended_ms), corrections: n(t.corrections) }))
    .sort((a, b) => b.endedAt - a.endedAt)
    .slice(0, 3)
  return { finished: n(s.finished), firstPass: n(s.first_pass), failed: n(s.failed), unfinished: n(s.unfinished), errors: n(s.errors), recent }
}

/** The idle block: today's totals in one row, then the last three tasks with how they ended. */
export function idleRows(today: TodayView | undefined, now: number, lang: Lang, width: number): Seg[][] {
  const th = lang === 'th'
  if (!today) return [[{ text: th ? 'ยังไม่มีสถิติ 24 ชม.ล่าสุด' : 'no stats for the last 24 hours yet', dim: true }]]
  if (today.finished === 0 && today.unfinished === 0) {
    return [[{ text: th ? 'ไม่มีงานของช่างในโฟลเดอร์นี้ใน 24 ชม.' : 'no worker tasks in this folder in 24 hours', dim: true }]]
  }
  const pct = today.finished ? Math.round(100 * today.firstPass / today.finished) : 0
  const rows: Seg[][] = [[
    { text: th ? 'เสร็จ ' : 'done ', color: 'subtle' }, { text: String(today.finished), bold: true },
    { text: th ? ' · ผ่านรอบแรก ' : ' · first pass ', color: 'subtle' }, { text: `${pct}%`, color: levelOf(100 - pct), bold: true },
    { text: th ? ' · ล้ม ' : ' · failed ', color: 'subtle' }, { text: String(today.failed), color: today.failed ? 'error' : undefined, bold: true },
  ]]
  for (const t of today.recent) {
    const ok = t.status === 'completed'
    const tail = ` ${agoText(now - t.endedAt, lang)}${t.corrections ? ` · R${t.corrections + 1}` : ''}`
    rows.push([
      { text: ok ? '✓ ' : '✗ ', color: ok ? 'success' : 'error' },
      { text: fitText(t.title || '-', Math.max(8, width - widthOf(tail) - 3)) },
      { text: tail, dim: true },
    ])
  }
  return rows
}

// --- worker quota: what each worker has left, from `zcrew quota --json` --------------------------
// The command reads the providers (a network call), so the mod asks for it rarely. Per worker it names the
// window with the least left (`remaining_pct`, `reset_ms`): those are drawn, never `windows`.

export const QUOTA_LOW_PERCENT = 20 // this much left or less reads as a warning
export const QUOTA_OLD_MS = 60 * 60_000 // a reading this much older than the command's own time gets a `~`

export type QuotaState = 'ok' | 'out' | 'unknown'

/** One worker as `zcrew quota --json` reports it: the window with the least left, when that was read, and the command's note. */
export type QuotaWorker = {
  id: string
  state: QuotaState
  /** Percent left (`ok` only). */
  remainingPct?: number
  /** When the window resets, epoch ms, when the command knows it. */
  resetsAt?: number
  /** When the provider was last read, epoch ms, when the command knows it. */
  readAt?: number
  /** `no_key`, `key_refused`, `unreachable`, `no_data` or `stale`, when the command says why. */
  note?: string
}

/** The `zcrew quota --json` output as the row needs it: the command's own time and its workers, in its order. */
export type QuotaView = { at: number; workers: QuotaWorker[] }

const QUOTA_STATES = new Set(['ok', 'out', 'unknown'])
// `null` and a missing field both mean "not known"; anything but a finite number is a malformed shape
const optionalMs = (value: unknown): number | undefined | 'bad' =>
  (value === undefined || value === null ? undefined : typeof value === 'number' && Number.isFinite(value) ? value : 'bad')

/**
 * The `zcrew quota --json` output as a view. Anything but the command's shape is undefined, so a
 * zcrew that prints something else draws no row rather than a wrong one: no `at`, no list, an
 * empty list, a worker without an id or with a state this mod does not know, an `ok` without a
 * percent, a time or a percent that is not a number or null.
 */
export function quotaOf(json: unknown): QuotaView | undefined {
  const data = parseSnapshot(json)
  const at = data?.at
  if (!data || typeof at !== 'number' || !Number.isFinite(at) || !Array.isArray(data.workers) || data.workers.length === 0) return undefined
  const workers: QuotaWorker[] = []
  for (const entry of data.workers) {
    const w = parseSnapshot(entry)
    const state = String(w?.state ?? '')
    if (!w || typeof w.id !== 'string' || w.id.length === 0 || !QUOTA_STATES.has(state)) return undefined
    const pct = w.remaining_pct
    const resetsAt = optionalMs(w.reset_ms)
    const readAt = optionalMs(w.read_ms)
    if (resetsAt === 'bad' || readAt === 'bad') return undefined
    // only `ok` has a percent to draw; `out` and `unknown` carry null, or the number, which is not kept
    if (pct !== undefined && pct !== null && (typeof pct !== 'number' || !Number.isFinite(pct))) return undefined
    if (state === 'ok' && typeof pct !== 'number') return undefined
    const worker: QuotaWorker = { id: w.id, state: state as QuotaState }
    if (state === 'ok') worker.remainingPct = pct as number
    if (resetsAt !== undefined) worker.resetsAt = resetsAt
    if (readAt !== undefined) worker.readAt = readAt
    if (typeof w.note === 'string' && w.note.length > 0) worker.note = w.note
    workers.push(worker)
  }
  return { at, workers }
}

const QUOTA_NAME: Record<string, string> = { glm: 'GLM', codex: 'Codex', agy: 'agy' }
const QUOTA_DAY = { th: ['อา.', 'จ.', 'อ.', 'พ.', 'พฤ.', 'ศ.', 'ส.'], en: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] } as const

/** When a window resets: `12:15`, with the weekday in front when that is more than a day ahead of the reading. */
function quotaResetText(reset: number, at: number, lang: Lang): string {
  return (reset - at > 24 * 60 * 60_000 ? `${QUOTA_DAY[lang][new Date(reset).getDay()]} ` : '') + clockOf(reset)
}

/**
 * One worker of the quota row. `ok`: `GLM เหลือ 62%`, rounded down, a warning at QUOTA_LOW_PERCENT
 * or less, `~` in front of a number read more than QUOTA_OLD_MS before the command's own time.
 * `out`: `agy หมด รีเซ็ต 12:15` in the error colour, without the reset when it is not known.
 * `unknown`: `agy ไม่ทราบ` dim; a key that is refused or missing says so instead.
 */
export function quotaWorkerSegs(worker: QuotaWorker, at: number, lang: Lang): Seg {
  const w = words(lang)
  const name = QUOTA_NAME[worker.id] ?? worker.id
  if (worker.state === 'ok') {
    const percent = Math.max(0, Math.min(100, Math.floor(worker.remainingPct ?? 0)))
    const old = worker.readAt !== undefined && at - worker.readAt > QUOTA_OLD_MS
    const text = lang === 'th' ? `${name} ${w.quotaLeft} ${old ? '~' : ''}${percent}%` : `${name} ${old ? '~' : ''}${percent}% ${w.quotaLeft}`
    return { text, ...(percent <= QUOTA_LOW_PERCENT ? { color: 'warning' } : {}) }
  }
  if (worker.state === 'out') {
    const reset = worker.resetsAt === undefined ? '' : lang === 'th' ? ` ${w.quotaReset} ${quotaResetText(worker.resetsAt, at, lang)}` : `, ${w.quotaReset} ${quotaResetText(worker.resetsAt, at, lang)}`
    return { text: `${name} ${w.quotaOut}${reset}`, color: 'error' }
  }
  const text = worker.note === 'key_refused' ? `${name} ${w.quotaKeyRefused}` : worker.note === 'no_key' ? `${name} ${w.quotaNoKey}` : `${name} ${w.quotaUnknown}`
  return { text, dim: true }
}

/** The pane's quota row: the workers in the command's order joined by ` · `, then dim the time the command read them. */
export function quotaSegs(view: QuotaView, lang: Lang): Seg[] {
  const row: Seg[] = []
  view.workers.forEach((worker, i) => {
    if (i > 0) row.push({ text: ' · ', color: 'subtle' })
    row.push(quotaWorkerSegs(worker, view.at, lang))
  })
  row.push({ text: ` (${clockOf(view.at)})`, dim: true })
  return row
}

/** quotaSegs in rows of at most `width`: a narrow pane starts a new row between two workers rather than cut one off. */
export function quotaRows(view: QuotaView, lang: Lang, width: number): Seg[][] {
  const rows: Seg[][] = [[]]
  let used = 0
  let gap: Seg | undefined
  for (const seg of quotaSegs(view, lang)) {
    if (seg.text === ' · ') {
      gap = seg
      continue
    }
    const size = (gap ? widthOf(gap.text) : 0) + widthOf(seg.text)
    if (used > 0 && used + size > width) {
      rows.push([])
      used = 0
      gap = undefined
    }
    let text = used > 0 ? seg.text : seg.text.trimStart()
    while (used === 0 && widthOf(text) > width) { // one worker alone is too wide: break it at a space
      let cut = text.lastIndexOf(' ')
      while (cut > 0 && widthOf(text.slice(0, cut)) > width) cut = text.lastIndexOf(' ', cut - 1)
      if (cut <= 0) break
      rows[rows.length - 1].push({ ...seg, text: text.slice(0, cut) })
      rows.push([])
      text = text.slice(cut + 1)
    }
    rows[rows.length - 1].push(...(gap ? [gap] : []), { ...seg, text })
    used += (gap ? widthOf(gap.text) : 0) + widthOf(text)
    gap = undefined
  }
  return rows
}

// --- runs that wait for the commander's verdict -------------------------------------------------
// A finished run leaves the board only when Claude records `zcrew gate RUN --accept/--reject` or calls
// agent-close. The first wake can be missed (Claude busy, or it reviewed without recording), so the
// card would wait for the rest of the session: the mod reminds Claude again, shows how long the run has
// waited, and calls it stale after REVIEW_STALE_MS so the person can act on it.

export const REVIEW_NUDGE_MS = 15 * 60_000 // a reminder after this long without a verdict
export const REVIEW_NUDGES = 2 // reminders per run, at most
export const REVIEW_STALE_MS = 2 * 60 * 60_000 // after this long the card says it is stale

/** A finished run Claude was woken for and that still has no verdict: passed the gate, or failed it. */
export function waitsForVerdict(run: RunView, now: number, boxMs: number): boolean {
  if (run.verdict || run.woke !== true || run.endedAt === undefined) return false
  const stage = stageOf(run, now, boxMs)
  return stage === 'review' || (stage === 'attention' && run.status === 'completed' && !run.stalled)
}

export function isStaleReview(run: RunView, now: number, boxMs: number): boolean {
  return waitsForVerdict(run, now, boxMs) && now - (run.endedAt ?? now) >= REVIEW_STALE_MS
}

/** `23 นาที · ` while a run waits for its verdict, `ค้าง 2 ชม. · ` once stale; empty otherwise. */
export function waitText(run: RunView, now: number, lang: Lang): string {
  if (run.verdict || run.endedAt === undefined || run.woke !== true || run.status !== 'completed') return ''
  const waited = now - run.endedAt
  const w = words(lang)
  if (waited >= REVIEW_STALE_MS) return `${w.stale} ${Math.floor(waited / 3_600_000)} ${w.hours} · `
  return waited >= 60_000 ? `${minutes(waited)} ${lang === 'th' ? 'นาที' : 'min'} · ` : ''
}

/** The runs a reminder is due for: still waiting, not stale, under REVIEW_NUDGES reminders, the last one long enough ago. */
export function nudgeDue(runs: RunView[], now: number, boxMs: number, everyMs = REVIEW_NUDGE_MS): RunView[] {
  return runs.filter(run => waitsForVerdict(run, now, boxMs)
    && !isStaleReview(run, now, boxMs) // a stale card is the person's now: no prompt after a resumed session
    && (run.nudges ?? 0) < REVIEW_NUDGES
    && now - (run.nudgedAt ?? run.endedAt ?? now) >= everyMs)
}

/** The reminder prompt (English: it is for the model): every waiting run, and how to close each. */
export function nudgeMessage(waiting: RunView[], now: number, others = 0): string {
  const lines = ['[zcrew] These worker runs finished but still wait for your decision; the user sees them as waiting until you record one:']
  for (const run of waiting) {
    const gate = run.worker === 'codex' ? 'zcrew cx gate' : 'zcrew gate'
    // `zcrew gate` resolves any run of the thread, so each run is told to record under the id Claude
    // knows it by: its own, or for a Codex round the base its record is named after
    const id = run.worker === 'codex' ? recordIdOf(run) : run.runId
    const state = run.gate ? `gate MECHANICAL ${run.gate.mechanical}${run.gate.dod ? `, ${dodText(run.gate.dod)}` : ''}` : 'gate not run yet'
    lines.push(`- ${run.runId} "${run.title}": waiting ${minutes(now - (run.endedAt ?? now))} min; ${state}. Record it: \`${gate} ${id} --accept "..."\` or \`--reject "..."\`.`)
  }
  if (others > 0) lines.push(`(${others} more finished run(s) also wait for your decision.)`)
  lines.push('If you already reviewed one, record the verdict now. If you are dropping one, call agent-close on it. If one is not yours to decide, tell the user.')
  return lines.join('\n')
}
