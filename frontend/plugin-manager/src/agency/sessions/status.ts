/** What a line of the session list shows of a familiar: one thing, the most pressing. */
import type { SessionRow } from '../journal/types'

export type RowStatus = 'waiting' | 'failed' | 'working' | 'helpers' | 'unread' | 'idle' | 'asleep'
export type Pose = 'idle' | 'working' | 'waiting' | 'sleeping' | 'success' | 'unlanded'

type Facts = Pick<SessionRow, 'state' | 'last_failed' | 'subagents_running' | 'unread'> & Partial<Pick<SessionRow, 'commission'>>

/** Stopped by the sign-in it works with, and by what of it; `either`: by that or by the network, which its program does not tell apart; `key`: the key it was given is refused, and nobody signs in with one. Any other reason: null. */
export type AccountStopKind = 'login' | 'key' | 'either' | 'gone' | 'quota'
const ACCOUNT_STOPS: Record<string, AccountStopKind> = { account_needs_login: 'login', account_or_network: 'either', account_gone: 'gone', account_quota: 'quota' }
export function accountStop(code: string | null | undefined, account: SessionRow['account']): AccountStopKind | null {
  const stop = ACCOUNT_STOPS[code ?? ''] ?? null
  return stop === 'login' && account?.key ? 'key' : stop
}
/** What it has in hand names a kind that will not start: that stays so, seen or not, until the user does something about it. */
export const isStuck = (row: Partial<Pick<SessionRow, 'commission'>>) => Boolean(row.commission?.stuck_on_runtime)

export function statusOf(row: Facts): RowStatus {
  if (row.state === 'waiting_user') return 'waiting'
  if (row.last_failed || isStuck(row)) return 'failed'
  if (row.state === 'working' || row.state === 'compacting') return 'working'
  if (row.subagents_running > 0) return 'helpers'
  if (row.unread) return 'unread'
  return row.state === 'asleep' ? 'asleep' : 'idle'
}
/** Whether something is going on that the user may want to see among the others. */
export const isPressing = (status: RowStatus) => status !== 'idle' && status !== 'asleep'

export function poseOf(row: Facts & Pick<SessionRow, 'unlanded'>): Pose {
  const status = statusOf(row)
  if (status === 'waiting') return 'waiting'
  if (status === 'failed') return 'unlanded'
  if (status === 'working' || status === 'helpers') return 'working'
  if (row.unlanded) return 'unlanded'
  if (status === 'unread') return 'success'
  return status === 'asleep' ? 'sleeping' : 'idle'
}
