import request, { type ErrorDisplayRequestConfig } from '@/utils/request'

export interface QQStatus {
  id: string
  platform: string
  plugin_id: string
  state: 'stopped' | 'connecting' | 'connected' | 'reconnecting' | 'error'
  error: string
  last_inbound: string
  last_delivery?: string
  invalid_fields?: string[]
  received: number
  sent: number
  secret_configured: boolean
  config: { app_id: string; sandbox: boolean; revision: number; auto_connect?: boolean }
}
const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
export const getQQStatus = () =>
  request.get<QQStatus, QQStatus>('/console/adapters/qq-official', quiet)
export const saveQQConfig = (data: QQStatus['config'] & { client_secret?: string }) =>
  request.post<QQStatus, QQStatus>('/console/adapters/qq-official/config', data, quiet)
export const setQQAutoConnect = (auto_connect: boolean, revision: number) =>
  request.post<QQStatus, QQStatus>('/console/adapters/qq-official/auto-connect', { auto_connect, revision }, quiet)
export const startQQ = () =>
  request.post<QQStatus, QQStatus>('/console/adapters/qq-official/start', {}, quiet)
export const stopQQ = () =>
  request.post<QQStatus, QQStatus>('/console/adapters/qq-official/stop', {}, quiet)
export function messengerError(error: unknown): string {
  const code = (error as { response?: { data?: { detail?: { code?: string } } } })?.response?.data
    ?.detail?.code
  const messages: Record<string, string> = {
    qq_qr_in_progress: '请先完成或取消扫码，再修改自动连接设置。',
    qq_qr_unavailable: '暂时无法连接 QQ 扫码服务，请重新生成二维码或使用手动配置。',
    qq_qr_session_missing: '扫码会话已失效，请重新生成二维码。',
    qq_qr_invalid_result: '扫码结果校验失败，凭据未保存，请重试。',
    nekopower_disabled: '请先在本体中开启喵能力，再启动 QQ 连接。',
    settings_changed_reload: '配置已在其他页面修改，请重新加载后再保存。',
    platform_already_bound: 'QQ 已绑定其他适配器，请先停止并在会话管理中解除旧绑定。',
    stop_before_configuring: '请先停止连接，再修改配置。',
    qq_credentials_required: '请先保存 AppID 和 AppSecret。',
    invalid_app_id: 'AppID 只能包含数字。',
    invalid_client_secret: 'AppSecret 不能为空。',
    new_app_requires_secret: '更换 AppID 时需要同时填写新的 AppSecret。',
    messenger_settings_unavailable: '配置文件暂时不可用，请检查本体日志和文件权限。',
  }
  return (code && messages[code]) || '操作失败，请检查本体服务是否运行，然后重试。'
}

export interface QrLogin {
  session_id: string
  state: 'pending' | 'completed' | 'expired' | 'cancelled' | 'error'
  image?: string
  expires_in?: number
  status?: QQStatus
  owner_binding?: 'bound' | 'identity_unavailable' | 'failed' | 'unknown'
}
export const startQQQr = (revision: number) =>
  request.post<QrLogin, QrLogin>('/console/adapters/qq-official/qr/start', { revision }, quiet)
export const pollQQQr = (session_id: string) =>
  request.post<QrLogin, QrLogin>('/console/adapters/qq-official/qr/poll', { session_id }, quiet)
export const cancelQQQr = (session_id: string) =>
  request.post('/console/adapters/qq-official/qr/cancel', { session_id }, quiet)
