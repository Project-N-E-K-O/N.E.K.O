/** What the pages of the kinds ask of the host: the kinds there are, the sign-ins in one, whom a familiar may call in. */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import type { AccountKey, KindAccount } from './accounts'
import type { KindRow } from './kindRow'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
const get = <T>(url: string) => request.get<T, T>(url, quiet) as Promise<T>
const kindAt = (name: string) => `/console/runtimes/${encodeURIComponent(name)}`

/** `may_have`: whether one can be ticked for it at all. `applies`: from when a tick holds. */
export interface Partners {
  partners: { runtime: string; display?: string | null; note: string; available: boolean; code: string | null }[]
  always: string[]
  may_have: boolean
  why_not: string | null
  applies: 'next_commission'
}

export const listKinds = () => get<{ default: string; runtimes: KindRow[] }>('/console/runtimes')
/** Looked at anew each time; the list may be half a minute old. */
export const readKind = (name: string) => get<{ runtime: KindRow }>(kindAt(name)).then((answer) => answer.runtime)
/** What there is to install of one, and how far that is. No program is started to say so. */
export interface InstallState {
  can: boolean; version?: string | null; download_bytes?: number | null; unpacked_bytes?: number | null
  /** The program the desktop app of its maker has here. Where it `fits`, a small part is all that is missing, and the bytes are of that. `signs_in_apart`: the app's own sign-in is of no use to it. */
  desktop?: { version: string; fits: boolean; signs_in_apart: boolean; download_bytes: number | null; unpacked_bytes: number | null } | null
  /** The version of ours that is used; `adapter`: ours is the small part alone, which is of no use (`installed` is null) while the desktop app has nothing for it; `update`: there is another one now. */
  installed?: string | null; adapter?: boolean; update?: boolean
  doing: { done_bytes: number; total_bytes: number; unpacking: boolean } | null
}
/** `install_problem`: why the last try came to nothing; `short`: by how many bytes the disk was too full; `desktop`: it was the small part that was asked for. */
export interface InstallAnswer { installing: boolean; install: InstallState | null; install_error: string | null; install_problem: { code: string; short?: number; desktop?: boolean } | null }
export const readInstall = (name: string) => get<InstallAnswer>(`${kindAt(name)}/install`)
const does = <T>(url: string, data?: unknown) => request.post<T, T>(url, data, quiet) as Promise<T>
/** `desktop`: only what is missing beside the program of the desktop app. */
export const startInstall = (name: string, desktop = false) => does<unknown>(`${kindAt(name)}/install`, { desktop })
export const cancelInstall = (name: string) => does<InstallAnswer>(`${kindAt(name)}/install/cancel`)
export const uninstallKind = (name: string) => does<unknown>(`${kindAt(name)}/uninstall`)
export const listAccounts = (name: string) => get<{ accounts: KindAccount[]; default: string | null }>(`${kindAt(name)}/accounts`)
const accountAt = (name: string, id: string) => `${kindAt(name)}/accounts/${encodeURIComponent(id)}`
/** Its program may have to be started, twice over, and what is being read of an account's sessions is waited for: as long as the console's own server waits. */
const CHANGE_MS = 330_000
const ask = <T>(method: 'post' | 'patch' | 'delete', url: string, data?: unknown) => request.request<T, T>({ ...quiet, method, url, data, timeout: CHANGE_MS }) as Promise<T>
/** `window`: one was opened for the user to sign in in. Where none could be, `command` is what they run themselves, and `then` what they type after it. */
export interface SignIn { account: KindAccount; window: boolean; command: string; then: string | null }
/** `understood`: the user was told what a second sign-in of the same kind does and does not do. */
export const addSignIn = (kind: string, name: string, understood: boolean) => ask<SignIn>('post', `${kindAt(kind)}/accounts`, { login: 'subscription', name, understood })
export const addKey = (kind: string, name: string, key: AccountKey) => ask<{ account: KindAccount }>('post', `${kindAt(kind)}/accounts`, { login: 'key', name, ...key })
/** Has its program asked who is signed in and what is left. That takes seconds, and uses nothing up. */
export const checkAccount = (kind: string, id: string) => ask<{ account: KindAccount }>('post', `${accountAt(kind, id)}/check`)
/** Asks whether the sign-in that was there before us holds now; null where that is not known. */
export const askOwn = (kind: string) => checkAccount(kind, 'own').then((answer) => answer.account, () => null)
export const signInAgain = (kind: string, id: string) => ask<SignIn>('post', `${accountAt(kind, id)}/login`, {})
/** What is left out of `key` stays as it is. */
export const changeKey = (kind: string, id: string, key: AccountKey) => ask<{ account: KindAccount }>('post', `${accountAt(kind, id)}/login`, key)
export const renameAccount = (kind: string, id: string, name: string) => ask<{ account: KindAccount }>('patch', accountAt(kind, id), { name })
/** `kept`: where the folders are now that were put aside as its sessions came to be shared; they are not removed with it. `kept_later`: where all of them are once the host has started again. `undeleted`: where the rest of it is, where not all of it could be deleted. */
export const removeAccount = (kind: string, id: string) => ask<{ accounts: KindAccount[]; default: string; kept?: string[]; kept_later?: boolean; undeleted?: string | null }>('delete', accountAt(kind, id))
const partnersOf = (session: string) => `/console/familiars/${encodeURIComponent(session)}/partners`
export const readPartners = (session: string) => get<Partners>(partnersOf(session))
/** What is done about one kind: `note` is another note of one that is there still, and gives nobody leave that was taken away meanwhile. */
export interface PartnerChange {
  runtime: string
  does: 'add' | 'note' | 'remove'
  note: string
  /** With `note`: what it may take the place of. Where another stands there by now, that one stays. */
  was?: string[]
}
/** Those that are named, and no other: what another window did since stays done. */
export const changePartners = (session: string, changes: readonly PartnerChange[]) =>
  request.request<Partners, Partners>({ ...quiet, method: 'patch', url: partnersOf(session), data: { changes } }) as Promise<Partners>
