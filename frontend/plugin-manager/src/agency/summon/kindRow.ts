/**
 * What the pages know of one kind of familiar, and how it stands. The host lists the kinds
 * (`GET /console/runtimes`); what it says of one in full is asked for by name.
 */
import type { NekoIconDef } from 'virtual:neko-icons'
import { iconChart, iconChat, iconShield } from 'virtual:neko-icons'
import type { KindAbilities } from '../journal/types'
import type { Pose } from '../sessions/status'
import type { Words } from '../words'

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
  /** Why it cannot be used, where it is not installed: a code, never the host's own words. */
  reason?: 'not_installed' | 'too_old' | 'no_version' | 'node' | null
  signed_in?: boolean | null
  version?: string | null
  min_version?: string | null
  path?: string | null
  install_help?: string | null
  /** The host fetches it itself, and how large that is. */
  installable?: boolean
  download_bytes?: number | null
  downloaded_bytes?: number | null
  /** How its sign-ins work; null for the kinds that go by the host's own models. */
  accounts?: { subscription: 'many' | 'own_only' | 'none'; key: boolean; quota: 'none' | 'before_session' | 'after_session'; count: number; default: string } | null
}

/**
 * `house`: comes with the host. `ready`: installed, and nothing known against it. `away`: not installed.
 * `coming`: being fetched. `old`, `unread`, `node`: its program is there and cannot be used as it is.
 */
export type KindState = 'house' | 'ready' | 'signin' | 'broken' | 'old' | 'unread' | 'node' | 'away' | 'coming'

export function stateOf(row: KindRow): KindState {
  if (row.name === 'builtin') return 'house'
  if (row.installing) return 'coming'
  if (!row.installed) return row.reason === 'too_old' ? 'old' : row.reason === 'no_version' ? 'unread' : row.reason === 'node' ? 'node' : 'away'
  if (row.signed_in === false) return 'signin'
  return row.last_error ? 'broken' : 'ready'
}
export const canCome = (state: KindState) => state === 'house' || state === 'ready'
/** Its program is on this computer, whether or not it can be used. */
export const isHere = (state: KindState) => state !== 'away' && state !== 'coming'

export const poseFor = (state: KindState): Pose =>
  state === 'house' ? 'success' : state === 'ready' ? 'idle' : state === 'away' ? 'sleeping' : state === 'coming' ? 'working' : 'waiting'
/** Above its head: a lock where it has to be signed in to, an exclamation mark where something is wrong with it. */
export const markFor = (state: KindState): 'lock' | 'bad' | null =>
  state === 'signin' ? 'lock' : ['broken', 'old', 'unread', 'node'].includes(state) ? 'bad' : null
/** How it is said to be doing: well, in need of the user, or simply not there. */
export const toneOf = (state: KindState): 'ok' | 'warn' | 'off' => (canCome(state) ? 'ok' : state === 'away' || state === 'coming' ? 'off' : 'warn')

export interface Ability { icon: NekoIconDef; words: string; heed: boolean }
/** The three things to know before trusting it with work, in plain words. */
export function abilitiesOf(able: KindAbilities, { t }: Pick<Words, 't'>): Ability[] {
  return [
    { icon: iconShield, words: t(`kind.asks.${able.asks_before}.long`), heed: able.asks_before !== 'every_tool' },
    { icon: iconChat, words: t(able.steer_mid_turn ? 'kind.hears.now' : 'kind.hears.later'), heed: false },
    { icon: iconChart, words: t(able.usage === 'none' ? 'kinds.page.can.noUsage' : `kind.usage.${able.usage}`), heed: able.usage === 'none' },
  ]
}
