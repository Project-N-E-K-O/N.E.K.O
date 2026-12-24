/** How long and how many messages a commission in another maker's program may take before it asks. These do not say what they use, so there is no limit on that. */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
/** `value`, `default`: null where there is no limit. */
export interface Limit { value: number | null; set: number | null; default: number | null; min: number; max: number }
export interface WorkLimit { seconds: Limit; messages: Limit }

export const readWorkLimit = () => request.get<WorkLimit, WorkLimit>('/console/work-limit', quiet) as Promise<WorkLimit>
/** What is left out stays as it is. */
export const setWorkLimit = (changes: { seconds?: number; messages?: number }) =>
  request.request<WorkLimit, WorkLimit>({ ...quiet, method: 'post', url: '/console/work-limit', data: changes }) as Promise<WorkLimit>
