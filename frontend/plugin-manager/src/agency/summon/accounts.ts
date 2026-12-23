/** The user's sign-ins in one kind (`GET /console/runtimes/{name}/accounts`), and what is said of them. */
import { ref, watch } from 'vue'
import type { Ref } from 'vue'
import type { Words } from '../words'

export interface Meter { id: string; label: string; used_percent: number | null; window: string | null; resets_at: number | null; status: 'ok' | 'warning' | 'exceeded' | null }
export interface KindAccount {
  id: string
  name: string
  /** `own`: the sign-in its program had before we came; it is not ours to rename or take away. */
  login: 'own' | 'subscription' | 'key'
  state: 'ok' | 'unknown' | 'signing_in' | 'needs_login' | 'refused'
  code: string | null
  same_as: string | null
  identity: { email: string | null; plan: string | null; organization: string | null; label: string | null } | null
  quota: { read_at: number; pools: { id: string; label: string; state: 'available' | 'exhausted' | 'unavailable'; meters: Meter[] }[] } | null
  used_by: { session_id: string; name: string; state: string }[]
  can: { rename: boolean; sign_in: boolean; delete: boolean; check: boolean }
}

export const metersOf = (each: KindAccount): Meter[] => (each.quota?.pools ?? []).flatMap((pool) => pool.meters).filter((meter) => meter.used_percent !== null)
export const leftIn = (meter: Meter) => Math.max(0, Math.round(100 - meter.used_percent!))
/** How long a window is, in hours: the longest one is what an account is compared by. */
function hoursOf(window: string | null): number {
  const [, amount, unit] = /^P(?:T(?=\d+H))?(\d+)([HDWM])$/.exec(window ?? '') ?? []
  return amount ? Number(amount) * { H: 1, D: 24, W: 168, M: 720 }[unit as 'H'] : 0
}
export const mainMeter = (each: KindAccount): Meter | null => [...metersOf(each)].sort((a, b) => hoursOf(b.window) - hoursOf(a.window))[0] ?? null
/** Used up, until then; null where it is not. What is running low is for its maker to say, never for us to reckon. */
export function spentUntil(each: KindAccount): { at: number | null } | null {
  const pools = each.quota?.pools ?? []
  if (!pools.length || !pools.every((pool) => pool.state === 'exhausted')) return null
  const full = pools.flatMap((pool) => pool.meters).filter((meter) => meter.status === 'exceeded' || (meter.used_percent ?? 0) >= 100).map((meter) => meter.resets_at)
  return { at: full.length && full.every((at) => at !== null) ? Math.max(...(full as number[])) : null }
}
export const usable = (each: KindAccount) => (each.state === 'ok' || each.state === 'unknown') && !spentUntil(each)
/** The one to begin with: nobody works with it, and it has the most left. Where nothing is said of what is left: the one used last (`last`), or the first that is free. */
export function bestOf(accounts: readonly KindAccount[], last?: string | null): KindAccount | null {
  const left = (each: KindAccount) => { const meter = mainMeter(each); return meter ? leftIn(meter) : -1 }
  return accounts.filter(usable).sort((a, b) => Number(!!a.used_by.length) - Number(!!b.used_by.length) || left(b) - left(a) || Number(b.id === last) - Number(a.id === last))[0] ?? null
}
export function accountName(each: KindAccount, { t }: Pick<Words, 't'>): string {
  return each.name || t(each.login === 'own' ? 'kinds.page.ownAccount' : 'kinds.page.noName')
}
/** Who works with it now; of several, the one last moved and how many. */
export function usingWords(each: KindAccount, { t }: Pick<Words, 't'>): string {
  const [first, ...more] = each.used_by
  return !first ? '' : more.length ? t('kinds.account.usingMore', { name: first.name, count: more.length + 1 }) : t('kinds.account.using', { names: first.name })
}
/** When it is full again, from now on. */
export function backWords(at: number, { t }: Pick<Words, 't'>, now = Date.now() / 1000): string {
  const hours = Math.max(1, Math.round((at - now) / 3600))
  return hours < 48 ? t('kinds.account.inHours', { count: hours }) : t('kinds.account.inDays', { count: Math.round(hours / 24) })
}
export function windowWords(meter: Meter, { t }: Pick<Words, 't'>): string {
  const hours = hoursOf(meter.window)
  return !hours ? meter.label : hours < 24 ? t('kinds.account.windowHours', { count: hours }) : t('kinds.account.windowDays', { count: Math.round(hours / 24) })
}
/** Read again with every other kind that is looked at. */
export function useAccounts(kind: Ref<string | null>) {
  const accounts = ref<KindAccount[]>([])
  const last = ref<string | null>(null)
  watch(kind, async (name) => {
    accounts.value = []
    if (!name) return
    const read = await fetch(`/console/runtimes/${encodeURIComponent(name)}/accounts`).then((answer) => (answer.ok ? answer.json() : null)).catch(() => null)
    if (kind.value !== name) return
    last.value = read?.default ?? null
    accounts.value = read?.accounts ?? []
  }, { immediate: true })
  return { accounts, last }
}
