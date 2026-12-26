/**
 * What the pages know of one kind of familiar, and how it stands. The host lists the kinds
 * (`GET /console/runtimes`); what it says of one in full is asked for by name.
 */
import type { NekoIconDef } from 'virtual:neko-icons'
import { iconChart, iconChat, iconShield } from 'virtual:neko-icons'
import type { KindAbilities } from '../journal/types'
import type { Pose } from '../sessions/status'
import type { Words } from '../words'
import type { InstallState } from './client'

/** One of the fields of a sign-in by key; with `choices` it is one of those. */
export interface KeyField { name: 'key' | 'base_url' | 'model' | 'region'; required: boolean; choices?: string[] }
export interface KindRow {
  name: string
  display?: string
  installed: boolean
  default: boolean
  capabilities: KindAbilities
  last_error: string | null
  sessions: number
  installing: boolean
  install_error: string | null
  /** Which one it is, in its own words; null where it cannot be used. */
  version?: string | null
  min_version?: string | null
  /** Why it cannot be used: which program, the version there is and the one it takes (numbers only). */
  problem?: { code: string; program: string; have: string | null; need: string | null } | null
  /** It is one the host installed for the user; `installable`: it is one the host can. */
  managed?: boolean
  installable?: boolean
  /** How its sign-ins work; null for the kinds that go by the host's own models. */
  accounts?: {
    subscription: 'many' | 'own_only' | 'none'; key: boolean; key_fields: KeyField[]; quota: 'none' | 'before_session' | 'after_session'; count: number; default: string
    /** `unknown` is not `no`: nobody has asked yet. */
    signed_in: 'yes' | 'no' | 'unknown'
    /** The model the user set up with us, for a kind that can use one: what it is called, and why it cannot be used just now. */
    host?: { model: string | null; code: string | null }
  } | null
  /** Asked for one kind by its name only. */
  installation?: { path: string | null; install_help: string | null; sign_in?: { command: string; then: string | null } | null; install?: InstallState | null } | null
}

/**
 * `house`: comes with the host. `ready`: installed, and nothing known against it. `away`: not installed.
 * `coming`: being fetched. `old`, `unread`, `node`: its program is there and cannot be used as it is.
 * `tripped`: it did not start the last time. The host forgets that only once it has started again, so
 * nothing stands in the way of trying: one that could not be summoned for it would never be forgiven.
 */
export type KindState = 'house' | 'ready' | 'tripped' | 'signin' | 'broken' | 'old' | 'unread' | 'node' | 'away' | 'coming'

const PROBLEMS: Record<string, KindState> = { runtime_too_old: 'old', runtime_version_unknown: 'unread', runtime_node_too_old: 'node', runtime_not_started: 'broken' }
export function stateOf(row: KindRow): KindState {
  if (row.name === 'builtin') return 'house'
  // One that is there is used while another version of it is fetched.
  if (row.installing && !row.installed) return 'coming'
  if (!row.installed) return PROBLEMS[row.problem?.code ?? ''] ?? 'away'
  if (row.accounts?.signed_in === 'no') return 'signin'
  return row.last_error ? 'tripped' : 'ready'
}
/** Those that come with us, or are ours to install; the others are programs of the user's own. */
export const isOurs = (row: Pick<KindRow, 'name'>) => row.name === 'builtin' || row.name === 'dsh'
/** Those the host can fetch: ours, and a few of another maker's. */
export const canFetch = (row: Pick<KindRow, 'name' | 'installable'>) => row.name === 'dsh' || !!row.installable
/** Another maker's has sign-ins. The list has none of one whose cannot be read just then either: only the answer for it by its name tells that from being given none. */
export const hasSignIns = (row: Pick<KindRow, 'name'>) => !isOurs(row)
export const canCome = (state: KindState) => state === 'house' || state === 'ready' || state === 'tripped'
/** Its program is on this computer, whether or not it can be used. */
export const isHere = (state: KindState) => state !== 'away' && state !== 'coming'

export const poseFor = (state: KindState): Pose =>
  state === 'house' ? 'success' : state === 'ready' || state === 'tripped' ? 'idle' : state === 'away' ? 'sleeping' : state === 'coming' ? 'working' : 'waiting'
/** Above its head: a lock where it has to be signed in to, an exclamation mark where something is wrong with it. */
export const markFor = (state: KindState): 'lock' | 'bad' | null =>
  state === 'signin' ? 'lock' : ['broken', 'old', 'unread', 'node'].includes(state) ? 'bad' : null
/** How it is said to be doing: well, in need of the user, or simply not there. */
export const toneOf = (state: KindState): 'ok' | 'warn' | 'off' => (state === 'tripped' ? 'warn' : canCome(state) ? 'ok' : state === 'away' || state === 'coming' ? 'off' : 'warn')

/** It is there and cannot be used: said in the same words on every page, and why beside it. */
export const isBroken = (state: KindState) => markFor(state) === 'bad'
export const stateWords = (state: KindState, { t }: Pick<Words, 't'>) => t(`kinds.state.${isBroken(state) ? 'broken' : state === 'tripped' ? 'ready' : state}`)
/** What she says of one that cannot be used: only where it is the version does an update help. */
export const saidOfBroken = (state: KindState) => (state === 'old' || state === 'node' ? 'kinds.her.old' : 'kinds.her.broken')
export function whyWords(row: KindRow, { t }: Pick<Words, 't'>): string {
  const state = stateOf(row)
  if (state === 'tripped') return t('kinds.why.tripped')
  if (!isBroken(state)) return ''
  const need = row.problem?.need
  return t(`kinds.why.${need && (state === 'old' || state === 'node') ? `${state}Need` : state}`, { need: need ?? '' })
}

/** What it asks before doing. Of one that was not seen at work yet, what its papers say is no promise. */
export const asksOf = (able: KindAbilities) => (able.tried === false ? 'untried' : able.asks_before)
export interface Ability { icon: NekoIconDef; words: string; heed: boolean }
/** The three things to know before trusting it with work, in plain words. */
export function abilitiesOf(able: KindAbilities, { t }: Pick<Words, 't'>): Ability[] {
  return [
    { icon: iconShield, words: t(`kind.asks.${asksOf(able)}.long`), heed: asksOf(able) !== 'every_tool' },
    { icon: iconChat, words: t(able.steer_mid_turn ? 'kind.hears.now' : 'kind.hears.later'), heed: false },
    { icon: iconChart, words: t(`kind.usage.${able.usage}`), heed: able.usage === 'none' },
  ]
}
