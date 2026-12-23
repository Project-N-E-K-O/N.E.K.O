/** What the pages of the kinds ask of the host: the kinds there are, the sign-ins in one, whom a familiar may call in. */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import type { KindAccount } from './accounts'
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
  applies: 'next_commission' | 'resummon'
}

export const listKinds = () => get<{ default: string; runtimes: KindRow[] }>('/console/runtimes')
/** Looked at anew each time; the list may be half a minute old. */
export const readKind = (name: string) => get<{ runtime: KindRow }>(kindAt(name)).then((answer) => answer.runtime)
export const listAccounts = (name: string) => get<{ accounts: KindAccount[]; default: string | null }>(`${kindAt(name)}/accounts`)
const partnersOf = (session: string) => `/console/familiars/${encodeURIComponent(session)}/partners`
export const readPartners = (session: string) => get<Partners>(partnersOf(session))
/** The whole list in the place of the one there was. */
export const writePartners = (session: string, partners: { runtime: string; note: string }[]) =>
  request.request<Partners, Partners>({ ...quiet, method: 'put', url: partnersOf(session), data: { partners } }) as Promise<Partners>
