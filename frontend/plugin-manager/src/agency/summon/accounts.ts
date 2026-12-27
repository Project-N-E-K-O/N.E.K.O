/** The user's sign-ins in one kind (`GET /console/runtimes/{name}/accounts`), and what is said of them. */
import { onBeforeUnmount, ref, watch } from 'vue'
import type { Ref } from 'vue'
import { consoleErrorCode } from '@/api/console'
import { useNow } from '../useNow'
import type { Words } from '../words'
import { listAccounts } from './client'

export interface Meter { id: string; label: string; used_percent: number | null; window: string | null; resets_at: number | null; status: 'ok' | 'warning' | 'exceeded' | null }
/** What a sign-in by key is given; which of them a kind takes, it says itself (`key_fields`). */
export type AccountKey = Partial<Record<'key' | 'base_url' | 'model' | 'region', string>>
export interface KindAccount {
  id: string
  name: string
  /** `own`: the sign-in its program had before we came; it is not ours to rename or take away. `host`: none, it uses the model the user set up with us. */
  login: 'own' | 'subscription' | 'key' | 'host'
  state: 'ok' | 'unknown' | 'signing_in' | 'needs_login' | 'refused'
  code: string | null
  same_as: string | null
  identity: { email: string | null; plan: string | null; organization: string | null; label: string | null } | null
  quota: { read_at: number; pools: { id: string; label: string; state: 'available' | 'exhausted' | 'unavailable'; meters: Meter[] }[] } | null
  used_by: { session_id: string; name: string; state: string }[]
  can: { rename: boolean; sign_in: boolean; delete: boolean; check: boolean }
  /** Of `host` only: what that model is called. `code` says why it cannot be used just now. */
  model?: string | null
}

/** It was full again since it was read: what was read then is no longer so. */
const isOver = (at: number | null) => at !== null && at <= Date.now() / 1000
type Quota = Pick<KindAccount, 'quota'>
/** What pays for the work once the plan is used up, as Codex and Claude Code call it: no part of the plan, and of no use where it is not there. */
const BESIDE = new Set(['credits', 'extra_usage'])
/** What the two of them call the plan itself. */
const PLAN = new Set(['plan', 'codex'])
/** What Claude Code counts for one family of its models only. It may tell of that before it tells of the plan: until then nothing is known of that. */
const isOfSome = (pool: string) => pool.startsWith('seven_day_')
/** The plan itself, which everything it does counts by. There may be others: Claude Code has one of its own for some models, and whichever was told of first stands first. */
const planOf = (each: Quota) => each.quota?.pools.find((pool) => PLAN.has(pool.id)) ?? each.quota?.pools.find((pool) => !BESIDE.has(pool.id) && !isOfSome(pool.id)) ?? null
/** Something pays for more, once the plan is used up. */
export const paysBeside = (each: Quota) => (each.quota?.pools ?? []).some((pool) => BESIDE.has(pool.id) && pool.state === 'available')
/** `of`: what it is a meter of, where that is not the plan itself. */
export type OfMeter = Meter & { of: string }
export const metersOf = (each: Quota): OfMeter[] => (each.quota?.pools ?? []).flatMap((pool) => pool.meters.map((meter) => ({ ...meter, of: pool === planOf(each) ? '' : pool.label || pool.id }))).filter((meter) => meter.used_percent !== null && !isOver(meter.resets_at))
const planMeters = (each: Quota) => metersOf(each).filter((meter) => !meter.of)
/** In whole hundredths; none is left only where none is. */
export const leftIn = (meter: Meter) => Math.max(meter.used_percent! < 100 ? 1 : 0, Math.round(100 - meter.used_percent!))
/** Drawn as running out. Codex says nothing of that, and tells only how much was used. */
export const isNearly = (meter: Meter) => meter.status === 'warning' || meter.status === 'exceeded' || meter.used_percent! >= 80
/** How long a window is, in hours: the longest one is what an account is compared by. */
export function hoursOf(window: string | null): number {
  const [, amount, unit] = /^P(?:T(?=\d+H))?(\d+)([HDWM])$/.exec(window ?? '') ?? []
  return amount ? Number(amount) * { H: 1, D: 24, W: 168, M: 720 }[unit as 'H'] : 0
}
/** The one of the plan that runs out first. */
export const tightest = (each: Quota): Meter | null => [...planMeters(each)].sort((a, b) => b.used_percent! - a.used_percent!)[0] ?? null
/** So little is left of it that it is spoken of. What is full again within hours is not: that would be said over and over. */
export const lowMeter = (each: Quota): Meter | null => planMeters(each).filter((meter) => meter.used_percent! >= 90 && (!meter.window || hoursOf(meter.window) >= 24)).sort((a, b) => b.used_percent! - a.used_percent!)[0] ?? null
export const mainMeter = (each: KindAccount): Meter | null => [...planMeters(each)].sort((a, b) => hoursOf(b.window) - hoursOf(a.window))[0] ?? null
/** Used up: when it is full again, where that was said, and from when on it is not held against it in any case; null where it is not. */
function spentOf(each: KindAccount): { at: number | null; latest: number } | null {
  // The plan is, and nothing pays for more. What is left for some models only does not keep it at work.
  const plan = planOf(each)
  if (plan?.state !== 'exhausted' || paysBeside(each)) return null
  const full = plan.meters.filter((meter) => meter.status === 'exceeded' || (meter.used_percent ?? 0) >= 100).map((meter) => meter.resets_at)
  const at = full.length && full.every((each) => each !== null) ? Math.max(...(full as number[])) : null
  // Where that was not said: a whole window later it is full again, whenever that began; without one, it is not held against it for longer than a day.
  const latest = at ?? each.quota!.read_at + (Math.max(0, ...plan.meters.map((meter) => hoursOf(meter.window))) || 24) * 3600
  return { at, latest }
}
/** Used up, until then; null where it is not. What is running low is for its maker to say, never for us to reckon. */
export function spentUntil(each: KindAccount): { at: number | null } | null {
  const spent = spentOf(each)
  return spent && !isOver(spent.latest) ? { at: spent.at } : null
}
/** What stopped somebody a moment ago is used up, whatever was read of it before that; not every kind says so itself. */
export function usedUp(each: KindAccount, { at, since }: { at: number | null; since: number }): KindAccount {
  if ((each.quota && each.quota.read_at > since) || isOver(at)) return each
  const meters: Meter[] = [{ id: 'stopped', label: '', used_percent: 100, window: null, resets_at: at, status: 'exceeded' }]
  return { ...each, quota: { read_at: since, pools: [{ id: 'stopped', label: '', state: 'exhausted', meters }] } }
}
/** The model the user set up with us, and this kind cannot use it as it is: why, as a code there are words for. */
export const hostAmiss = (each: KindAccount): string | null => (each.login === 'host' ? each.code : null)
export const usable = (each: KindAccount) => (each.state === 'ok' || each.state === 'unknown') && !hostAmiss(each) && !spentUntil(each)
/**
 * The one to begin with: nobody works with it, and it has the most left. Where nothing is said of what is left: the one used last (`last`), or the first that is free.
 * The model the user set up with us costs them something else: it is taken only where it was used last, or nothing else can be.
 */
export function bestOf(accounts: readonly KindAccount[], last?: string | null): KindAccount | null {
  const left = (each: KindAccount) => { const meter = mainMeter(each); return meter ? leftIn(meter) : -1 }
  const can = accounts.filter(usable)
  const signedIn = can.filter((each) => each.login !== 'host')
  if (can.length > signedIn.length && (last === 'host' || !signedIn.length)) return can.find((each) => each.login === 'host')!
  return signedIn.sort((a, b) => Number(!!a.used_by.length) - Number(!!b.used_by.length) || left(b) - left(a) || Number(b.id === last) - Number(a.id === last))[0] ?? null
}
const UNNAMED: Record<string, string> = { own: 'kinds.page.ownAccount', host: 'kinds.page.hostModel' }
export function accountName(each: KindAccount, { t }: Pick<Words, 't'>): string {
  return each.name || t(UNNAMED[each.login] ?? 'kinds.page.noName')
}
/** The same where all that is known of it is its number and what it is called, as on a session's line. */
export const signInName = (each: { id: string; name: string }, { t }: Pick<Words, 't'>) => each.name || t(UNNAMED[each.id] ?? 'kinds.page.noName')
/** Who works with it now; of several, the one last moved and how many. */
export function usingWords(each: KindAccount, { t, n }: Pick<Words, 't' | 'n'>): string {
  const [first, ...more] = each.used_by
  return !first ? '' : more.length ? n('kinds.account.usingMore', more.length + 1, { name: first.name }) : t('kinds.account.using', { name: first.name })
}
/** When it is full again, from now on. */
export function backWords(at: number, { n }: Pick<Words, 'n'>, now = Date.now() / 1000): string {
  const hours = Math.max(1, Math.round((at - now) / 3600))
  return hours < 48 ? n('kinds.account.inHours', hours) : n('kinds.account.inDays', Math.round(hours / 24))
}
export function windowWords(meter: Meter & { of?: string }, { n }: Pick<Words, 'n'>): string {
  if (meter.of) return meter.of
  const hours = hoursOf(meter.window)
  return !hours ? meter.label : hours < 24 ? n('kinds.account.windowHours', hours) : n('kinds.account.windowDays', Math.round(hours / 24))
}
const SIGNING_MS = 2000
/** So many readings in a row that came to nothing are said; one is made up for by the next, a moment later. */
const MISSES = 3
/** Read again with every other kind that is looked at, and every other moment while the user signs in to one: that is done in another window. */
export function useAccounts(kind: Ref<string | null>) {
  const accounts = ref<KindAccount[]>([])
  const last = ref<string | null>(null)
  /** An empty list says nothing by itself: it may be on its way, or could not be read. Once there it stays, whatever becomes of a later reading. */
  const standing = ref<'reading' | 'there' | 'failed'>('reading')
  // Something may be full again while the page is just looked at: then all that goes by it is reckoned anew.
  watch(useNow(), (now, before) => {
    const due = (each: KindAccount) => [spentOf(each)?.latest, ...(each.quota?.pools ?? []).flatMap((pool) => pool.meters.map((meter) => meter.resets_at))].some((at) => at != null && at > before && at <= now)
    if (accounts.value.some(due)) accounts.value = [...accounts.value]
  })
  let later: ReturnType<typeof setTimeout> | undefined
  let gone = false
  // What was asked for before a change says nothing of it; nor does an answer that comes after a later one, as when one kind is looked at, another, and the first again.
  let changes = 0
  let asked = 0
  let missed = 0
  async function read() {
    clearTimeout(later)
    const name = kind.value
    const before = changes
    const mine = ++asked
    if (!name) return
    // One that is given none says so: that is an answer.
    const answer = await listAccounts(name).catch((error) => (consoleErrorCode(error) === 'accounts_none' ? { accounts: [], default: null } : null))
    if (gone || mine !== asked) return
    missed = answer ? 0 : missed + 1
    if (answer && before === changes) {
      last.value = answer.default
      accounts.value = answer.accounts
      standing.value = 'there'
    } else if (!answer && (standing.value === 'reading' || missed >= MISSES)) standing.value = 'failed'
    wait()
  }
  function wait() {
    clearTimeout(later)
    if (!gone && accounts.value.some((each) => each.state === 'signing_in')) later = setTimeout(() => void read(), SIGNING_MS)
  }
  /** As the host answered a change: the whole list, or the one that was changed. */
  function take(now: KindAccount[] | KindAccount) {
    changes += 1
    standing.value = 'there'
    if (Array.isArray(now)) accounts.value = now
    else accounts.value = accounts.value.some((each) => each.id === now.id) ? accounts.value.map((each) => (each.id === now.id ? now : each)) : [...accounts.value, now]
    wait()
  }
  /** Asked for by the user, after it could not be read. */
  function again() {
    standing.value = 'reading'
    void read()
  }
  watch(kind, () => { accounts.value = []; last.value = null; again() }, { immediate: true })
  onBeforeUnmount(() => { gone = true; clearTimeout(later) })
  return { accounts, last, standing, take, again }
}
