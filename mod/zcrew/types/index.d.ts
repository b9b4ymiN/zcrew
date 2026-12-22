/**
 * What a running worker is really doing, from `zcrew show <threadId> --json
 * --last N`. Every field is optional except the whole-session counts: a feed
 * without file or command activity still carries its totals.
 */
export type Live = {
  /** The file the worker last edited or wrote, size notes stripped. */
  editing?: string
  /** The last command it ran, and how that went. */
  command?: { text: string; state: 'running' | 'ok' | 'fail' }
  /** When the worker last acted, epoch ms. */
  lastAt?: number
  /** The worker's context size at its last step, in tokens (`last_context_tokens`); missing before its first step. */
  context?: number
  /** Whole-session totals (never limited by --last). */
  files: number
  commands: number
  errors: number
}

/** A gate run's acceptance criteria by verdict (contract v2: `zcrew gate --json` `dod`). */
export type Dod = { passed: number; failed: number; inconclusive: number; judgment: number; total: number }

/** One worker run as the mod sees it. Times are epoch milliseconds. */
export type RunView = {
  runId: string
  /** Which worker owns the run: missing means ZCode (seen via MCP); Codex runs arrive from the CLI feed. */
  worker?: 'zcode' | 'codex'
  threadId?: string
  title: string
  cwd?: string
  status: string
  phase?: string
  tools: string[]
  startedAt: number
  runningSince?: number
  /** The run's own time box (its contract's TIMEBOX, from agent-start), in ms; missing means the config box applies. */
  boxMs?: number
  endedAt?: number
  round: number
  /** The last gate result: MECHANICAL, the failing checks, and (contract v2) the DoD counts and verdict. */
  gate?: { mechanical: string; summary: string; dod?: Dod; verdict?: string }
  /** Why the run failed: the bridge's `failure` (kind, message, advice) or repeated agent-observe errors. */
  failure?: { kind: string; message: string; advice: string; resetsAt?: string }
  verdict?: string
  /** Codex runs: the worker's report file, named in the wake message. */
  report?: string
  /** Codex runs: whatever the feed flagged about the run. */
  warning?: string
  woke?: boolean
  /** Why a queued run waits: the machine's worker cap, or the folder another commander holds. */
  queue?: 'slot' | 'folder'
  /** Last observed engine revision, and when it last moved (stall detection). */
  lastRevision?: number
  lastChangeAt?: number
  /** A running run silent for STALL_MS: flagged, and Claude is woken once. */
  stalled?: boolean
  /** Background jobs still alive after the worker's turn ended (status `background`). */
  background?: { taskId: string; description: string }[]
  backgroundSince?: number
  /** Live activity of a running worker, refreshed by the tick from `zcrew show`. */
  live?: Live
  /** Reminders sent to Claude for a finished run that still waits for its verdict, and when the last one went. */
  nudges?: number
  nudgedAt?: number
}

/** The contract viewer's state: which run's contract is open, which round, and what `zcrew contract` returned. */
export type Viewer = { runId?: string; round?: number; loading?: boolean; error?: string; json?: string }

declare module 'claude-code' {
  interface PluginState {
    zcrew: { runs: Record<string, RunView>; viewer: Viewer }
  }
}
