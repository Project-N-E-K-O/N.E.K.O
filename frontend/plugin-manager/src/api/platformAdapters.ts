import request, { type ErrorDisplayRequestConfig } from '@/utils/request'

export interface PlatformAdapterStatus {
  id: string
  platform: string
  name: string
  description: string
  mark: string
  capabilities: string[]
  state: 'stopped' | 'connecting' | 'connected' | 'reconnecting' | 'error' | 'unknown'
  configured: boolean
  status_error: boolean
}
const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
export const getPlatformAdapters = () =>
  request.get<{ adapters: PlatformAdapterStatus[] }, { adapters: PlatformAdapterStatus[] }>(
    '/console/platform-adapters', quiet)
export const getPlatformAdapter = (id: string) =>
  request.get<PlatformAdapterStatus, PlatformAdapterStatus>(
    `/console/platform-adapters/${encodeURIComponent(id)}`, quiet)
export const controlPlatformAdapter = (id: string, action: 'start' | 'stop') =>
  request.post<PlatformAdapterStatus, PlatformAdapterStatus>(
    `/console/platform-adapters/${encodeURIComponent(id)}/${action}`, {}, quiet)
