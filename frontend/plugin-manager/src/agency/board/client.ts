/** What the board asks of the host. All of it is only read. */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import type { SessionContext, SessionMeter, UsageOverview, UsageRequests } from './types'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
const get = <T>(url: string, params?: Record<string, string | number>) => request.get<T, T>(url, { ...quiet, params }) as Promise<T>
const of = (session: string) => `/console/sessions/${encodeURIComponent(session)}/meter`

export const getMeter = (session: string) => get<SessionMeter>(of(session))
export const getContextParts = (session: string) => get<SessionContext>(`${of(session)}/context`)
export const getUsage = (days: number) => get<UsageOverview>('/console/usage', { days })
export const getRequests = (params: { days: number; before?: number; limit?: number; kind?: string; session?: string }) =>
  get<UsageRequests>('/console/usage/requests', params)
