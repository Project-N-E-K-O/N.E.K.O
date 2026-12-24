/** What the pages ask of the host about the sessions of other programs. */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import type { OutsideList, OutsideRow } from './types'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
const ask = <T>(method: string, url: string, data?: unknown, timeout?: number) =>
  request.request<T, T>({ ...quiet, method, url, data, ...(timeout ? { timeout } : {}) }) as Promise<T>
const of = (id: string) => `/console/outside/${encodeURIComponent(id)}`
/** Another program is asked, which may have to be started first, and reads a long session for up to five minutes. */
const PATIENCE = 335_000

export interface OutsideChoice { days: number; without: string[]; account: string; archived: boolean; hidden: boolean; find: string; limit: number }
export const getOutside = (choice: OutsideChoice) =>
  request.get<OutsideList, OutsideList>('/console/outside', { ...quiet, params: choice, paramsSerializer: { indexes: null } }) as Promise<OutsideList>
export const refreshOutside = (days: number) => ask<{ success: boolean }>('post', '/console/outside/refresh', { days })
export const getOutsideSession = (id: string) => ask<{ session: OutsideRow }>('get', of(id))
export const openOutside = (id: string) => ask<{ session: OutsideRow }>('post', `${of(id)}/open`, {}, PATIENCE)
export const changeOutside = (id: string, what: { title: string } | { archived: boolean } | { hidden: boolean }) =>
  ask<{ session: OutsideRow; there: boolean }>('patch', of(id), what, PATIENCE)
export const deleteOutside = (id: string) => ask<{ success: boolean }>('delete', of(id), undefined, PATIENCE)
/** What became of it. `wrong`: it did not work, and all there is to say of that; nothing else is then. */
export type Told = Awaited<ReturnType<typeof shareOutside>> & { wrong?: string }
export const shareOutside = (runtime: string, on: boolean) =>
  ask<{ kept: string[]; differing: string[]; skipped: string[]; elsewhere: string[] }>('post', '/console/outside/share', { runtime, on }, PATIENCE)
