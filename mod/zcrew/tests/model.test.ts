import { describe, expect, test } from 'claude-code/testing'

import type { RunView } from '../types'
import type { QuotaView, Seg, UsageSample, UsageView } from '../hooks/model'
import {
  BURN_WINDOW_MS, QUOTA_LOW_PERCENT, QUOTA_OLD_MS, addSample, bigNumber, burnRate, clockOf, contractRows, countdown, crewStatusText, dodMarks, dodOf, dodText, hudRows, hudStatusText,
  REVIEW_NUDGE_MS, REVIEW_NUDGES, REVIEW_STALE_MS, isStaleReview, nudgeDue, nudgeMessage, waitText, waitsForVerdict,
  glyphModeOf, glyphSample, glyphSegs, glyphText, idleRows, parseContractView, pickRound, ring, runwayOf, todayOf, widthOf,
} from '../hooks/model'
import {
  BACKGROUND_GRACE_MS, OBSERVE_ERRORS_TO_FAIL, CONTEXT_WARN_PERCENT, STALL_MS, activityOf, agoText, bandLines, bandRows, bandVisible, boxFromConfig, boxOf, capText,
  chromeText, contextCrossed, contextPercent, contextText, detailOf, failureLabel, fitPath, fitText, gateSummary, iconOf, isStalled, levelOf, liveJobs, liveOf, liveTotals, mergeCodex, meter,
  notifyText, observeError, paneSections, parseFailure, parseSnapshot, queueReason, quotaOf, quotaRows, quotaSegs, recordIdAtStart, recordIdOf, slots, slotSquares, stageColor, stageOf, statusText, titleOf,
  turnOver, usageText, verdictFor, wakeMessage,
} from '../hooks/model'

const BOX = 20 * 60_000
const NOW = 10_000_000

function run(over: Partial<RunView>): RunView {
  return { runId: 'run_1', title: 'Hero section', status: 'running', tools: [], startedAt: NOW - 5 * 60_000, round: 0, ...over }
}

describe('model', () => {
  test('titles come from OBJECTIVE', () => {
    expect(titleOf('OBJECTIVE\nAdd the hero section.\n\nSCOPE\n- `src/**`')).toBe('Add the hero section.')
    expect(titleOf('## OBJECTIVE:\n\n- Fix tax rounding')).toBe('Fix tax rounding')
    expect(titleOf('You are the implementer. Do X')).toBe('You are the implementer. Do X')
    expect(titleOf('x'.repeat(80)).length).toBe(48)
  })

  test('snapshots parse from text or objects', () => {
    expect(parseSnapshot('{"runId":"r","status":"running"}')?.status).toBe('running')
    expect(parseSnapshot({ status: 'completed' })?.status).toBe('completed')
    expect(parseSnapshot('not json')).toBeUndefined()
    expect(parseSnapshot('[1]')).toBeUndefined()
  })

  test('stages order attention before progress', () => {
    expect(stageOf(run({}), NOW, BOX)).toBe('running')
    expect(stageOf(run({ runningSince: NOW - 18 * 60_000 }), NOW, BOX)).toBe('near')
    expect(stageOf(run({ status: 'completed' }), NOW, BOX)).toBe('review')
    expect(stageOf(run({ status: 'completed', gate: { mechanical: 'FAIL', summary: 'x' } }), NOW, BOX)).toBe('attention')
    expect(stageOf(run({ status: 'failed' }), NOW, BOX)).toBe('attention')
    expect(stageOf(run({ status: 'completed', verdict: 'accept' }), NOW, BOX)).toBe('accepted')
    expect(stageOf(run({ status: 'completed', verdict: 'closed' }), NOW, BOX)).toBe('closed') // put away without a verdict of pass or fail
    expect(stageOf(run({ status: 'completed', verdict: 'reject' }), NOW, BOX)).toBe('rejected')
  })

  test('activity in plain words', () => {
    expect(activityOf({ tools: ['Bash'], status: 'running' }, 'th')).toBe('กำลังรันคำสั่ง')
    expect(activityOf({ tools: ['Read', 'Edit'], status: 'running' }, 'en')).toBe('editing files')
    expect(activityOf({ tools: [], status: 'queued' }, 'en')).toBe('queued')
    expect(activityOf({ tools: [], status: 'stopping' }, 'en')).toBe('stopping to report')
  })

  test('band: summary first, then only what needs someone', () => {
    const runs = [
      run({ runId: 'a', title: 'Hero' }),
      run({ runId: 'b', title: 'Footer', status: 'completed', gate: { mechanical: 'FAIL', summary: 'verify: npm test -> exit 1' } }),
      run({ runId: 'c', title: 'Nav', status: 'completed', verdict: 'accept' }),
    ]
    const lines = bandLines(runs, NOW, BOX, 'en', 3)
    expect(lines[0]).toBe('zcrew  ▶ 1 working · ✗ 1 needs you · ✓ 1 accepted')
    expect(lines[1]).toContain('✗ Footer — gate failed: verify: npm test -> exit 1')
    expect(lines.length).toBe(2) // the running Hero is counted, not listed
    expect(bandLines(runs, NOW, BOX, 'en', 1).length).toBe(1)
  })

  test('band: all done, then gone after it lingers', () => {
    const done = [run({ status: 'completed', verdict: 'accept', endedAt: NOW - 1000 })]
    expect(bandLines(done, NOW, BOX, 'th', 3)).toEqual(['zcrew  ✓ เสร็จหมด 1 งาน'])
    expect(bandVisible(done, NOW)).toBe(true)
    expect(bandVisible(done, NOW + 3 * 60_000)).toBe(false)
    expect(bandVisible([], NOW)).toBe(false)
    expect(statusText(done, NOW + 3 * 60_000, BOX)).toBeUndefined()
    expect(statusText([run({}), run({ runId: 'b', status: 'completed' })], NOW, BOX)).toBe('▶ 1 ทำอยู่  ◎ 1 รอตรวจ')
  })

  test('gate summary and wake message', () => {
    const gate = gateSummary({ mechanical: 'FAIL', checks: [
      { name: 'scope', status: 'PASS', detail: 'ok' },
      { name: 'verify', status: 'FAIL', detail: 'npm test -> exit 1' },
    ] })
    expect(gate).toEqual({ mechanical: 'FAIL', summary: 'verify: npm test -> exit 1' })
    expect(gateSummary({})).toBeUndefined()
    const text = wakeMessage([run({ status: 'completed', endedAt: NOW, gate })], NOW)
    expect(text).toContain('[zcrew]')
    expect(text).toContain('run_1 "Hero section": completed after 5 min; gate MECHANICAL FAIL (verify: npm test -> exit 1).')
    expect(wakeMessage([run({ status: 'failed', endedAt: NOW })], NOW)).toContain('gate not run')
  })

  test('time box from config, project first', () => {
    expect(boxFromConfig(['{"wrapUpSeconds": 600}', '{"wrapUpSeconds": 900}'])).toBe(600_000)
    expect(boxFromConfig([undefined, '{"wrapUpSeconds": 900}'])).toBe(900_000)
    expect(boxFromConfig(['{"wrapUpSeconds": 0}'])).toBe(1_200_000)
    expect(boxFromConfig([])).toBe(1_200_000)
  })
})

describe('failure causes', () => {
  const quota = { kind: 'quota', message: 'GLM quota used up for the 5h window', advice: 'Wait for the window to reset.', resetsAt: '15:00' }

  test('parseFailure accepts only a well-formed failure', () => {
    expect(parseFailure({ failure: quota })).toEqual(quota)
    expect(parseFailure({ failure: { kind: 'other', message: 'boom', advice: 'check it' } })).toEqual({ kind: 'other', message: 'boom', advice: 'check it' })
    expect(parseFailure({ failure: { kind: 'other', message: 'boom', advice: 'check it', resetsAt: 15 } })).toEqual({ kind: 'other', message: 'boom', advice: 'check it' })
    expect(parseFailure({ failure: 'junk' })).toBeUndefined()
    expect(parseFailure({ failure: { kind: 1, message: 'boom', advice: 'check it' } })).toBeUndefined()
    expect(parseFailure({})).toBeUndefined()
    expect(parseFailure(undefined)).toBeUndefined()
  })

  test('failure labels in both languages, quota reset only when known', () => {
    expect(failureLabel(quota, 'th')).toBe('โควต้า GLM หมด · รีเซ็ต 15:00')
    expect(failureLabel(quota, 'en')).toBe('GLM quota used up · resets 15:00')
    expect(failureLabel({ ...quota, resetsAt: undefined }, 'th')).toBe('โควต้า GLM หมด')
    expect(failureLabel({ ...quota, resetsAt: undefined }, 'en')).toBe('GLM quota used up')
    expect(failureLabel({ kind: 'concurrency', message: 'm', advice: 'a' }, 'th')).toBe('worker เกินโควต้าพร้อมกัน (1302)')
    expect(failureLabel({ kind: 'concurrency', message: 'm', advice: 'a' }, 'en')).toBe('too many workers at once (1302)')
    expect(failureLabel({ kind: 'overload', message: 'm', advice: 'a' }, 'th')).toBe('z.ai ขัดข้อง')
    expect(failureLabel({ kind: 'network', message: 'm', advice: 'a' }, 'en')).toBe('z.ai error')
    expect(failureLabel({ kind: 'model_timeout', message: 'm', advice: 'a' }, 'th')).toBe('โมเดลไม่ตอบ')
    expect(failureLabel({ kind: 'model_timeout', message: 'm', advice: 'a' }, 'en')).toBe('model timed out')
    expect(failureLabel({ kind: 'app_server_exited', message: 'm', advice: 'a' }, 'th')).toBe('ZCode app-server ล่ม')
    expect(failureLabel({ kind: 'app_server_exited', message: 'm', advice: 'a' }, 'en')).toBe('ZCode app-server died')
    expect(failureLabel({ kind: 'run_lost', message: 'm', advice: 'a' }, 'th')).toBe('run หาย (bridge restart)')
    expect(failureLabel({ kind: 'run_lost', message: 'm', advice: 'a' }, 'en')).toBe('run lost (bridge restart)')
    expect(failureLabel({ kind: 'timed_out', message: 'm', advice: 'a' }, 'th')).toBe('หมดเวลา')
    expect(failureLabel({ kind: 'timed_out', message: 'm', advice: 'a' }, 'en')).toBe('timed out')
    expect(failureLabel({ kind: 'other', message: 'm', advice: 'a' }, 'th')).toBe('ล้ม')
    expect(failureLabel({ kind: 'other', message: 'm', advice: 'a' }, 'en')).toBe('failed')
    expect(failureLabel({ kind: 'surprise', message: 'm', advice: 'a' }, 'th')).toBe('ล้ม') // unknown kinds fall back
    expect(failureLabel({ kind: 'surprise', message: 'm', advice: 'a' }, 'en')).toBe('failed')
  })

  test('an unknown run is lost at once; other observe errors fail on the 3rd', () => {
    expect(observeError('run not found: run_e1f80bc58dcd4b3caf2f2509f17b7bc7', 1)).toEqual({
      failed: true,
      failure: {
        kind: 'run_lost', message: 'run not found: run_e1f80bc58dcd4b3caf2f2509f17b7bc7',
        advice: 'The bridge no longer knows this run (bridge restart); check the worktree, then start a new run.',
      },
    })
    expect(observeError('Session not found: run_1', 1).failed).toBe(true)
    expect(observeError('error code: run_not_found', 1).failed).toBe(true)
    expect(observeError('MCP error: connection closed', 1).failed).toBe(false) // transient: watch on
    expect(observeError('MCP error: connection closed', 2).failed).toBe(false)
    const third = observeError('MCP error: connection closed', OBSERVE_ERRORS_TO_FAIL)
    expect(third.failed).toBe(true)
    if (third.failed) {
      expect(third.failure.kind).toBe('other')
      expect(third.failure.advice).toBe('agent-observe kept failing; check the run with agent-observe yourself.')
    }
    const clipped = observeError('x'.repeat(300), OBSERVE_ERRORS_TO_FAIL)
    expect(clipped.failed && clipped.failure.message.length).toBe(160) // the message is capped
  })

  test('the wake message names the failure, its advice, and the quota line', () => {
    const text = wakeMessage([run({ status: 'failed', endedAt: NOW, failure: quota })], NOW)
    expect(text).toContain('run_1 "Hero section": failed after 5 min: GLM quota used up for the 5h window; gate not run')
    expect(text).toContain('  Wait for the window to reset.')
    expect(text).toContain('  Tell the user now, in their language: the GLM quota is used up and resets at 15:00; they can reset it themselves.')
    const unknownReset = wakeMessage([run({ status: 'failed', endedAt: NOW, failure: { ...quota, resetsAt: undefined } })], NOW)
    expect(unknownReset).toContain('  Tell the user now, in their language: the GLM quota is used up; they can reset it themselves.')
    const lost = wakeMessage([run({
      status: 'failed', endedAt: NOW,
      failure: { kind: 'run_lost', message: 'run not found: run_1', advice: 'The bridge no longer knows this run (bridge restart); check the worktree, then start a new run.' },
    })], NOW)
    expect(lost).toContain('failed after 5 min: run not found: run_1')
    expect(lost).toContain('  The bridge no longer knows this run (bridge restart); check the worktree, then start a new run.')
    expect(lost).not.toContain('Tell the user') // only quota says that
    expect(wakeMessage([run({ status: 'completed', endedAt: NOW })], NOW)).not.toContain('Tell the user') // no failure: unchanged shape
  })

  test('the notification and the band label the failure instead of the bare word', () => {
    const failed = run({ status: 'failed', endedAt: NOW, failure: quota })
    expect(notifyText([failed], 'th')).toBe('❌ Hero section — โควต้า GLM หมด · รีเซ็ต 15:00')
    expect(notifyText([failed], 'en')).toBe('❌ Hero section — GLM quota used up · resets 15:00')
    expect(notifyText([run({ status: 'failed', endedAt: NOW })], 'en')).toBe('❌ Hero section — failed') // no failure: the bare word stays
    expect(bandLines([failed], NOW, BOX, 'th', 3)[1]).toBe('  ✗ Hero section — โควต้า GLM หมด · รีเซ็ต 15:00')
    expect(bandLines([failed], NOW, BOX, 'en', 3)[1]).toBe('  ✗ Hero section — GLM quota used up · resets 15:00')
  })
})

describe('a run\'s own time box', () => {
  const hour = run({ boxMs: 60 * 60_000, runningSince: NOW - 25 * 60_000 })

  test('boxOf prefers the run\'s box, else the default', () => {
    expect(boxOf(hour, BOX)).toBe(60 * 60_000)
    expect(boxOf(run({ boxMs: 0 }), BOX)).toBe(BOX)
    expect(boxOf(run({ boxMs: -1 }), BOX)).toBe(BOX)
    expect(boxOf(run({}), BOX)).toBe(BOX)
  })

  test('25 min of a 60-min box is running, not near; the default box still flags it', () => {
    expect(stageOf(hour, NOW, BOX)).toBe('running')
    expect(stageOf(run({ runningSince: NOW - 25 * 60_000 }), NOW, BOX)).toBe('near')
    expect(detailOf(hour, NOW, BOX, 'en')).toBe('25/60 min · thinking')
    expect(detailOf(hour, NOW, BOX, 'th')).toBe('25/60 นาที · กำลังคิด')
  })
})

describe('background jobs', () => {
  test('only live jobs count', () => {
    expect(liveJobs([
      { taskId: 'a', status: 'running', description: 'npm run dev' },
      { taskId: 'b', status: 'completed', description: 'npm test' },
      { status: 'running' },
    ])).toEqual([{ taskId: 'a', description: 'npm run dev' }])
    expect(liveJobs(undefined)).toEqual([])
  })

  test('a run held open by background jobs is flagged, then counts as over', () => {
    const held = run({ status: 'background', background: [{ taskId: 'a', description: 'npm run dev' }], backgroundSince: NOW - 10_000 })
    expect(stageOf(held, NOW, BOX)).toBe('attention')
    expect(detailOf(held, NOW, BOX, 'en')).toBe('done, but background jobs still run 1')
    expect(turnOver(held, NOW)).toBe(false)
    expect(turnOver(held, NOW - 10_000 + BACKGROUND_GRACE_MS)).toBe(true)
    expect(turnOver(run({}), NOW)).toBe(false)
    expect(turnOver(run({ status: 'completed' }), NOW)).toBe(true)
  })

  test('the wake message says how to stop them', () => {
    const held = run({ status: 'background', endedAt: NOW, background: [{ taskId: 'a', description: 'npm run dev' }] })
    const text = wakeMessage([held], NOW)
    expect(text).toContain('background job(s) still run and keep the run open: a (npm run dev)')
    expect(text).toContain('"action": "cancel-background", "taskId": "<id>"')
  })
})

describe('queue, stall and capacity', () => {
  test('queue reason comes from the lease blockers', () => {
    const snap = (lease: unknown) => ({ resourceLease: lease })
    expect(queueReason(snap({ acquired: false, blockers: [{ key: 'zcrew:worker-slot:2' }, { key: 'other' }] }))).toBe('slot')
    expect(queueReason(snap({ acquired: false, blockers: [{ key: 'C:/work/site' }] }))).toBe('folder')
    expect(queueReason(snap({ acquired: true, blockers: [{ key: 'zcrew:worker-slot:2' }] }))).toBeUndefined()
    expect(queueReason(snap({ acquired: false, blockers: [] }))).toBeUndefined()
    expect(queueReason({})).toBeUndefined()
    expect(queueReason(undefined)).toBeUndefined()
  })

  test('a run stalls after 30 min of silence while running', () => {
    expect(isStalled(run({ lastChangeAt: NOW - STALL_MS }), NOW)).toBe(true)
    expect(isStalled(run({ lastChangeAt: NOW - 29 * 60_000 }), NOW)).toBe(false)
    expect(isStalled(run({ status: 'queued', lastChangeAt: NOW - 31 * 60_000 }), NOW)).toBe(false)
    expect(isStalled(run({}), NOW)).toBe(false)
  })

  test('cap text in both languages, backoff flagged', () => {
    expect(capText({ used: 2, cap: 5, configured: 5, backoff: false }, 'th')).toBe('◼◼◻◻◻ 2/5')
    expect(capText({ used: 2, cap: 5, configured: 5, backoff: false }, 'en')).toBe('◼◼◻◻◻ 2/5')
    expect(capText({ used: 1, cap: 2, configured: 5, backoff: true }, 'th')).toBe('◼◻ 1/2 ⚠1302')
    expect(capText({ used: 1, cap: 2, configured: 5, backoff: true }, 'en')).toBe('◼◻ 1/2 ⚠1302')
  })

  test('band counts queued runs, lists them, and appends the cap with slot dots', () => {
    const lines = bandLines(
      [run({ runId: 'a', title: 'Hero' }), run({ runId: 'q', title: 'Nav', status: 'queued', queue: 'slot' })],
      NOW, BOX, 'th', 3, { used: 2, cap: 5, configured: 5, backoff: false },
    )
    expect(lines[0]).toBe('zcrew  ▶ 1 ทำอยู่ · ⏸ 1 รอคิว   ◼◼◻◻◻ 2/5')
    expect(lines[1]).toBe('  ⏸ Nav — รอคิว (เต็มเพดาน)')
    expect(bandLines([run({ runId: 'q', title: 'Nav', status: 'queued', queue: 'folder' })], NOW, BOX, 'en', 3))
      .toEqual(['zcrew  ⏸ 1 queued', '  ⏸ Nav — waiting for the folder'])
    expect(bandLines([run({ runId: 'q', title: 'Nav', status: 'queued' })], NOW, BOX, 'en', 3))
      .toEqual(['zcrew  ⏸ 1 queued', '  ⏸ Nav — queued'])
  })

  test('status line counts queued and carries the cap', () => {
    const queued = run({ runId: 'q', status: 'queued', queue: 'slot' })
    expect(statusText([run({ runId: 'a' }), queued], NOW, BOX, { used: 2, cap: 5, configured: 5, backoff: false }, 'en'))
      .toBe('▶ 1 working  ⏸ 1 queued  ◼◼◻◻◻ 2/5')
    expect(statusText([run({ runId: 'a' }), queued], NOW, BOX)).toBe('▶ 1 ทำอยู่  ⏸ 1 รอคิว')
  })

  test('a stalled run draws as attention and wakes with STALLED', () => {
    const stalled = run({ stalled: true, lastChangeAt: NOW - 35 * 60_000, endedAt: NOW })
    expect(stageOf(stalled, NOW, BOX)).toBe('attention')
    expect(iconOf(stalled, NOW, BOX)).toBe('✗')
    expect(detailOf(stalled, NOW, BOX, 'th')).toBe('เงียบ 35 นาที')
    expect(detailOf(stalled, NOW, BOX, 'en')).toBe('silent 35 min')
    expect(turnOver(stalled, NOW)).toBe(true)
    expect(wakeMessage([stalled], NOW))
      .toContain('run_1 "Hero section": STALLED, no worker activity for 35 min. Check it with agent-observe, then cancel it (agent-control) and start it again.')
  })

  test('band rows carry stage colors, dim details and the cap dots', () => {
    const cap = { used: 2, cap: 5, configured: 5, backoff: false }
    const runs = [
      run({ runId: 'w', title: 'Work' }),
      run({ runId: 'q', title: 'Nav', status: 'queued', queue: 'slot' }),
      run({ runId: 's', title: 'Migrate', stalled: true, lastChangeAt: NOW - 35 * 60_000, endedAt: NOW }),
    ]
    const rows = bandRows(runs, NOW, BOX, 'en', 3, cap)
    const head = rows[0]
    expect(head.find(s => s.text.startsWith('▶'))?.color).toBe('claude')
    expect(head.find(s => s.text.startsWith('⏸'))?.color).toBe('subtle')
    expect(head.find(s => s.text.startsWith('✗'))?.color).toBe('error')
    expect(head.filter(s => /^[◼◻]+$/.test(s.text))).toEqual([
      { text: '◼◼', color: 'success' }, { text: '◻◻◻', color: 'subtle' },
    ])
    const byTitle = (word: string): Seg[] | undefined => rows.find(r => r.some(s => s.text === word))
    expect(byTitle('Migrate')?.find(s => s.text === '✗ ')?.color).toBe('error')
    expect(byTitle('Migrate')?.find(s => s.dim)?.text).toBe('silent 35 min')
    expect(byTitle('Nav')?.find(s => s.text === '⏸ ')?.color).toBe('subtle')
    expect(byTitle('Nav')?.find(s => s.dim)?.text).toBe('queued (worker cap full)')
  })

  test('a review row is a suggestion; backoff squares and the marker warn', () => {
    const review = bandRows([run({ runId: 'r', status: 'completed', gate: { mechanical: 'PASS', summary: '' } })], NOW, BOX, 'en', 3)
    expect(review[0].find(s => s.text.startsWith('◎'))?.color).toBe('suggestion')
    expect(review[1].find(s => s.text === '◎ ')?.color).toBe('suggestion')
    const backoff = bandRows([run({ runId: 'a' })], NOW, BOX, 'th', 3, { used: 1, cap: 2, configured: 5, backoff: true })
    expect(backoff[0].filter(s => /^[◼◻]+$/.test(s.text))).toEqual([
      { text: '◼', color: 'warning' }, { text: '◻', color: 'subtle' },
    ])
    expect(backoff[0].find(s => s.text === ' ⚠1302')).toEqual({ text: ' ⚠1302', color: 'warning' })
  })
})

describe('codex runs', () => {
  const ID = 'codex_20261107101500_ab12'
  const cxEntry = (over: Record<string, unknown> = {}) => ({
    runId: ID, worker: 'codex', threadId: 'th_9', jobId: 'task-7', cwd: 'C:\\repo',
    title: 'Fix the gate', status: 'running', startedAt: NOW - 10 * 60_000, roundStartedAt: NOW - 5 * 60_000,
    endedAt: null, round: 1, report: `C:\\repo\\.cx\\${ID}.report.md`, verdict: null, warning: null, ...over,
  })
  const cxFeed = (runs: unknown[]) => ({ runs })

  test('the feed adds a card with the mod\'s rounds and the report path', () => {
    const card = mergeCodex({}, cxFeed([cxEntry()]), NOW)[ID]
    expect(card).toBeDefined()
    expect(card.worker).toBe('codex')
    expect(card.title).toBe('Fix the gate')
    expect(card.cwd).toBe('C:\\repo')
    expect(card.threadId).toBe('th_9')
    expect(card.status).toBe('running')
    expect(card.startedAt).toBe(NOW - 5 * 60_000) // roundStartedAt, not the run's first start
    expect(card.round).toBe(0) // feed rounds are 1-based, the mod's are 0-based
    expect(card.report).toBe(`C:\\repo\\.cx\\${ID}.report.md`)
    expect(card.endedAt).toBeUndefined()
  })

  test('a correction replaces its base card; an older round never wins', () => {
    let merged = mergeCodex({}, cxFeed([cxEntry()]), NOW)
    merged = mergeCodex(merged, cxFeed([cxEntry({ runId: `${ID}.r2`, round: 2, roundStartedAt: NOW - 60_000, status: 'queued' })]), NOW)
    expect(Object.keys(merged)).toEqual([`${ID}.r2`])
    expect(merged[`${ID}.r2`].round).toBe(1)
    merged = mergeCodex(merged, cxFeed([cxEntry({ status: 'completed', endedAt: NOW - 1000 })]), NOW)
    expect(Object.keys(merged)).toEqual([`${ID}.r2`]) // the base round id is stale, not a second card
  })

  test('unknown keeps the previous status; a terminal status ends the card once', () => {
    let merged = mergeCodex({}, cxFeed([cxEntry()]), NOW)
    merged = mergeCodex(merged, cxFeed([cxEntry({ status: 'unknown' })]), NOW)
    expect(merged[ID].status).toBe('running')
    merged = mergeCodex(merged, cxFeed([cxEntry({ status: 'completed', endedAt: NOW - 123 })]), NOW)
    expect(merged[ID].status).toBe('completed')
    expect(merged[ID].endedAt).toBe(NOW - 123)
    merged = mergeCodex(merged, cxFeed([cxEntry({ status: 'completed', endedAt: NOW })]), NOW)
    expect(merged[ID].endedAt).toBe(NOW - 123) // set once
    expect(mergeCodex({}, cxFeed([cxEntry({ status: 'failed', endedAt: null })]), NOW)[ID].endedAt).toBe(NOW) // feed endedAt missing: now
  })

  test('a feed verdict is copied; absent cards and bad or foreign entries change nothing', () => {
    const accepted = mergeCodex({}, cxFeed([cxEntry({ verdict: 'accept' })]), NOW)
    expect(accepted[ID].verdict).toBe('accept')
    const kept = mergeCodex(accepted, cxFeed([]), NOW) // the feed filters by age/verdict: absence is not an end
    expect(Object.keys(kept)).toEqual([ID])
    expect(kept[ID].verdict).toBe('accept')
    const zcode = run({ runId: 'run_1' })
    const none = mergeCodex({ run_1: zcode }, cxFeed([
      cxEntry({ runId: '' }), cxEntry({ runId: 'other_1', worker: 'zcode' }), 'junk', null, 7,
    ]), NOW)
    expect(none).toEqual({ run_1: zcode })
    expect(mergeCodex(accepted, 'not json', NOW)).toBe(accepted)
    expect(mergeCodex(accepted, undefined, NOW)).toBe(accepted)
  })

  test('the record of a verdict is the base file for a Codex correction, else the runId', () => {
    expect(recordIdOf(run({ runId: `${ID}.r2`, worker: 'codex' }))).toBe(ID)
    expect(recordIdOf(run({ runId: `${ID}.r3`, worker: 'codex' }))).toBe(ID)
    expect(recordIdOf(run({ runId: ID, worker: 'codex' }))).toBe(ID) // a first round is its own record
    expect(recordIdOf(run({ runId: `${ID}.r2` }))).toBe(`${ID}.r2`) // a ZCode run is never re-based
    expect(recordIdOf(run({}))).toBe('run_1')
  })

  test('band and wake text carry the Codex tag and the report path, ZCode rows unchanged', () => {
    const cx = run({ runId: 'codex_x', worker: 'codex', title: 'Nav', status: 'queued', report: 'C:\\repo\\.cx\\codex_x.report.md' })
    expect(bandLines([cx], NOW, BOX, 'en', 3)).toEqual(['zcrew  ⏸ 1 queued', '  ⏸ Codex Nav — queued'])
    const text = wakeMessage([run({
      runId: 'codex_x', worker: 'codex', status: 'completed', endedAt: NOW, report: 'C:\\repo\\.cx\\codex_x.report.md',
    })], NOW)
    expect(text).toContain('codex_x "Hero section" [Codex]: completed after 5 min; gate not run (run it yourself).')
    expect(text).toContain('Its worker report (read it instead of agent-wait): C:\\repo\\.cx\\codex_x.report.md')
    expect(text).not.toContain('fetch the worker result with agent-wait') // the ZCode-only advice line
    expect(bandLines([run({ runId: 'q', title: 'Nav', status: 'queued' })], NOW, BOX, 'en', 3))
      .toEqual(['zcrew  ⏸ 1 queued', '  ⏸ Nav — queued'])
    expect(wakeMessage([run({ status: 'completed', endedAt: NOW })], NOW)).not.toContain('Codex')
  })
})

describe('meters, levels and slots', () => {
  test('the usage meter fills by percent, clamped to the width', () => {
    expect(meter(0)).toBe('▱▱▱▱▱')
    expect(meter(42)).toBe('▰▰▱▱▱')
    expect(meter(100)).toBe('▰▰▰▰▰')
    expect(meter(150)).toBe('▰▰▰▰▰')
  })

  test('levels flip at 60 and 85', () => {
    expect(levelOf(59)).toBe('success')
    expect(levelOf(60)).toBe('warning')
    expect(levelOf(84)).toBe('warning')
    expect(levelOf(85)).toBe('error')
  })

  test('slot dots fill up to the cap, never past it', () => {
    expect(slots(2, 5)).toBe('●●○○○')
    expect(slots(0, 3)).toBe('○○○')
    expect(slots(7, 5)).toBe('●●●●●')
  })

  test('slot squares fill up to the cap, never past it', () => {
    expect(slotSquares(2, 5)).toBe('◼◼◻◻◻')
    expect(slotSquares(0, 3)).toBe('◻◻◻')
    expect(slotSquares(7, 5)).toBe('◼◼◼◼◼')
  })
})

describe('live worker card', () => {
  const feed = (over: Record<string, unknown> = {}) => ({
    id: 'th_7', status: 'running',
    activity: [
      { at_ms: NOW - 60_000, kind: 'file_read', status: 'completed', summary: 'README.md', tool: 'Read', detail: '' },
      { at_ms: NOW - 45_000, kind: 'command', status: 'completed', summary: 'python -m py_compile scripts/*.py', tool: 'Bash', detail: 'ok' },
      { at_ms: NOW - 40_000, kind: 'file_edit', status: 'completed', summary: 'scripts/gate.py (+12 -3)', tool: 'Edit', detail: '' },
      { at_ms: NOW - 20_000, kind: 'file_write', status: 'error', summary: 'mod/zcrew/hooks/model.ts (210 lines) !! disk full', tool: 'Write', detail: 'disk full' },
      { at_ms: NOW - 10_000, kind: 'command', status: 'running', summary: 'python -m unittest discover', tool: 'Bash', detail: '' },
    ],
    counts: { files_edited: 3, commands: 5, errors: 1 },
    last_at_ms: NOW - 10_000,
    ...over,
  })

  test('liveOf takes the newest file and command, notes stripped, counts whole-session', () => {
    expect(liveOf(feed(), NOW)).toEqual({
      editing: 'mod/zcrew/hooks/model.ts', // the write wins over the older edit, its size note and error gone
      command: { text: 'python -m unittest discover', state: 'running' },
      lastAt: NOW - 10_000,
      files: 3, commands: 5, errors: 1,
    })
  })

  test('command outcomes and a feed without counts or last_at_ms', () => {
    const only = (item: Record<string, unknown>) => feed({ activity: [item] })
    expect(liveOf(only({ at_ms: NOW, kind: 'command', status: 'error', summary: 'npm test', tool: 'Bash', detail: 'exit 1' }), NOW)?.command)
      .toEqual({ text: 'npm test', state: 'fail' })
    expect(liveOf(only({ at_ms: NOW, kind: 'command', status: 'completed', summary: 'npm test', tool: 'Bash', detail: 'ok' }), NOW)?.command)
      .toEqual({ text: 'npm test', state: 'ok' })
    const bare = liveOf(feed({ activity: [], counts: undefined, last_at_ms: null }), NOW)
    expect(bare).toEqual({ files: 0, commands: 0, errors: 0 }) // well-formed but empty: no rows to draw
  })

  test('bad input is undefined; a future last_at_ms is clamped to now', () => {
    expect(liveOf('not json', NOW)).toBeUndefined()
    expect(liveOf({ activity: 'no' }, NOW)).toBeUndefined()
    expect(liveOf({ status: 'running' }, NOW)).toBeUndefined() // no activity array
    expect(liveOf(undefined, NOW)).toBeUndefined()
    expect(liveOf(feed({ last_at_ms: NOW + 5_000 }), NOW)?.lastAt).toBe(NOW)
  })

  test('paths trim from the front after a slash, text from the end', () => {
    expect(fitPath('mod/zcrew/hooks/model.ts', 30)).toBe('mod/zcrew/hooks/model.ts')
    expect(fitPath('mod/zcrew/hooks/model.ts', 16)).toBe('…/hooks/model.ts')
    expect(fitPath('verylongname.py', 10)).toBe('…ngname.py') // no slash: the end of the name survives
    expect(fitText('python -m unittest discover', 40)).toBe('python -m unittest discover')
    expect(fitText('python -m unittest discover', 12)).toBe('python -m u…')
  })

  test('sections in draw order, sorted inside, empty ones gone', () => {
    const groups = paneSections([
      run({ runId: 'ok', status: 'completed', verdict: 'accept', endedAt: NOW }),
      run({ runId: 'bad', status: 'failed', endedAt: NOW }),
      run({ runId: 'rev', status: 'completed' }),
      run({ runId: 'q', status: 'queued' }),
      run({ runId: 'go' }),
    ], NOW, BOX)
    expect(groups.map(g => g.key)).toEqual(['active', 'attention', 'review', 'done'])
    expect(groups[0].runs.map(r => r.runId)).toEqual(['q', 'go']) // sorted(): queued ahead of running
    expect(groups[1].runs.map(r => r.runId)).toEqual(['bad'])
    expect(groups[3].runs.map(r => r.runId)).toEqual(['ok'])
    expect(paneSections([run({ runId: 'go' })], NOW, BOX).map(g => g.key)).toEqual(['active'])
  })

  test('ages and totals in plain words', () => {
    expect(agoText(12_000, 'th')).toBe('12 วิที่แล้ว')
    expect(agoText(3 * 60_000, 'th')).toBe('3 นาทีที่แล้ว')
    expect(agoText(12_000, 'en')).toBe('12s ago')
    expect(agoText(3 * 60_000, 'en')).toBe('3 min ago')
    expect(liveTotals({ files: 3, commands: 5 }, 'th')).toBe(' · แก้ 3 ไฟล์ · รัน 5 ครั้ง')
    expect(liveTotals({ files: 3, commands: 5 }, 'en')).toBe(' · 3 files · 5 runs')
    expect(liveTotals({ files: 0, commands: 0 }, 'th')).toBe('')
  })
})

describe('usage segment', () => {
  const RESETS_AT = new Date(2026, 0, 2, 14, 30).toISOString() // 14:30 local

  test('context and windows lead with the number, unknown kinds ignored', () => {
    expect(usageText({
      context: { percent: 42 },
      rateLimits: [
        { kind: 'five_hour', percentUsed: 23 },
        { kind: 'seven_day', percentUsed: 61 },
        { kind: 'spend_limit', percentUsed: 90 },
      ],
    }, NOW, 'en')).toBe('◆ 42% ctx   ◆ 23% 5h   ◆ 61% 7d')
  })

  test('missing pieces are omitted, nothing known is undefined', () => {
    expect(usageText({ context: { percent: 7 }, rateLimits: [] }, NOW, 'en')).toBe('◆ 7% ctx') // off-subscription
    expect(usageText({ rateLimits: [{ kind: 'five_hour', percentUsed: 10 }] }, NOW, 'en')).toBe('◆ 10% 5h')
    expect(usageText({ context: { window: 200000 } }, NOW, 'en')).toBeUndefined() // no fill yet
    expect(usageText({}, NOW, 'en')).toBeUndefined()
    expect(usageText(undefined, NOW, 'en')).toBeUndefined()
  })

  test('a window past 80% says when it resets', () => {
    expect(usageText({ rateLimits: [{ kind: 'seven_day', percentUsed: 85, resetsAt: RESETS_AT }] }, NOW, 'en'))
      .toBe('◆ 85% 7d ⟳14:30')
    expect(usageText({ rateLimits: [{ kind: 'five_hour', percentUsed: 92, resetsAt: RESETS_AT }] }, NOW, 'th'))
      .toBe('◆ 92% 5h ⟳14:30')
    expect(usageText({ rateLimits: [{ kind: 'five_hour', percentUsed: 79, resetsAt: RESETS_AT }] }, NOW, 'en'))
      .toBe('◆ 79% 5h') // below 80%: no reset time even with resetsAt
    expect(usageText({ rateLimits: [{ kind: 'five_hour', percentUsed: 85 }] }, NOW, 'en')).toBe('◆ 85% 5h') // no resetsAt
  })

  test('chrome joins the parts that exist', () => {
    expect(chromeText('◆ 42% ctx   ◆ 23% 5h', '▶ 1 ทำอยู่')).toBe('◆ 42% ctx   ◆ 23% 5h  ┃  ▶ 1 ทำอยู่')
    expect(chromeText('◆ 42% ctx', undefined)).toBe('◆ 42% ctx')
    expect(chromeText(undefined, '▶ 1 working')).toBe('▶ 1 working')
    expect(chromeText(undefined, undefined)).toBeUndefined()
  })
})

describe('HUD status line', () => {
  const RESETS_AT = new Date(2026, 0, 2, 18, 10).toISOString()

  test('each stage count reads as glyph, number, word', () => {
    const one = (over: Partial<RunView>) => [run(over)]
    expect(statusText(one({}), NOW, BOX, undefined, 'th')).toBe('▶ 1 ทำอยู่')
    expect(statusText(one({}), NOW, BOX, undefined, 'en')).toBe('▶ 1 working')
    expect(statusText(one({ status: 'queued' }), NOW, BOX, undefined, 'th')).toBe('⏸ 1 รอคิว')
    expect(statusText(one({ status: 'queued' }), NOW, BOX, undefined, 'en')).toBe('⏸ 1 queued')
    expect(statusText(one({ status: 'completed' }), NOW, BOX, undefined, 'th')).toBe('◎ 1 รอตรวจ')
    expect(statusText(one({ status: 'completed' }), NOW, BOX, undefined, 'en')).toBe('◎ 1 to review')
    expect(statusText(one({ stalled: true, lastChangeAt: NOW - 35 * 60_000 }), NOW, BOX, undefined, 'th')).toBe('✗ 1 ต้องดู')
    expect(statusText(one({ stalled: true, lastChangeAt: NOW - 35 * 60_000 }), NOW, BOX, undefined, 'en')).toBe('✗ 1 needs you')
    expect(statusText(one({ status: 'completed', verdict: 'accept', endedAt: NOW }), NOW, BOX, undefined, 'th')).toBe('✓ 1 ผ่าน')
    expect(statusText(one({ status: 'completed', verdict: 'accept', endedAt: NOW }), NOW, BOX, undefined, 'en')).toBe('✓ 1 accepted')
  })

  test('the cap reads as slot squares, warning on backoff', () => {
    expect(statusText([run({})], NOW, BOX, { used: 1, cap: 5, configured: 5, backoff: false }, 'th'))
      .toBe('▶ 1 ทำอยู่  ◼◻◻◻◻ 1/5')
    expect(statusText([run({})], NOW, BOX, { used: 1, cap: 2, configured: 5, backoff: true }, 'en'))
      .toBe('▶ 1 working  ◼◻ 1/2 ⚠1302')
  })

  test('the whole line matches the chosen design', () => {
    const usage = {
      context: { percent: 81 },
      rateLimits: [
        { kind: 'five_hour' as const, percentUsed: 85, resetsAt: new Date(2026, 0, 2, 18, 10).toISOString() },
        { kind: 'seven_day' as const, percentUsed: 86, resetsAt: new Date(2026, 0, 2, 18, 0).toISOString() },
      ],
    }
    const runs = [
      run({ runId: 'a' }),
      run({ runId: 'b', status: 'completed', verdict: 'accept', endedAt: NOW }),
      run({ runId: 'c', status: 'completed', verdict: 'accept', endedAt: NOW }),
    ]
    const cap = { used: 1, cap: 5, configured: 5, backoff: false }
    expect(chromeText(usageText(usage, NOW, 'th'), statusText(runs, NOW, BOX, cap, 'th')))
      .toBe('◆ 81% ctx   ◆ 85% 5h ⟳18:10   ◆ 86% 7d ⟳18:00  ┃  ▶ 1 ทำอยู่  ✓ 2 ผ่าน  ◼◻◻◻◻ 1/5')
  })

  test('no emoji in the status line or the band', () => {
    const EMOJI = /🔧|👀|❌|✅|⏳|🎉/
    const runs = [
      run({ runId: 'w' }),
      run({ runId: 'q', status: 'queued', queue: 'slot' }),
      run({ runId: 'r', status: 'completed' }),
      run({ runId: 's', title: 'Migrate', stalled: true, lastChangeAt: NOW - 35 * 60_000, endedAt: NOW }),
      run({ runId: 'ok', status: 'completed', verdict: 'accept', endedAt: NOW }),
    ]
    const cap = { used: 2, cap: 5, configured: 5, backoff: true }
    const status = chromeText(
      usageText({ context: { percent: 81 }, rateLimits: [{ kind: 'five_hour', percentUsed: 85, resetsAt: RESETS_AT }] }, NOW, 'th'),
      statusText(runs, NOW, BOX, cap, 'th'),
    )
    expect(status).not.toMatch(EMOJI)
    for (const line of bandLines(runs, NOW, BOX, 'th', 3, cap)) expect(line).not.toMatch(EMOJI)
  })
})

describe('context gauge', () => {
  test('liveOf carries last_context_tokens, and only a real count', () => {
    const base = { activity: [], counts: undefined, last_at_ms: null }
    expect(liveOf({ ...base, last_context_tokens: 75_000 }, NOW)?.context).toBe(75_000)
    expect(liveOf({ ...base, last_context_tokens: null }, NOW)?.context).toBeUndefined() // a worker that has not stepped yet
    expect(liveOf({ ...base, last_context_tokens: -5 }, NOW)?.context).toBeUndefined()
    expect(liveOf({ ...base, last_context_tokens: 'many' }, NOW)?.context).toBeUndefined()
  })

  test('percent is tokens over the window, clamped, and unknown without a usable window', () => {
    expect(contextPercent(75_000, 150_000)).toBe(50)
    expect(contextPercent(93_000, 500_000)).toBe(19) // 18.6 rounds up
    expect(contextPercent(600_000, 500_000)).toBe(100)
    expect(contextPercent(75_000, 0)).toBeUndefined()
    expect(contextPercent(75_000, -1)).toBeUndefined()
    expect(contextPercent(75_000, Number.NaN)).toBeUndefined()
    expect(contextPercent(undefined, 500_000)).toBeUndefined()
  })

  test('text is meter, percent and tokens; with no window only the tokens', () => {
    expect(contextText(93_000, 500_000, 'en')).toBe('▰▱▱▱▱ 19% · 93k')
    expect(contextText(500_000, 500_000, 'th')).toBe('▰▰▰▰▰ 100% · 500k')
    expect(contextText(950, 500_000, 'en')).toBe('▱▱▱▱▱ 0% · 950')
    expect(contextText(93_000, 0, 'en')).toBe('93k')
    expect(contextText(undefined, 500_000, 'en')).toBe('')
  })

  test('the warning fires once, on the way up past the threshold', () => {
    expect(CONTEXT_WARN_PERCENT).toBe(85)
    expect(contextCrossed(undefined, 90)).toBe(true) // first reading already hot
    expect(contextCrossed(84, 85)).toBe(true)
    expect(contextCrossed(85, 90)).toBe(false) // already warned
    expect(contextCrossed(90, 80)).toBe(false) // after a compaction
    expect(contextCrossed(40, undefined)).toBe(false)
  })

  test('the band flags the hottest active worker from the warning share up', () => {
    const hot = run({ runId: 'a', live: { files: 0, commands: 0, errors: 0, context: 460_000 } }) // 92%
    const cool = run({ runId: 'b', live: { files: 0, commands: 0, errors: 0, context: 100_000 } }) // 20%
    const text = (runs: RunView[], window: number) => bandRows(runs, NOW, BOX, 'en', 3, undefined, window)[0].map(s => s.text).join('')
    expect(text([hot, cool], 500_000)).toContain('⚠ ctx 92%')
    expect(text([cool], 500_000)).not.toContain('ctx')
    expect(text([hot], 0)).not.toContain('ctx') // unknown window: no percent to flag
    expect(text([{ ...hot, status: 'completed' }, cool], 500_000)).not.toContain('ctx') // a finished run is no warning
  })
})

describe('HUD', () => {
  const MIN = 60_000
  const usage = (percent: number, resetsInMs?: number, extra: Partial<UsageView> = {}): UsageView => ({
    rateLimits: [{ kind: 'five_hour', percentUsed: percent, ...(resetsInMs !== undefined ? { resetsAt: new Date(NOW + resetsInMs).toISOString() } : {}) }],
    ...extra,
  })

  test('big digits and the 48-segment ring', () => {
    expect(bigNumber(29)).toEqual(['▀▀█ █▀█', '█▀▀ ▀▀█', '▀▀▀ ▀▀▀'])
    expect(bigNumber(100)[0]).toBe('▀█  █▀█ █▀█')
    expect(bigNumber(-3)).toEqual(bigNumber(0))
    expect(ring(0)).toEqual(['▱'.repeat(24), '▱'.repeat(24)])
    expect(ring(25)).toEqual(['▰'.repeat(12) + '▱'.repeat(12), '▱'.repeat(24)])
    expect(ring(75)).toEqual(['▰'.repeat(24), '▰'.repeat(12) + '▱'.repeat(12)])
    expect(ring(100)).toEqual(['▰'.repeat(24), '▰'.repeat(24)])
  })

  test('countdown rounds up and the clock is local', () => {
    expect(countdown(161 * MIN)).toBe('T-02:41')
    expect(countdown(30_000)).toBe('T-00:01')
    expect(countdown(-5)).toBe('T-00:00')
    expect(clockOf(new Date(2026, 0, 1, 14, 20).getTime())).toBe('14:20')
  })

  test('samples: a reset starts over, the window drops old readings', () => {
    let s: UsageSample[] = []
    s = addSample(s, NOW, 10)
    s = addSample(s, NOW + MIN, 12)
    expect(s.length).toBe(2)
    expect(addSample(s, NOW + 2 * MIN, 2)).toEqual([{ at: NOW + 2 * MIN, percent: 2 }]) // the window reset
    expect(addSample(s, NOW + MIN, 13)).toEqual([{ at: NOW, percent: 10 }, { at: NOW + MIN, percent: 13 }]) // same instant: replaced
    expect(addSample(s, NOW + 2 * BURN_WINDOW_MS + 2 * MIN, 20).length).toBe(1) // older than two windows: dropped
  })

  test('burn rate needs a few minutes of readings and never goes negative', () => {
    const s = [{ at: NOW, percent: 10 }, { at: NOW + 10 * MIN, percent: 12 }]
    expect(Math.round((burnRate(s, NOW + 10 * MIN) ?? 0) * 100) / 100).toBe(12) // Claude Code's test runner has no toBeCloseTo
    expect(burnRate([{ at: NOW, percent: 10 }, { at: NOW + MIN, percent: 11 }], NOW + MIN)).toBeUndefined() // 1 min: too short
    expect(burnRate([{ at: NOW, percent: 50 }, { at: NOW + 3 * MIN, percent: 51 }], NOW + 3 * MIN)).toBeUndefined() // one 1% tick is not 20%/h
    expect(burnRate([{ at: NOW, percent: 10 }], NOW)).toBeUndefined()
    expect(burnRate([{ at: NOW - 40 * MIN, percent: 1 }, { at: NOW - 35 * MIN, percent: 9 }], NOW)).toBeUndefined() // outside the window
  })

  test('runway: hits the limit before reset only when the burn says so', () => {
    const calm = runwayOf(usage(29, 161 * MIN), [{ at: NOW - 10 * MIN, percent: 28 }, { at: NOW, percent: 29 }], NOW)
    expect(calm?.hitsBeforeReset).toBe(false)
    expect(Math.round(calm?.rate ?? 0)).toBe(6)
    expect(Math.round(calm?.atReset ?? 0)).toBe(45)
    const climb = [{ at: NOW - 10 * MIN, percent: 87 }, { at: NOW, percent: 91 }] // 24%/h: the last 9% take 22.5 min
    expect(runwayOf(usage(91, 60 * MIN), climb, NOW)?.hitsBeforeReset).toBe(true) // resets in 60 min: runs out first
    expect(runwayOf(usage(91, 18 * MIN), climb, NOW)?.hitsBeforeReset).toBe(false) // resets in 18 min: just makes it
    expect(runwayOf(usage(100), [], NOW)?.hitsBeforeReset).toBe(true) // already at the limit
    expect(runwayOf({ rateLimits: [] }, [], NOW)).toBeUndefined()
  })

  test('status line: calm and the stop-new-work warning', () => {
    const calm = hudStatusText(usage(29, 161 * MIN, { context: { percent: 15 }, rateLimits: [
      { kind: 'five_hour', percentUsed: 29, resetsAt: new Date(NOW + 161 * MIN).toISOString() }, { kind: 'seven_day', percentUsed: 79 }] }),
      [{ at: NOW - 10 * MIN, percent: 28 }, { at: NOW, percent: 29 }], NOW, '▶ 1 ทำอยู่', 'th')
    expect(calm).toBe('◢ 5H 29% ▰▰▰▱▱▱▱▱▱▱ T-02:41 · burn 6%/h → ถึงรีเซ็ต ~45% │ 7D 79% │ CTX 15% │ ▶ 1 ทำอยู่')
    const hot = hudStatusText(usage(91, 60 * MIN), [{ at: NOW - 10 * MIN, percent: 87 }, { at: NOW, percent: 91 }], NOW, undefined, 'en')
    expect(hot?.startsWith('⚠ 5H 91%')).toBe(true)
    expect(hot).toContain('T-01:00 · burn 24%/h → hits ≈')
    expect(hot).toContain('stop new work')
    expect(hudStatusText(undefined, [], NOW, undefined, 'th')).toBeUndefined()
    expect(hudStatusText({ context: { percent: 15 } }, [], NOW, undefined, 'th')).toBe('CTX 15%')
  })

  test('crew status adds the DoD of runs still to review', () => {
    const dod = { passed: 3, failed: 0, inconclusive: 1, judgment: 0, total: 4 }
    const runs = [run({ status: 'completed', endedAt: NOW, gate: { mechanical: 'PASS', summary: '', dod } })]
    expect(crewStatusText(runs, NOW, BOX, undefined, 'th')).toBe('◎ 1 รอตรวจ  DoD 3/4 · 1 ?')
    expect(crewStatusText([run({})], NOW, BOX, undefined, 'th')).toBe('▶ 1 ทำอยู่')
    expect(crewStatusText([], NOW, BOX, undefined, 'th')).toBeUndefined()
  })

  test('pane rows: big number, RESET, BURN, ring, 7D and CTX within the width', () => {
    const rows = hudRows(usage(29, 161 * MIN, { context: { percent: 15 }, rateLimits: [
      { kind: 'five_hour', percentUsed: 29, resetsAt: new Date(NOW + 161 * MIN).toISOString() }, { kind: 'seven_day', percentUsed: 79 }] }),
      [{ at: NOW - 10 * MIN, percent: 28 }, { at: NOW, percent: 29 }], NOW, 'en', 48)
    const text = rows.map(r => r.map(seg => seg.text).join(''))
    expect(text[0].startsWith('▀▀█ █▀█')).toBe(true)
    expect(text[0]).toContain('5H WINDOW')
    expect(text[1]).toContain('█▀▀ ▀▀█ %')
    expect(text[1]).toContain('RESET T-02:41')
    expect(text[2]).toContain('BURN  6%/h')
    expect(text[3]).toBe('▰'.repeat(14) + '▱'.repeat(10))
    expect(text[4]).toBe('▱'.repeat(24) + '   48 seg')
    expect(text[5]).toBe('7D  79% ▰▰▰▰▰▰▰▰▱▱  CTX 15% ▰▱▱▱▱')
    expect(text.every(t => widthOf(t) <= 48)).toBe(true)
    expect(hudRows(undefined, [], NOW, 'en', 40).map(r => r.map(s => s.text).join(''))).toEqual(['no usage data yet'])
    const narrow = hudRows(usage(29, 161 * MIN), [], NOW, 'en', 20)
    expect(narrow.every(r => widthOf(r.map(s => s.text).join('')) <= 20)).toBe(true)
  })
})

describe('DoD and the contract viewer', () => {
  const dod = { passed: 2, failed: 1, inconclusive: 1, judgment: 1, total: 5 }

  test('gate summaries carry the DoD and verdict', () => {
    const gate = gateSummary({ mechanical: 'FAIL', verdict: 'ISSUES', dod, checks: [{ name: 'acceptance', status: 'FAIL', detail: '1 of 5 acceptance criteria failed' }] })
    expect(gate).toEqual({ mechanical: 'FAIL', summary: 'acceptance: 1 of 5 acceptance criteria failed', dod, verdict: 'ISSUES' })
    expect(gateSummary({ mechanical: 'PASS', checks: [] })).toEqual({ mechanical: 'PASS', summary: '' }) // v1 gate: unchanged shape
    expect(dodOf({ dod: { total: 0 } })).toBeUndefined()
    expect(dodText(dod)).toBe('DoD 2/5 · 1 fail · 1 ? · 1 ◇')
    expect(dodMarks(dod).map(s => s.text).join('')).toBe('✓✓✗○◇')
    const text = wakeMessage([run({ status: 'completed', endedAt: NOW, gate: { mechanical: 'PASS', summary: '', dod: { ...dod, failed: 0 }, verdict: 'INCONCLUSIVE' } })], NOW)
    expect(text).toContain('gate MECHANICAL PASS, DoD 2/5 · 1 ? · 1 ◇ - INCONCLUSIVE: a proof could not run, that is not a pass')
  })

  const json = JSON.stringify({
    run: 'run_2', version: 2, type: 'bug', objective: ['Stop B renaming A files'], promise: ['P-041 files survive'],
    scope: ['`crates/store/**`'], do_not: ['`migrations/**`'], verify: ['`cargo test`'],
    acceptance: [
      { n: 1, text: 'B cannot rename', proof: 'test ws_rename_denied', status: 'PASS', detail: 'passed' },
      { n: 2, text: 'ADR written', proof: 'docs/adr/0007', status: 'INCONCLUSIVE', detail: 'no file yet' },
    ],
    rounds: [
      { round: 1, runId: 'run_1', kind: 'contract', text: 'OBJECTIVE\nStop B renaming A files' },
      { round: 2, runId: 'run_2', kind: 'correction', text: 'REVIEW RESULT: FAIL\n- AC 2' },
    ],
    lastGate: { verdict: 'INCONCLUSIVE', dod: { passed: 1, failed: 0, inconclusive: 1, judgment: 0, total: 2 } },
  })

  test('the zcrew contract JSON parses into a view', () => {
    const view = parseContractView(json)
    expect(view?.rounds.map(r => [r.round, r.kind])).toEqual([[1, 'contract'], [2, 'correction']])
    expect(view?.dod?.passed).toBe(1)
    expect(view?.gateVerdict).toBe('INCONCLUSIVE')
    expect(view?.doNot).toEqual(['`migrations/**`'])
    expect(parseContractView('nope')).toBeUndefined()
    expect(parseContractView('{"run":"x"}')).toBeUndefined()
    expect(pickRound(view!, 1)?.runId).toBe('run_1')
    expect(pickRound(view!, 9)?.round).toBe(2) // unknown round: the latest
  })

  test('viewer rows: sections, DoD with proofs, then the chosen round', () => {
    const view = parseContractView(json)!
    const lines = contractRows(view, 2, 60, 'en').map(r => r.map(s => s.text).join(''))
    expect(lines[0].startsWith('━ OBJECTIVE ━')).toBe(true)
    expect(lines).toContain('P-041 files survive')
    expect(lines).toContain('✓ `crates/store/**`')
    expect(lines).toContain('✗ DO NOT `migrations/**`')
    expect(lines.some(l => l.startsWith('━ DoD (ACCEPTANCE → PROOF) 1/2'))).toBe(true)
    expect(lines).toContain('✓ 1 B cannot rename')
    expect(lines).toContain('    proof: docs/adr/0007 · INCONCLUSIVE · no file yet')
    expect(lines.some(l => l.startsWith('━ R2 · correction · run_2'))).toBe(true)
    expect(lines[lines.length - 1]).toBe('- AC 2')
    expect(lines.every(l => widthOf(l) <= 60)).toBe(true)
    const first = contractRows(view, 1, 60, 'en').map(r => r.map(s => s.text).join(''))
    expect(first.some(l => l.startsWith('━ R1 · first contract · run_1'))).toBe(true)
  })

  test('old records and long prompts', () => {
    const old = parseContractView(JSON.stringify({ run: 'r', version: 1, rounds: [{ round: 1, kind: 'contract', text: null }], acceptance: [] }))!
    const lines = contractRows(old, undefined, 60, 'th').map(r => r.map(s => s.text).join(''))
    expect(lines).toContain('(contract v1: ไม่ได้ระบุ)')
    expect(lines.some(l => l.includes('ยังไม่ได้ gate'))).toBe(true)
    expect(lines[lines.length - 1]).toContain('ไม่ได้เก็บไว้')
    const long = parseContractView(JSON.stringify({ run: 'r', rounds: [{ round: 1, kind: 'contract', text: Array.from({ length: 50 }, (_, i) => `line ${i}`).join('\n') }] }))!
    const out = contractRows(long, 1, 60, 'en', 10).map(r => r.map(s => s.text).join(''))
    expect(out[out.length - 1]).toBe('… 40 more lines (zcrew contract r --round 1)')
  })
})

describe('glyphs and the idle pane', () => {
  const full = '✓ ✗ ▶ ▲ ⏸ ◎ ◇ ↩ ⚠ ◆ ◢ ◼◻ ▰▱ █░ ▀ ●○ ━ ┃ │ ⟳ ↻ ⏱ ◧ ◷ ✎ · — … → ≈'

  test('auto is safe on Windows and full elsewhere; a set value wins', () => {
    expect(glyphModeOf(undefined, true)).toBe('safe')
    expect(glyphModeOf('auto', false)).toBe('full')
    expect(glyphModeOf('ascii', true)).toBe('ascii')
    expect(glyphModeOf('full', true)).toBe('full')
    expect(glyphModeOf('bogus', false)).toBe('full')
  })

  test('full changes nothing', () => {
    expect(glyphText(full, 'full')).toBe(full)
    expect(glyphSample('full')).toBe(full)
  })

  test('safe swaps the symbols Windows terminal fonts lack, keeps Thai and the rest', () => {
    expect(glyphText('◎ รอ Claude ตัดสิน', 'safe')).toBe('• รอ Claude ตัดสิน')
    expect(glyphText('◼◼◻◻◻ 2/5', 'safe')).toBe('■■□□□ 2/5')
    expect(glyphText('━ USAGE ━━', 'safe')).toBe('─ USAGE ──')
    expect(glyphText('DoD ✓✓✗○◇', 'safe')).toBe('DoD √√×○◊')
    // nothing outside WGL4 is left: every symbol the mod draws has a safe stand-in
    const safe = glyphSample('safe')
    for (const ch of ['✓', '✗', '▶', '⏸', '◎', '◇', '↩', '⚠', '◆', '◢', '◼', '◻', '▰', '▱', '━', '┃', '⟳', '↻', '⏱', '◧', '◷', '✎']) {
      expect(safe.includes(ch)).toBe(false)
    }
  })

  test('ascii leaves only ASCII (and Thai)', () => {
    const out = glyphText(full + ' ไทย', 'ascii')
    expect([...out.replace(/[\u0E00-\u0E7F]/g, '')].every(ch => ch.charCodeAt(0) < 128)).toBe(true)
    expect(glyphText('◎ งาน', 'ascii')).toBe('o งาน')
  })

  test('segments keep their colors', () => {
    expect(glyphSegs([{ text: '✓', color: 'success' }], 'safe')).toEqual([{ text: '√', color: 'success' }])
  })

  const stats = JSON.stringify({
    summary: { finished: 4, first_pass: 3, failed: 1, unfinished: 1, errors: 7 },
    tasks: [
      { title: 'Old task', status: 'completed', ended_ms: 1_000, corrections: 0 },
      { title: 'Newest task\nsecond line', status: 'failed', ended_ms: NOW - 120_000, corrections: 1 },
      { title: 'Running', status: 'running', ended_ms: NOW, corrections: 0 },
      { title: 'Middle', status: 'completed', ended_ms: NOW - 600_000, corrections: 2 },
    ],
  })

  test('today comes from zcrew stats: totals, and the three newest finished tasks', () => {
    const today = todayOf(stats)!
    expect(today.finished).toBe(4)
    expect(today.firstPass).toBe(3)
    expect(today.recent.map(t => t.title)).toEqual(['Newest task', 'Middle', 'Old task'])
    expect(todayOf('not json')).toBeUndefined()
    expect(todayOf('{"tasks":[]}')).toBeUndefined()
  })

  test('the idle block: one totals row, then a row per recent task, all within the width', () => {
    const rows = idleRows(todayOf(stats), NOW, 'en', 40).map(r => r.map(s => s.text).join(''))
    expect(rows[0]).toBe('done 4 · first pass 75% · failed 1')
    expect(rows[1].startsWith('✗ Newest task')).toBe(true)
    expect(rows[1]).toContain('R2')
    expect(rows.length).toBe(4)
    for (const row of rows) expect(widthOf(row)).toBeLessThanOrEqual(40)
    expect(idleRows(undefined, NOW, 'th', 40)[0][0].text).toBe('ยังไม่มีสถิติ 24 ชม.ล่าสุด')
    expect(idleRows(todayOf(JSON.stringify({ summary: { finished: 0, unfinished: 0 }, tasks: [] })), NOW, 'en', 40)[0][0].text)
      .toBe('no worker tasks in this folder in 24 hours')
  })
})

describe('worker quota', () => {
  // `zcrew quota --json`, as the CLI contract prints it: per worker the window with the least left on top of `windows`
  const AT = 1_798_000_000_000
  const SOON = AT + 588_000
  const WEEK = AT + 3_442_980_000
  const json = JSON.stringify({
    at: AT,
    workers: [
      { id: 'glm', state: 'ok', remaining_pct: 62.0, window: '5h', reset_ms: SOON, read_ms: AT, note: null,
        windows: [{ id: '5h', remaining_pct: 62.0, reset_ms: SOON }, { id: 'week', remaining_pct: 80.0, reset_ms: WEEK }] },
      { id: 'codex', state: 'ok', remaining_pct: 58.0, window: 'week', reset_ms: WEEK, read_ms: AT - 100_000, note: null,
        windows: [{ id: '5h', remaining_pct: 78.0, reset_ms: SOON }, { id: 'week', remaining_pct: 58.0, reset_ms: WEEK }] },
      { id: 'agy', state: 'unknown', remaining_pct: null, window: null, reset_ms: null, read_ms: null, note: 'no_data', windows: [] },
    ],
  })
  const clockText = (ms: number) => {
    const d = new Date(ms)
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  }
  const TH_DAY = ['อา.', 'จ.', 'อ.', 'พ.', 'พฤ.', 'ศ.', 'ส.']
  const EN_DAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
  const one = (worker: QuotaView['workers'][number]): QuotaView => ({ at: AT, workers: [worker] })
  const line = (view: QuotaView, lang: 'th' | 'en') => quotaSegs(view, lang).map(s => s.text).join('')
  const first = (view: QuotaView, lang: 'th' | 'en') => quotaSegs(view, lang)[0]

  test('the zcrew quota JSON parses into the view: the tightest window, never `windows`', () => {
    expect(quotaOf(json)).toEqual({
      at: AT,
      workers: [
        { id: 'glm', state: 'ok', remainingPct: 62, resetsAt: SOON, readAt: AT },
        { id: 'codex', state: 'ok', remainingPct: 58, resetsAt: WEEK, readAt: AT - 100_000 },
        { id: 'agy', state: 'unknown', note: 'no_data' },
      ],
    })
    expect(quotaOf(JSON.parse(json))).toEqual(quotaOf(json)) // text or an object already parsed
  })

  test('quota json that is malformed gives no row', () => {
    const glm = (over: Record<string, unknown>) => ({ id: 'glm', remaining_pct: null, window: null, reset_ms: null, read_ms: null, note: null, windows: [], ...over })
    for (const bad of [
      'not json', '', '[]', 'null', '{}',                                  // not the shape at all
      '{"at":1}',                                                           // no workers
      JSON.stringify({ at: AT, workers: [] }),                              // an empty list
      JSON.stringify({ at: 'now', workers: [glm({ state: 'ok', remaining_pct: 62 })] }),
      JSON.stringify({ workers: [glm({ state: 'ok', remaining_pct: 62 })] }), // no `at`
      JSON.stringify({ at: AT, workers: { id: 'glm' } }),                   // not a list
      JSON.stringify({ at: AT, workers: [glm({ state: 'paused' })] }),      // a state this mod does not know
      JSON.stringify({ at: AT, workers: [{ state: 'ok', remaining_pct: 62 }] }), // no id
      JSON.stringify({ at: AT, workers: [glm({ id: '', state: 'ok', remaining_pct: 62 })] }),
      JSON.stringify({ at: AT, workers: [glm({ state: 'ok' })] }),          // ok without a percent
      JSON.stringify({ at: AT, workers: [glm({ state: 'ok', remaining_pct: '62' })] }),
      JSON.stringify({ at: AT, workers: [glm({ state: 'out', remaining_pct: '0' })] }), // a percent that is not a number
      JSON.stringify({ at: AT, workers: [glm({ state: 'out', reset_ms: 'soon' })] }),
      JSON.stringify({ at: AT, workers: [glm({ state: 'out', read_ms: 'then' })] }),
      JSON.stringify({ at: AT, workers: [glm({ state: 'out' }), 'x'] }),    // one bad entry spoils the row
    ]) {
      expect(quotaOf(bad)).toBeUndefined()
    }
    // out and unknown may carry the number or null; neither is drawn, so neither is kept
    const out = quotaOf(JSON.stringify({ at: AT, workers: [glm({ state: 'out', remaining_pct: 0.0, reset_ms: SOON, read_ms: AT, note: 'stale' })] }))!
    expect(out.workers).toEqual([{ id: 'glm', state: 'out', resetsAt: SOON, readAt: AT, note: 'stale' }])
  })

  test('quota row texts per state, in both languages', () => {
    const tail = ` (${clockText(AT)})`
    // ok: rounded down, plain above the warning share
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62, readAt: AT }), 'th')).toBe(`GLM เหลือ 62%${tail}`)
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62, readAt: AT }), 'en')).toBe(`GLM 62% left${tail}`)
    expect(first(one({ id: 'codex', state: 'ok', remainingPct: 62.9 }), 'en')).toEqual({ text: 'Codex 62% left' })
    expect(line(one({ id: 'new', state: 'ok', remainingPct: 100 }), 'en')).toBe(`new 100% left${tail}`) // a worker the mod has not met: its own id
    // low: a warning at QUOTA_LOW_PERCENT or less, never below 0 or above 100
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 20.9 }), 'th')).toBe(`GLM เหลือ 20%${tail}`)
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: QUOTA_LOW_PERCENT }), 'th')).toBe(`GLM เหลือ 20%${tail}`)
    expect(first(one({ id: 'glm', state: 'ok', remainingPct: 20 }), 'th').color).toBe('warning')
    expect(first(one({ id: 'glm', state: 'ok', remainingPct: 0 }), 'en')).toEqual({ text: 'GLM 0% left', color: 'warning' })
    expect(first(one({ id: 'glm', state: 'ok', remainingPct: 21 }), 'th').color).toBeUndefined()
    expect(first(one({ id: 'glm', state: 'ok', remainingPct: 150 }), 'th').text).toBe('GLM เหลือ 100%')
    // out: the error colour, when it resets, the weekday in front past a day, nothing when unknown
    expect(line(one({ id: 'agy', state: 'out', resetsAt: SOON }), 'th')).toBe(`agy หมด รีเซ็ต ${clockText(SOON)}${tail}`)
    expect(line(one({ id: 'agy', state: 'out', resetsAt: SOON }), 'en')).toBe(`agy out, resets ${clockText(SOON)}${tail}`)
    expect(first(one({ id: 'agy', state: 'out', resetsAt: SOON, note: 'stale' }), 'en')).toEqual({ text: `agy out, resets ${clockText(SOON)}`, color: 'error' })
    expect(line(one({ id: 'codex', state: 'out', resetsAt: WEEK }), 'th')).toBe(`Codex หมด รีเซ็ต ${TH_DAY[new Date(WEEK).getDay()]} ${clockText(WEEK)}${tail}`)
    expect(line(one({ id: 'codex', state: 'out', resetsAt: WEEK }), 'en')).toBe(`Codex out, resets ${EN_DAY[new Date(WEEK).getDay()]} ${clockText(WEEK)}${tail}`)
    expect(line(one({ id: 'agy', state: 'out', resetsAt: AT + 24 * 60 * 60_000 }), 'en')).toBe(`agy out, resets ${clockText(AT + 24 * 60 * 60_000)}${tail}`) // a day ahead to the minute: no weekday
    expect(line(one({ id: 'agy', state: 'out' }), 'th')).toBe(`agy หมด${tail}`)
    expect(line(one({ id: 'agy', state: 'out' }), 'en')).toBe(`agy out${tail}`)
    // unknown: dim, and a key that is refused or missing says so
    expect(first(one({ id: 'agy', state: 'unknown', note: 'no_data' }), 'th')).toEqual({ text: 'agy ไม่ทราบ', dim: true })
    expect(first(one({ id: 'agy', state: 'unknown' }), 'en')).toEqual({ text: 'agy unknown', dim: true })
    expect(line(one({ id: 'glm', state: 'unknown', note: 'key_refused' }), 'th')).toBe(`GLM key ใช้ไม่ได้${tail}`)
    expect(line(one({ id: 'glm', state: 'unknown', note: 'key_refused' }), 'en')).toBe(`GLM key refused${tail}`)
    expect(line(one({ id: 'glm', state: 'unknown', note: 'no_key' }), 'th')).toBe(`GLM ไม่มี key${tail}`)
    expect(line(one({ id: 'glm', state: 'unknown', note: 'no_key' }), 'en')).toBe(`GLM no key${tail}`)
    for (const note of ['unreachable', 'no_data', 'stale', 'something new']) {
      expect(line(one({ id: 'glm', state: 'unknown', note }), 'en')).toBe(`GLM unknown${tail}`)
    }
    // old numbers: a reading more than QUOTA_OLD_MS before the command's time gets a `~`
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62, readAt: AT - QUOTA_OLD_MS - 1 }), 'th')).toBe(`GLM เหลือ ~62%${tail}`)
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62, readAt: AT - QUOTA_OLD_MS - 1 }), 'en')).toBe(`GLM ~62% left${tail}`)
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62, readAt: AT - QUOTA_OLD_MS }), 'en')).toBe(`GLM 62% left${tail}`) // an hour to the minute is not old
    expect(line(one({ id: 'glm', state: 'ok', remainingPct: 62 }), 'en')).toBe(`GLM 62% left${tail}`) // never read: nothing to call old
    expect(first(one({ id: 'glm', state: 'ok', remainingPct: 20.5, readAt: AT - 2 * QUOTA_OLD_MS }), 'en')).toEqual({ text: 'GLM ~20% left', color: 'warning' })
  })

  test('a narrow pane wraps the quota between workers instead of cutting one off', () => {
    const view: QuotaView = { at: AT, workers: [
      { id: 'glm', state: 'ok', remainingPct: 62 },
      { id: 'codex', state: 'ok', remainingPct: 58 },
      { id: 'agy', state: 'out', resetsAt: SOON },
    ] }
    const lines = (width: number) => quotaRows(view, 'th', width).map(row => row.map(s => s.text).join(''))
    expect(lines(95)).toEqual([line(view, 'th')])
    expect(lines(35)).toEqual(['GLM เหลือ 62% · Codex เหลือ 58%', `agy หมด รีเซ็ต ${clockText(SOON)} (${clockText(AT)})`])
    const late: QuotaView = { at: AT, workers: [{ id: 'codex', state: 'out', resetsAt: WEEK }] }
    const cut = quotaRows(late, 'en', 23).map(row => row.map(s => s.text).join(''))
    expect(cut.every(text => widthOf(text) <= 23)).toBe(true)
    expect(cut.join(' ')).toBe(line(late, 'en')) // no reset time lost
    expect(lines(23)).toEqual(['GLM เหลือ 62%', 'Codex เหลือ 58%', `agy หมด รีเซ็ต ${clockText(SOON)}`, `(${clockText(AT)})`])
  })

  test('the row: workers in the command\'s order, dim read time at the end, glyphs as the mode draws them', () => {
    const view = quotaOf(json)!
    const th = quotaSegs(view, 'th')
    expect(th.map(s => s.text).join('')).toBe(`GLM เหลือ 62% · Codex เหลือ 58% · agy ไม่ทราบ${` (${clockText(AT)})`}`)
    expect(th[1]).toEqual({ text: ' · ', color: 'subtle' })
    expect(th[th.length - 1]).toEqual({ text: ` (${clockText(AT)})`, dim: true })
    const mixed: QuotaView = { at: AT, workers: [
      { id: 'glm', state: 'ok', remainingPct: 62 },
      { id: 'codex', state: 'ok', remainingPct: 58 },
      { id: 'agy', state: 'out', resetsAt: SOON },
    ] }
    expect(line(mixed, 'th')).toBe(`GLM เหลือ 62% · Codex เหลือ 58% · agy หมด รีเซ็ต ${clockText(SOON)}${` (${clockText(AT)})`}`)
    expect(line(mixed, 'en')).toBe(`GLM 62% left · Codex 58% left · agy out, resets ${clockText(SOON)}${` (${clockText(AT)})`}`)
    const ascii = glyphSegs(quotaSegs(mixed, 'en'), 'ascii')
    expect(ascii.map(s => s.text).join('')).toBe(`GLM 62% left . Codex 58% left . agy out, resets ${clockText(SOON)} (${clockText(AT)})`)
    expect(ascii[4]).toMatchObject({ color: 'error' })
    expect(glyphSegs(quotaSegs(mixed, 'th'), 'safe')).toEqual(quotaSegs(mixed, 'th')) // nothing outside WGL4 in the row
  })
})

describe('runs waiting for the verdict', () => {
  const done = (over: Partial<RunView>) => run({ status: 'completed', woke: true, endedAt: NOW - 20 * 60_000, gate: { mechanical: 'PASS', summary: '' }, ...over })

  test('a woken, finished run without a verdict waits; a recorded or closed one does not', () => {
    expect(waitsForVerdict(done({}), NOW, BOX)).toBe(true)
    expect(waitsForVerdict(done({ gate: { mechanical: 'FAIL', summary: 'scope' } }), NOW, BOX)).toBe(true)
    expect(waitsForVerdict(done({ verdict: 'accept' }), NOW, BOX)).toBe(false)
    expect(waitsForVerdict(done({ verdict: 'closed' }), NOW, BOX)).toBe(false)
    expect(waitsForVerdict(done({ woke: false }), NOW, BOX)).toBe(false) // the first wake is still pending
    expect(waitsForVerdict(done({ status: 'failed' }), NOW, BOX)).toBe(false) // a failed run is not a review
    expect(waitsForVerdict(run({}), NOW, BOX)).toBe(false)
  })

  test('reminders: after REVIEW_NUDGE_MS, then again after another, at most REVIEW_NUDGES', () => {
    expect(nudgeDue([done({ endedAt: NOW - REVIEW_NUDGE_MS + 1 })], NOW, BOX)).toEqual([])
    expect(nudgeDue([done({})], NOW, BOX).length).toBe(1)
    expect(nudgeDue([done({ nudges: 1, nudgedAt: NOW - 60_000 })], NOW, BOX)).toEqual([])
    expect(nudgeDue([done({ nudges: 1, nudgedAt: NOW - REVIEW_NUDGE_MS })], NOW, BOX).length).toBe(1)
    expect(nudgeDue([done({ nudges: REVIEW_NUDGES, nudgedAt: 0 })], NOW, BOX)).toEqual([])
    // a stale card is the person's: no prompt for it, e.g. right after a resumed session
    expect(nudgeDue([done({ endedAt: NOW - REVIEW_STALE_MS })], NOW, BOX)).toEqual([])
  })

  test('stale after REVIEW_STALE_MS, and the wait shows in the detail', () => {
    expect(isStaleReview(done({}), NOW, BOX)).toBe(false)
    const old = done({ endedAt: NOW - REVIEW_STALE_MS - 60_000 })
    expect(isStaleReview(old, NOW, BOX)).toBe(true)
    expect(waitText(done({}), NOW, 'th')).toBe('20 นาที · ')
    expect(waitText(old, NOW, 'en')).toBe('stale 2 h · ')
    // the wait comes first, so a narrow pane cuts the end of the line, not the wait
    expect(detailOf(done({}), NOW, BOX, 'th')).toBe('20 นาที · ตรวจอัตโนมัติผ่าน · รอ Claude ตัดสิน')
    expect(detailOf(done({ gate: { mechanical: 'FAIL', summary: 'scope' } }), NOW, BOX, 'en')).toBe('20 min · gate failed: scope')
    expect(detailOf(done({ verdict: 'accept' }), NOW, BOX, 'en')).toBe('accepted')
  })

  test('the reminder names every waiting run and how to record its verdict', () => {
    const text = nudgeMessage([done({}), done({ runId: 'run_2', title: 'Other', worker: 'codex' })], NOW)
    expect(text).toContain('run_1 "Hero section": waiting 20 min')
    expect(text).toContain('`zcrew gate run_1 --accept "..."`')
    expect(text).toContain('`zcrew cx gate run_2 --accept "..."`')
    expect(text).toContain('agent-close')
    expect(text).not.toContain('more finished run')
    expect(nudgeMessage([done({})], NOW, 2)).toContain('(2 more finished run(s) also wait for your decision.)')
  })

  test('the Codex poll keeps the reminders already sent', () => {
    const card = done({ runId: 'cx_1', worker: 'codex', status: 'completed', nudges: 1, nudgedAt: NOW - 60_000 })
    const merged = mergeCodex({ cx_1: card }, { runs: [{ runId: 'cx_1', status: 'completed', title: 'Hero section' }] }, NOW)
    expect(merged.cx_1.nudges).toBe(1)
    expect(merged.cx_1.nudgedAt).toBe(NOW - 60_000)
    expect(nudgeDue([merged.cx_1], NOW, BOX)).toEqual([])
  })
})

describe('gate records: every round of a thread shares one file', () => {
  const ID = 'codex_20261107101500_ab12'
  const first = run({ runId: 'run_a', threadId: 'th_7', status: 'completed', round: 0 })
  const settled = { runIds: ['run_a', 'run_b'], rounds: 2, verdicts: [{ round: 0, verdict: 'reject' }, { round: 1, verdict: 'accept' }] }

  test('verdictFor reads only this round', () => {
    expect(verdictFor(settled, 'run_a')).toBe('reject')
    expect(verdictFor(settled, 'run_b')).toBe('accept')
    // the last verdict belongs to round 0: it does not settle round 1
    expect(verdictFor({ runIds: ['run_a', 'run_b'], rounds: 2, verdicts: [{ round: 0, verdict: 'reject' }] }, 'run_b')).toBeUndefined()
    expect(verdictFor({ runIds: ['run_a'], verdicts: [{ round: 0, verdict: 'reject' }, { round: 0, verdict: 'accept' }] }, 'run_a')).toBe('accept') // the newest of the round
    // a record that says neither which runs it holds nor which round a verdict is for: its last verdict stands
    expect(verdictFor({ verdicts: [{ verdict: 'accept' }] }, `${ID}.r2`)).toBe('accept')
    expect(verdictFor({ runIds: ['run_a', 'run_b'], verdicts: [{ verdict: 'accept' }] }, 'run_b')).toBe('accept')
    expect(verdictFor({ runIds: ['run_a'], verdicts: [] }, 'run_a')).toBeUndefined()
    expect(verdictFor({ runIds: ['run_a', 'run_b'], verdicts: [{ round: 1, verdict: 'reject' }] }, 'run_c')).toBeUndefined() // a run the record does not list: nobody decided it
    expect(verdictFor({ runIds: ['run_a', 'run_b'], verdicts: [{ verdict: 'accept' }, { round: 0, verdict: 'reject' }] }, 'run_b')).toBe('accept') // no round named: it counts for any
    expect(verdictFor({ verdicts: 'junk' }, 'run_a')).toBeUndefined()
    expect(verdictFor({ runIds: ['run_a'], verdicts: [{ round: 0 }] }, 'run_a')).toBeUndefined()
    expect(verdictFor(undefined, 'run_a')).toBeUndefined()
  })

  test('recordIdOf follows the thread', () => {
    // an older bridge names no record: the thread's earlier card hands its record down
    expect(recordIdAtStart({}, first, [first])).toBe('run_a')
    expect(recordIdAtStart({ gate: { record: 'run_z9' } }, first, [first])).toBe('run_z9') // the bridge's name wins
    expect(recordIdAtStart({ gate: { record: '' } }, first, [first])).toBe('run_a')
    expect(recordIdAtStart({ gate: { record: 7 } }, first, [first])).toBe('run_a')
    expect(recordIdAtStart({}, undefined, [first])).toBeUndefined() // a thread's first card: the file is its own
    const correction = { ...run({ runId: 'run_b', threadId: 'th_7', status: 'completed', round: 1 }), recordId: recordIdAtStart({}, first, [first]) }
    expect(recordIdOf(correction, [correction])).toBe('run_a') // the base card is gone; its record id stays
    expect(recordIdOf(correction)).toBe('run_a')
    // nothing stored: the first run the board knows for the thread, else the run itself
    expect(recordIdOf(run({ runId: 'run_c', threadId: 'th_7', round: 2 }), [first, run({ runId: 'run_c', threadId: 'th_7', round: 2 })])).toBe('run_a')
    expect(recordIdOf(run({ runId: 'solo', threadId: 'th_8' }), [first])).toBe('solo')
    expect(recordIdOf(run({ runId: 'solo' }), [])).toBe('solo')
    // Codex keeps its base id
    expect(recordIdOf(run({ runId: `${ID}.r2`, worker: 'codex' }))).toBe(ID)
    expect(recordIdOf(run({ runId: `${ID}.r2`, worker: 'codex', recordId: 'nope' } as Partial<RunView>), [])).toBe(ID)
  })

  test('the reminder names a run id zcrew gate resolves', () => {
    const waiting = { ...run({ runId: 'run_b', threadId: 'th_7', status: 'completed', woke: true, endedAt: NOW - 20 * 60_000, round: 1 }), recordId: 'run_a' }
    const text = nudgeMessage([waiting, run({ runId: `${ID}.r2`, worker: 'codex', status: 'completed', woke: true, endedAt: NOW - 20 * 60_000 })], NOW)
    expect(text).toContain('`zcrew gate run_b --accept "..."`') // the run it started, which the thread's record lists
    expect(text).toContain(`\`zcrew cx gate ${ID} --accept "..."\``)
    expect(text).not.toContain('zcrew gate run_a') // round 0's id is history, not the run to review
  })

  test('a closed run is not counted as accepted', () => {
    const closed = run({ status: 'completed', verdict: 'closed', endedAt: NOW })
    const accepted = run({ runId: 'ok', status: 'completed', verdict: 'accept', endedAt: NOW })
    expect(stageOf(closed, NOW, BOX)).toBe('closed')
    expect(stageOf(run({ status: 'running', verdict: 'closed' }), NOW, BOX)).toBe('closed')
    expect(detailOf(closed, NOW, BOX, 'th')).toBe('ปิดแล้ว')
    expect(detailOf(closed, NOW, BOX, 'en')).toBe('closed')
    expect(stageColor('closed')).toBe('subtle') // dim, where a pass is green
    expect(stageColor('accepted')).toBe('success')
    expect(statusText([closed], NOW, BOX, undefined, 'en')).toBeUndefined() // nothing to count
    expect(statusText([closed, accepted], NOW, BOX, undefined, 'en')).toBe('✓ 1 accepted')
    expect(statusText([closed, accepted], NOW, BOX, undefined, 'th')).toBe('✓ 1 ผ่าน')
    expect(bandLines([closed, accepted, run({ runId: 'w' })], NOW, BOX, 'en', 3)[0]).toBe('zcrew  ▶ 1 working · ✓ 1 accepted') // closed adds no check
    expect(paneSections([closed, accepted], NOW, BOX).map(g => g.key)).toEqual(['done'])
    const woken = { ...closed, woke: true }
    expect(waitsForVerdict(woken, NOW, BOX)).toBe(false) // no wait text, no [review now], no reminder
    expect(waitText(woken, NOW, 'th')).toBe('')
    expect(isStaleReview(woken, NOW + REVIEW_STALE_MS, BOX)).toBe(false)
    expect(nudgeDue([woken], NOW, BOX)).toEqual([])
    expect(nudgeDue([{ ...woken, endedAt: NOW - REVIEW_STALE_MS }], NOW, BOX)).toEqual([])
    expect(bandVisible([closed], NOW)).toBe(true) // the news lingers, as for any settled run
    expect(bandVisible([closed], NOW + 3 * 60_000)).toBe(false)
  })

  test('a zcode correction learns its verdict from the first round\'s record', () => {
    // `zcrew gate run_a --reject` wrote the thread's record: run_a.json
    const rejected = { runIds: ['run_a'], rounds: 1, verdicts: [{ round: 0, verdict: 'reject' }] }
    expect(verdictFor(rejected, 'run_a')).toBe('reject')
    // the correction replaces the base card; an older bridge names no record, so the card hands it down
    const correction = { ...run({ runId: 'run_b', threadId: 'th_7', status: 'completed', woke: true, endedAt: NOW, round: 1 }), recordId: recordIdAtStart({}, first, [first]) }
    const board = [correction]
    expect(recordIdOf(correction, board)).toBe('run_a')
    // the bridge lists run_b in the same file when it starts; run_b ends before Claude decides:
    // round 0's reject is not its verdict, so the card still waits
    const undecided = { ...rejected, runIds: ['run_a', 'run_b'], rounds: 2 }
    const waiting = { ...correction, verdict: verdictFor(undecided, correction.runId) }
    expect(waiting.verdict).toBeUndefined()
    expect(detailOf(waiting, NOW, BOX, 'th')).toBe('รอ Claude ตัดสิน')
    expect(waitsForVerdict(waiting, NOW, BOX)).toBe(true)
    // `zcrew gate run_b --accept` lands in the same file, as round 1
    const decided = { ...correction, verdict: verdictFor(settled, correction.runId) }
    expect(decided.verdict).toBe('accept')
    expect(stageOf(decided, NOW, BOX)).toBe('accepted')
    expect(detailOf(decided, NOW, BOX, 'th')).toBe('ผ่าน')
    expect(detailOf(decided, NOW, BOX, 'th')).not.toContain('รอ Claude ตัดสิน')
    expect(waitsForVerdict(decided, NOW, BOX)).toBe(false)
  })
})

