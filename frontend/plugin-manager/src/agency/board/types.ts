/**
 * What the board shows of how much was used: beside one familiar's conversation, and on the page of its own.
 *
 * The host works all of it out of what it has on record (`nekopower/host/usage_board.py`); nobody asks a model
 * anything for it. Moments are seconds since the epoch, amounts are counted as the models count.
 *
 * Null always means that it is not known, because this kind of familiar does not say. It is never put as 0.
 */
import type { KindAccount } from '../summon/accounts'

/** How fast something was written, over the whole time a request took: waiting for the first word is part of it. */
export interface Pace { rate: number; written: number; seconds: number }

export type AllowancePart = 'requests' | 'read' | 'written'
/** What there is for a day, of the key that comes with the application. */
export interface DailyAllowance {
  parts: { of: AllowancePart; used: number; limit: number }[]
  /** The one that is used up the furthest. */
  tightest: AllowancePart
  /** How much of the day is over, 0 to 1. */
  elapsed: number
  resets_at: number
  exceeded: boolean
}

export interface MeterContext {
  used: number
  window: number
  /** From where on it gathers what was said into a summary. Null: the host does not do that for this kind. */
  compact_at: number | null
  /** Of its last request: what had been read by the one before, and what was new. */
  cached: number | null
  fresh: number | null
}
export interface MeterSpeed {
  turn: Pace | null
  last: Pace | null
  first_output_ms: number | null
  first_output_avg_ms: number | null
  thinking_seconds: number | null
  doing_seconds: number | null
  /** The last fourteen at most, the oldest first. `reused` is 0 to 1. */
  recent: { at: number; rate: number | null; reused: number | null }[]
}
export interface MeterCommission {
  id: string
  title: string
  status: string
  used: number
  limit: number | null
  requests: number
  started_at: number | null
  ended_at: number | null
}
export interface MeterHelper {
  commission_id: string
  session_id: string | null
  name: string
  kind: string
  preset: string
  status: string
  tokens: number | null
  requests: number | null
}
/** What is left of the user's account it works with, as its agent said it last. */
export interface OwnQuota { id: string; name: string; quota: KindAccount['quota'] }
export interface SessionMeter {
  kind: string
  reports: 'full' | 'context' | 'none'
  context: MeterContext | null
  speed: MeterSpeed | null
  allowance: { commission: MeterCommission | null; own?: OwnQuota | null; daily: DailyAllowance | null } | null
  helpers: MeterHelper[]
}
/** What there is in what it remembers. `rules` null: they are counted in with `brief`. */
export interface ContextParts { messages: number; tools: number; rules: number | null; brief: number; free: number; reserve: number }
export interface SessionContext { parts: ContextParts | null; estimated: boolean }

// -- the page -----------------------------------------------------------------------------------

export interface UsageCount { requests: number; tokens: number }
export type Outcome = 'done' | 'failed' | 'quiet'
export interface UsageDay { day: string; hours: UsageCount[]; kinds: Record<string, UsageCount> }
export interface UsageKind {
  kind: string
  reports: 'full' | 'context' | 'none'
  requests: number | null
  tokens: number | null
  read: number | null
  cached: number | null
  written: number | null
  outcomes: Record<Outcome, number>
  recent: { id: string; title: string; session_id: string | null; outcome: Outcome; at: number }[]
  cost: { amount: number; currency: string } | null
}
export interface UsageOverview {
  since: number
  until: number
  /** The oldest first; the last is today. */
  days: UsageDay[]
  total: UsageCount & { read: number; cached: number; written: number }
  /** The same number of days before that. */
  before: UsageCount
  /** The hour in which most was used, and what most of it went into. */
  peak: (UsageCount & { day: string; hour: number; commission: { id: string; title: string; session_id: string | null } | null }) | null
  daily: DailyAllowance | null
  /** Those that used most first. */
  kinds: UsageKind[]
}
export interface UsageRequest {
  id: number
  at: number
  kind: string
  session: { id: string; name: string } | null
  commission: { id: string; title: string } | null
  read: number
  cached: number
  fresh: number
  written: number
  thought: number | null
  seconds: number | null
  first_output_ms: number | null
  rate: number | null
  context: number | null
  window: number | null
  model: string | null
  /** Its work; the gathering of what was said into a summary; an answer given beside the work. */
  part: 'work' | 'summary' | 'aside'
  /** Another model had to answer. */
  fallback: boolean
  /** What the one before had read was read anew. */
  missed: boolean
  /** The one before it gathered what was said into a summary. */
  compacted: boolean
}
/** The latest first; `next` is passed as `before` for what is older. */
export interface UsageRequests { requests: UsageRequest[]; next: number | null }
