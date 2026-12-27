// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick, shallowRef } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/i18n'
import AllowanceCard from './board/AllowanceCard.vue'
import OwnGauges from './board/OwnGauges.vue'
import SmallNumbers from './board/SmallNumbers.vue'
import type { SessionMeter } from './board/types'
import type { SessionRow } from './journal/types'
import AccountPick from './summon/AccountPick.vue'
import { isNearly, leftIn, lowMeter, mainMeter, metersOf, spentUntil, tightest, windowWords } from './summon/accounts'
import type { KindAccount, Meter } from './summon/accounts'
import { useQuotaNote } from './quotaNote'
import { useAgencyStore } from './store'
import { piecesOf } from './strong'
import { provideWords, useWords } from './words'

const NOW = Date.now() / 1000
type Pools = NonNullable<KindAccount['quota']>['pools']
const meter = (used_percent: number | null, more: Partial<Meter> = {}): Meter => ({ id: 'seven_day', label: 'Weekly limit', used_percent, window: 'P7D', resets_at: NOW + 2 * 86400, status: null, ...more })
const pool = (id: string, state: Pools[number]['state'] | null, meters: Meter[], label = id) => ({ id, label, state, meters }) as Pools[number]
/** As the two of them told it on a real computer on 2026-12-23. */
const codex = (used: number, state: 'exhausted' | null = null) => [pool('codex', state, [meter(used)]), pool('credits', 'exhausted', [meter(null, { id: 'balance', window: null, resets_at: null, status: 'exceeded' })])]
const claude = (used: number, state: 'available' | 'exhausted' = 'available', extra: 'available' | 'unavailable' = 'unavailable') => [
  pool('plan', state, [meter(used, { status: used >= 80 ? 'warning' : 'ok' })]), pool('extra_usage', extra, []), pool('seven_day_fable', 'available', [meter(25)], 'Fable weekly'),
]
const account = (pools: Pools, more: Partial<KindAccount> = {}) => ({ id: 'acc_1', name: '公司那个号', login: 'subscription', state: 'ok', used_by: [], quota: { read_at: NOW - 60, pools }, ...more }) as unknown as KindAccount

let unmount: (() => void) | null = null
function show(setup: () => () => unknown) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(defineComponent({ setup: () => setup() as () => never })) } }))
  app.use(i18n).use(createPinia()).use(ElementPlus).mount(host)
  unmount = () => { app.unmount(); host.remove() }
  return host
}
beforeEach(() => { localStorage.clear(); i18n.global.locale.value = 'zh-CN' })
afterEach(() => { unmount?.(); unmount = null })

describe('what is left of an account, as real ones tell it', () => {
  it('goes by the plan itself: not by what pays beside it, nor by what is counted for some models only', () => {
    expect(tightest(account(codex(78)))!.used_percent).toBe(78)
    const fable = account([...claude(40).slice(0, 2), pool('seven_day_fable', 'available', [meter(96)], 'Fable weekly')])
    expect([tightest(fable)!.used_percent, mainMeter(fable)!.used_percent, lowMeter(fable)]).toEqual([40, 40, null])
    // Whichever of them was told of first.
    const turned = account([...claude(100, 'exhausted')].reverse())
    expect([tightest(turned)!.used_percent, Boolean(spentUntil(turned))]).toEqual([100, true])
    // Where only the one for some models was told of, nothing is known of the plan: used up, it is not taken for that.
    const some = account([pool('seven_day_fable', 'exhausted', [meter(100, { status: 'exceeded' })], 'Fable weekly')])
    expect([tightest(some), lowMeter(some), spentUntil(some)]).toEqual([null, null, null])
  })
  it('is nothing where the plan is used up, though something is left for some models, unless something pays for more', () => {
    expect([codex(100, 'exhausted'), claude(100, 'exhausted'), claude(100, 'exhausted', 'available'), codex(99), claude(99)].map((each) => Boolean(spentUntil(account(each))))).toEqual([true, true, false, false, false])
    expect(spentUntil(account(claude(100, 'exhausted')))!.at).toBe(NOW + 2 * 86400)
    // Codex says of its credits, too, that there are none, and never when there will be: that is not waited for.
    expect(spentUntil(account(codex(100, 'exhausted')))!.at).toBe(NOW + 2 * 86400)
    // That the one for some models is back later holds nothing up.
    const both = (at: number | null) => account([pool('plan', 'exhausted', [meter(100, { status: 'exceeded', resets_at: at })]), pool('seven_day_fable', 'exhausted', [meter(100, { resets_at: NOW + 6 * 86400 })])])
    expect(spentUntil(both(NOW + 3600))!.at).toBe(NOW + 3600)
    expect(spentUntil(both(NOW - 5))).toBeNull()
    expect(spentUntil(both(null))!.at).toBeNull()
  })
  it('names what is counted apart, so that no two lines are called the same', () => {
    let lines: string[] = []
    show(() => { const words = useWords(); lines = metersOf(account(claude(40))).map((each) => windowWords(each, words)); return () => null })
    expect(lines).toEqual(['7 天', 'Fable weekly'])
  })
  it('is drawn as running out from the same share on, whether or not its kind says so', () => {
    expect([meter(79), meter(80), meter(81, { status: 'ok' }), meter(40, { status: 'warning' })].map(isNearly)).toEqual([false, true, true, true])
    // One of a kind that never says so is not drawn that way while there is plenty.
    const host = show(() => () => h(AccountPick, { accounts: [account(codex(12)), account(codex(88), { id: 'acc_2' })], modelValue: null }))
    expect([...host.querySelectorAll('.left')].map((bar) => bar.classList.contains('left--low'))).toEqual([false, true])
  })
  it('is no more than there is: none only where none is left, and spoken of from a tenth on, not from what is rounded to one', () => {
    // Of two that are rounded to the same, the one that runs out first is the one that is drawn so.
    const two = account([pool('codex', null, [meter(79.6, { id: 'a', window: 'PT5H' }), meter(80, { id: 'b' })])])
    expect([tightest(two)!.id, isNearly(tightest(two)!)]).toEqual(['b', true])
    expect([99.6, 100, 104, 89.6, 90.4].map((used) => leftIn(meter(used)))).toEqual([1, 0, 0, 10, 10])
    expect([89.6, 90].map((used) => Boolean(lowMeter(account(codex(used)))))).toEqual([false, true])
  })
  it('is one color in every place, also where its kind says that it is running out long before', () => {
    const own = account([pool('plan', 'available', [meter(40, { status: 'warning' })])])
    const host = show(() => () => h(OwnGauges, { own }))
    const bar = host.querySelector<HTMLElement>('.nk-gauge')!
    expect([bar.dataset.tone, bar.style.getPropertyValue('--p')]).toEqual(['high', '40%'])
  })
  it('says in its card that it will stop, unless something pays for more; and that nothing is known, where that is so', () => {
    const card = (pools: Pools) => { const host = show(() => () => h(AllowanceCard, { allowance: { commission: null, own: account(pools), daily: null } })); const said = host.querySelector('.none')?.textContent ?? ''; const big = host.querySelector('.mcard__head strong')!.textContent; unmount!(); return [big, said] }
    expect(card(codex(91))).toEqual(['9%', '用完了它会停在半路，不会自己换号'])
    expect(card(claude(91, 'available', 'available'))).toEqual(['9%', ''])
    // Full again since, and nothing was read of it yet: that is not to have done nothing.
    expect(card([pool('codex', null, [meter(60, { resets_at: NOW - 10 })])])).toEqual(['—', '现在不知道还剩多少'])
  })
  it('is not told any more once it is full again, also where nothing new was read of it by then', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(NOW * 1000)
      const own = account([pool('codex', null, [meter(91, { resets_at: NOW + 30 })])])
      const allowance = { commission: null, own, daily: null }
      const numbers = { kind: 'codex', reports: 'context', context: null, speed: null, helpers: [], allowance } as SessionMeter
      const host = show(() => () => [h(OwnGauges, { own }), h(SmallNumbers, { session: 's', meter: numbers }), h(AllowanceCard, { allowance })])
      const told = () => [host.querySelectorAll('.nk-gauge').length, host.querySelector('[data-testid="number-allowance"]')!.textContent, host.querySelector('.mcard__head strong')!.textContent]
      expect(told()).toEqual([2, '还剩 9%', '9%'])
      await vi.advanceTimersByTimeAsync(32_000)
      expect(told()).toEqual([0, '—', '—'])
    } finally {
      vi.useRealTimers()
    }
  })
  it('stands under the input in place of what a thing used, which such a kind does not say', () => {
    const numbers = { kind: 'codex', reports: 'context', context: null, speed: null, helpers: [], allowance: { commission: null, own: account(codex(91)), daily: null } } as SessionMeter
    const host = show(() => () => h(SmallNumbers, { session: 's', meter: numbers }))
    const number = host.querySelector('[data-testid="number-allowance"]')!
    expect(number.textContent).toBe('还剩 9%')
    expect(number.querySelector<HTMLElement>('.nk-ring')!.dataset.tone).toBe('high')
  })
})

describe('that little is left', () => {
  const meterOf = (pools: Pools, more: Partial<KindAccount> = {}, kind = 'codex') => ({ kind, reports: 'context', allowance: { commission: null, own: account(pools, more), daily: null } }) as unknown as SessionMeter
  function note(at: SessionMeter, { several = true, row = {} as SessionRow } = {}) {
    const live = shallowRef(at)
    let found!: ReturnType<typeof useQuotaNote>
    show(() => {
      const store = useAgencyStore()
      if (several) store.several.add(at.kind)
      found = useQuotaNote(() => live.value, () => row, useWords())
      return () => null
    })
    return { live, seen: () => { found.seen(); return nextTick() }, said: () => piecesOf(found.said.value).map((each) => (each.strong ? `*${each.text}*` : each.text)).join('') }
  }
  it('is said with whose account, how much, and when it is full again', () => {
    expect(note(meterOf(codex(91))).said()).toBe('*公司那个号*这一周只剩 *9%*，2 天后回满')
    unmount!()
    expect(note(meterOf(codex(100))).said()).toBe('*公司那个号*的额度用完了，2 天后回满')
    unmount!()
    // It goes on where something else pays for that.
    expect(note(meterOf(claude(100, 'exhausted', 'available'), {}, 'claude-code')).said()).toBe('*公司那个号*的套餐额度用完了，现在用的是额外用量，2 天后回满')
    unmount!()
    // The only one of its kind has no name anybody knows it by.
    expect(note(meterOf(codex(91)), { several: false }).said()).toBe('*Codex* 这一周只剩 *9%*，2 天后回满')
  })
  it('is not said while there is more, nor of what is full again within hours, nor where it has stopped by that', () => {
    const quiet = [meterOf(codex(89)), meterOf([pool('p', 'available', [meter(97, { window: 'PT5H' })])]), meterOf(claude(85), {}, 'claude-code')]
    for (const each of quiet) { expect(note(each).said()).toBe(''); unmount!() }
    const stuck = { commission: { stuck_on_runtime: { wanted: 'codex', reason: '', code: 'account_quota' } } } as unknown as SessionRow
    expect(note(meterOf(codex(96)), { row: stuck }).said()).toBe('')
  })
  it('is over once it is full again, also where nothing new was read of it by then', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(NOW * 1000)
      const one = note(meterOf([pool('codex', null, [meter(91, { resets_at: NOW + 30 })])]))
      expect(one.said()).not.toBe('')
      await vi.advanceTimersByTimeAsync(32_000)
      expect(one.said()).toBe('')
    } finally {
      vi.useRealTimers()
    }
  })
  it('is put away for the account, in every conversation, and until it is full again', async () => {
    const one = note(meterOf(codex(91)))
    await one.seen()
    expect(one.said()).toBe('')
    unmount!()
    const other = note(meterOf(codex(97)))
    expect(other.said()).toBe('')
    // Another account is another matter; so is this one once it was full again.
    other.live.value = meterOf(codex(91), { id: 'acc_2', name: '备用' })
    await nextTick()
    expect(other.said()).toContain('*备用*')
    unmount!()
    localStorage.setItem('neko-agency-quota-seen', JSON.stringify({ 'codex/acc_1': NOW - 5 }))
    expect(note(meterOf(codex(91))).said()).not.toBe('')
  })
})
