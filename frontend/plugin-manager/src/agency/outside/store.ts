/**
 * The sessions of other programs: the list with what the user chose to see of it, and the ones that
 * were opened. What is chosen is kept by the window; the list is the host's.
 */
import { computed, reactive, ref, shallowReactive, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'
import { consoleErrorCode } from '@/api/console'
import type { SessionRow } from '../journal/types'
import { kindOf, registerKinds } from '../kinds'
import './names'
import { changeOutside, deleteOutside, getOutside, getOutsideSession, openOutside, refreshOutside } from './client'
import type { Told } from './client'
import type { OutsideKind, OutsideList, OutsideRow } from './types'

const KEY = 'neko-agency-outside'
const MOST = 10000
export const DAYS = [7, 30, 90, 0] as const
export type View = 'usual' | 'archived' | 'hidden'
interface Choice { days: number; view: View; account: string; off: string[] }
function kept(): Choice {
  const usual: Choice = { days: 30, view: 'usual', account: '', off: [] }
  try {
    const had = JSON.parse(localStorage.getItem(KEY) ?? '{}') as Partial<Choice>
    return {
      ...usual,
      days: DAYS.includes(had.days as (typeof DAYS)[number]) ? had.days! : usual.days,
      off: Array.isArray(had.off) ? had.off.filter((each) => typeof each === 'string') : usual.off,
    }
  } catch {
    return usual
  }
}
/** What the host said of why something did not work: the code without what it is of, and the other program's own words. */
export interface Refusal { code: string; detail: string }
export function refusalOf(failure: unknown): Refusal {
  const code = consoleErrorCode(failure) ?? ''
  const detail = (failure as { response?: { data?: { detail?: { message?: unknown } } } }).response?.data?.detail?.message
  return { code: code.startsWith('outside_') ? code.slice('outside_'.length) : code || 'failed', detail: typeof detail === 'string' ? detail : '' }
}

export const useOutsideStore = defineStore('agency-outside', () => {
  const choice = reactive(kept())
  watch(choice, ({ days, off }) => {
    try {
      localStorage.setItem(KEY, JSON.stringify({ days, off }))
    } catch {
      // Nowhere to keep it: it lasts as long as the window.
    }
  })
  const find = ref('')
  /** How far down the list was. */
  const at = ref(0)
  const list = shallowRef<OutsideList | null>(null)
  const failure = shallowRef<unknown>(null)
  /** Those that were opened, or told of one by one: the newest state of each. */
  const opened = shallowReactive(new Map<string, OutsideRow>())
  const reading = shallowReactive(new Set<string>())
  const unread = shallowReactive(new Map<string, Refusal>())
  /** What became of the folders of those that were given one set of sessions, or each their own (also where that did not work, and something was left behind), with nobody there to see it: told once there is (`OutsideDialogs`). */
  const untold = ref<Told[]>([])

  const abilities = computed(() => new Map((list.value?.abilities ?? []).map((each) => [each.runtime, each])))
  const can = (runtime: string): OutsideKind | null => abilities.value.get(runtime) ?? null

  /** What the user calls an account, by its id: told with the list. */
  const accountName = (id: string) => list.value?.accounts?.[id] || id

  let asked = 0
  /** How many times it is being asked for just now. */
  let waiting = 0
  async function load(): Promise<void> {
    const mine = ++asked
    waiting += 1
    try {
      const answer = await getOutside({
        days: choice.days, without: [...choice.off], account: choice.account, archived: choice.view === 'archived', hidden: choice.view === 'hidden', find: find.value.trim(), limit: MOST,
      })
      if (mine !== asked) return
      registerKinds(answer.abilities.filter((each) => kindOf(each.runtime).full === each.runtime)
        .map(({ runtime, display }) => ({ name: runtime, full: display, short: display.length > 12 ? display.slice(0, 12) : display, tag: kindOf(runtime).tag })))
      list.value = answer
      failure.value = null
    } catch (reason) {
      if (mine === asked) failure.value = reason
    } finally {
      waiting -= 1
    }
  }
  /** The list is on the screen. */
  const showing = ref(false)
  /**
   * While nothing is pushed, every few seconds, and each only once the last answer is here: the one that was opened, for as long as it
   * is shown (what opening it comes to tells of it as well), and the list where it is looked at (the host may have to start programs for it).
   */
  function poll(shown: string | null) {
    if (shown && shown === watched && !renewing && !reading.has(shown)) void renew(shown)
    if (showing.value && !waiting) void load()
  }
  /** Something of the list changed, likely more than one thing in a row: read once for all of them. */
  let soon: ReturnType<typeof setTimeout> | null = null
  function changed() {
    if (watched) void renew(watched)
    if (!list.value) return
    soon ??= setTimeout(() => {
      soon = null
      void load()
    }, 250)
  }
  async function refresh() {
    const before = asked
    try {
      await refreshOutside(choice.days)
    } catch (reason) {
      // What is there stays, and that it was not asked for anew is said: of what was there then, not of what was had since.
      if (before === asked) failure.value = reason
      return
    }
    await load()
  }

  const rowOf = (id: string) => opened.get(id) ?? list.value?.sessions.find((each) => each.id === id) ?? null
  /** Whether the host knows it as a session of another program: for an address that was opened without the list. */
  async function seek(id: string): Promise<boolean> {
    if (rowOf(id)) return true
    try {
      opened.set(id, (await getOutsideSession(id)).session)
      return true
    } catch {
      return false
    }
  }
  /** The one that was opened last: what becomes of it is asked for with each change of the list, which may not have it. */
  let watched = ''
  let renewed = 0
  /** How many times one is being asked for just now. */
  let renewing = 0
  async function renew(id: string) {
    const which = ++renewed
    renewing += 1
    try {
      const { session } = await getOutsideSession(id)
      if (which === renewed) opened.set(id, session)
    } catch (reason) {
      // The host has it no more: it was deleted, from another window. Else it stays as it was: the next word of it tells what became of it.
      const had = which === renewed && consoleErrorCode(reason) === 'no_session' ? rowOf(id) : null
      if (had) opened.set(id, { ...had, missing: true })
    } finally {
      renewing -= 1
    }
  }
  /** How often each was opened: what an earlier time comes to says nothing of the latest. */
  const times = new Map<string, number>()
  /** Have what is new of one read; the host goes on with that while it is shown. */
  async function open(id: string): Promise<boolean> {
    watched = id
    renewed += 1
    const mine = (times.get(id) ?? 0) + 1
    times.set(id, mine)
    const latest = () => times.get(id) === mine
    reading.add(id)
    unread.delete(id)
    try {
      const { session } = await openOutside(id)
      if (latest()) opened.set(id, session)
      return true
    } catch (reason) {
      if (!latest()) return false
      unread.set(id, refusalOf(reason))
      // Why may be that it is there no more: then that is on record by now.
      await renew(id)
      return false
    } finally {
      if (latest()) reading.delete(id)
    }
  }
  function put(row: OutsideRow) {
    opened.set(row.id, row)
    if (list.value) list.value = { ...list.value, sessions: list.value.sessions.map((each) => (each.id === row.id ? row : each)) }
  }
  async function change(id: string, what: Parameters<typeof changeOutside>[1]) {
    const { session, there } = await changeOutside(id, what)
    put(session)
    void load()
    return there
  }
  async function remove(id: string) {
    await deleteOutside(id)
    if (watched === id) {
      watched = ''
      // What was asked for before that is not to bring it back.
      renewed += 1
    }
    opened.delete(id)
    // At once: the list may not be had just now, and it is there no more.
    if (list.value) list.value = { ...list.value, sessions: list.value.sessions.filter((each) => each.id !== id) }
    void load()
  }
  return { choice, find, at, accountName, list, failure, opened, reading, unread, untold, can, showing, load, poll, changed, refresh, rowOf, seek, open, change, remove }
})

/** One of them as a line and a conversation of the agency's have it: nobody works in it, and nothing is in hand. */
export function sessionOf(row: OutsideRow, untitled: string): SessionRow {
  return {
    id: row.id, rev: 0, name: row.title || untitled, runtime: row.runtime, preset: '', avatar: '', label: '', title: '', leader: false,
    project: row.project || null, parent_id: null, forked_from: null, lasts: false, lanlan_name: null, state: 'idle', subagents_running: 0, unread: false,
    last_failed: false, unlanded: false, archived: false, last_active_at: row.updated_at ?? 0, doing: '', commission: null, ask: null, asks_behind: 0,
    workdir: row.workdir || null, tree: null, model: null, cursor: 0, read_cursor: 0,
  }
}
export const folderName = (path: string) => path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? path
