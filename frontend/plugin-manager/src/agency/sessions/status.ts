/** What a line of the session list shows of a familiar: one thing, the most pressing. */
import type { SessionRow } from '../journal/types'

export type RowStatus = 'waiting' | 'failed' | 'working' | 'helpers' | 'unread' | 'idle' | 'asleep'
export type Pose = 'idle' | 'working' | 'waiting' | 'sleeping' | 'success' | 'unlanded'

type Facts = Pick<SessionRow, 'state' | 'last_failed' | 'subagents_running' | 'unread'> & Partial<Pick<SessionRow, 'commission'>>

/** Stopped by the sign-in it works with, and by what of it: that it is gone, whatever it was before that; `either`: by that or by the network, which its program does not tell apart; `key`: the key it was given is refused, and nobody signs in with one; `model`: the model set up with us, which it works with, is none it can use as that is now. Any other reason: null. */
export type AccountStopKind = 'login' | 'key' | 'either' | 'gone' | 'quota' | 'model'
const ACCOUNT_STOPS: Record<string, AccountStopKind> = { account_needs_login: 'login', account_or_network: 'either', account_gone: 'gone', account_quota: 'quota' }
export function accountStop(code: string | null | undefined, account: SessionRow['account']): AccountStopKind | null {
  const stop = ACCOUNT_STOPS[code ?? '']
  if (!stop) return code?.startsWith('host_model_') ? 'model' : null
  return account?.gone ? 'gone' : stop === 'login' && account?.key ? 'key' : stop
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
/**
 * How it is doing, for the line above its conversation. What did not get done is said there also once the user has seen it,
 * until it has something else in hand: in the list it is one of many, and here it is the one that is looked at. One that is
 * stuck with changes it left to be decided on is not stuck: that waits, and is said where the changes are.
 */
export function standingOf(row: Facts & Partial<Pick<SessionRow, 'tree'>>): RowStatus | 'stuck' {
  const status = statusOf(row)
  if (isStuck(row)) return status === 'waiting' ? status : 'stuck'
  // Over, most of them are asleep: nothing has them open any more. One that rests until a time it set has that in hand.
  if (status !== 'idle' && status !== 'asleep') return status
  const ended = row.commission?.status
  return ended === 'failed' ? 'failed' : ended === 'blocked' && !row.tree ? 'stuck' : status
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
