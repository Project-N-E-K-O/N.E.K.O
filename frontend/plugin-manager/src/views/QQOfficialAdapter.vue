<template>
  <div class="messenger-page">
    <nav class="breadcrumb" aria-label="当前位置">
      <router-link to="/adapters"
        ><el-icon><ArrowLeft /></el-icon>平台适配器</router-link
      ><span>/</span><span aria-current="page">QQ 官方平台</span>
    </nav>
    <header class="page-heading">
      <div class="title-identity">
        <div class="qq-mark" aria-hidden="true">QQ</div>
        <div>
          <h1>QQ 官方平台</h1>
          <p>连接 QQ 机器人，让猫娘参与群聊与私聊。</p>
        </div>
      </div>
      <el-tag :type="status?.state === 'connected' ? 'success' : 'info'">{{ stateLabel }}</el-tag>
    </header>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <el-alert
      v-if="status?.error"
      :title="`连接异常：${status.error}。请检查凭证、机器人权限和网络后重新连接。`"
      type="warning"
      :closable="false"
    />
    <div class="connection-grid">
      <el-card shadow="never" class="connection-card">
        <template #header><strong>连接配置</strong></template>
        <el-radio-group
          v-model="mode"
          aria-label="连接方式"
          :disabled="busy || qrPending || active"
        >
          <el-radio-button value="qr">扫码登录</el-radio-button
          ><el-radio-button value="manual">手动配置</el-radio-button>
        </el-radio-group>
        <div v-if="mode === 'qr'" class="qr-section">
          <div class="qr-frame">
            <img v-if="qr?.image && qrPending" :src="qr.image" alt="QQ 官方机器人绑定二维码" />
            <div v-else class="qr-placeholder">
              <span aria-hidden="true">QQ</span>
              <p>{{ qr ? qrLabel : '扫码绑定机器人' }}</p>
            </div>
          </div>
          <p role="status">
            {{ qr ? qrLabel : '使用手机 QQ 完成官方机器人绑定，免手动填写凭据。' }}
          </p>
          <p class="muted">
            二维码仅用于机器人绑定，不是个人 QQ 账号登录。确认后自动保存凭据并连接，凭据不在页面显示。
          </p>
          <p class="muted">
            请使用你本人的 QQ 扫码。扫码账号将自动绑定为 NEKO 主人，私聊可使用本体允许的主人权限与工具，无需再发送配对码。
          </p>
          <el-alert
            v-if="ownerBindingMessage"
            :title="ownerBindingMessage"
            :type="qr?.owner_binding === 'bound' ? 'success' : 'warning'"
            :closable="false"
            show-icon
          />
          <div class="actions">
            <el-button
              type="primary"
              :loading="busy"
              :disabled="active || busy || !status || dirty"
              @click="createQr"
              >{{ qr ? '重新生成二维码' : '生成登录二维码' }}</el-button
            ><el-button v-if="qrPending" :disabled="busy" @click="cancelQr">取消扫码</el-button>
          </div>
        </div>
        <el-form v-else label-position="top" class="manual-form" @submit.prevent="save">
          <el-form-item label="AppID"
            ><el-input
              v-model="form.app_id"
              :disabled="active || busy"
              placeholder="QQ 开放平台机器人 AppID"
              autocomplete="off"
          /></el-form-item>
          <el-form-item label="AppSecret"
            ><el-input
              v-model="form.client_secret"
              :disabled="active || busy"
              type="password"
              show-password
              autocomplete="new-password"
              :placeholder="
                status?.secret_configured ? '已保存，留空保持不变' : '输入机器人 AppSecret'
              "
          /></el-form-item>
          <el-form-item label="环境"
            ><el-switch
              v-model="form.sandbox"
              :disabled="active || busy"
              active-text="沙箱"
              inactive-text="生产"
          /></el-form-item>
          <p class="muted">凭据保存在本机配置中，不回显、不加入提示词。修改前需停止连接。</p>
          <el-button native-type="submit" :disabled="active || !status || busy" :loading="busy"
            >保存配置</el-button
          >
        </el-form>
        <p v-if="dirty" class="muted">有未保存的配置，请先保存后连接或扫码。</p>
        <div class="auto-connect-setting">
          <el-switch
            :model-value="status?.config.auto_connect ?? false"
            :disabled="!status || busy || dirty || qrPending"
            :loading="busy"
            active-text="随本体启动自动连接"
            aria-label="随本体启动自动连接"
            @change="setAutoConnect"
          />
          <p class="muted">开启后，在喵能力启用时使用已保存的凭据自动连接。修改开关不会中断当前连接。</p>
        </div>
        <footer class="connect-actions">
          <div>
            <span class="muted">{{
              status?.secret_configured ? `已配置 AppID：${status.config.app_id}` : '尚未配置机器人'
            }}</span>
          </div>
          <div class="actions">
            <el-button
              v-if="mode === 'manual' || (!active && status?.secret_configured && !qrPending)"
              type="primary"
              :disabled="active || !status?.secret_configured || busy || dirty || qrPending"
              @click="connect"
              >{{ mode === 'manual' ? '启动连接' : '重新连接' }}</el-button
            ><el-button
              :disabled="!status || status.state === 'stopped' || busy"
              @click="disconnect"
              >停止</el-button
            >
          </div>
        </footer>
      </el-card>
      <aside>
        <el-card shadow="never"
          ><template #header><strong>连接状态</strong></template>
          <div class="stats">
            <div>
              <b>{{ status?.received ?? '—' }}</b
              ><span>已接收</span>
            </div>
            <div>
              <b>{{ status?.sent ?? '—' }}</b
              ><span>已确认发送</span>
            </div>
          </div>
          <p class="inbound-result">
            最近接入结果：<code>{{ inboundLabel }}</code>
          </p>
          <p v-if="status?.last_delivery" class="inbound-result">
            最近投递结果：<code>{{ status.last_delivery === 'delivered' ? 'QQ 已确认发送' : status.last_delivery }}</code>
          </p>
          <p class="muted">
            机器人加入群后，收到官方群消息即可接入猫娘回复，默认被 @ 时回复，无需再次授权群聊。
          </p>
          <p class="muted">
            群聊接入不授予主人身份或本机操作权限；已有停用策略仍生效。私聊沿用本体身份配对与访问策略。
          </p>
          <p class="muted">当前支持文本消息。扫码成功后立即连接；下次启动是否自动连接由自动连接开关控制。</p>
          <el-button text :disabled="busy" @click="refresh(false)">刷新状态</el-button>
        </el-card>
      </aside>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ArrowLeft } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  startQQQr,
  pollQQQr,
  cancelQQQr,
  type QrLogin,
  getQQStatus,
  saveQQConfig,
  setQQAutoConnect,
  startQQ,
  stopQQ,
  messengerError,
  type QQStatus,
} from '@/api/builtinMessenger'
const status = ref<QQStatus>()
const error = ref('')
const busy = ref(false)
const form = reactive({ app_id: '', client_secret: '', sandbox: false, revision: 0 })
const active = computed(
  () => !!status.value && ['connecting', 'connected', 'reconnecting'].includes(status.value.state)
)
const dirty = computed(
  () =>
    !!status.value &&
    (form.app_id !== status.value.config.app_id ||
      form.sandbox !== status.value.config.sandbox ||
      !!form.client_secret)
)
const stateLabel = computed(() =>
  !status.value
    ? error.value
      ? '状态不可用'
      : '读取状态中'
    : {
        stopped: '未连接',
        connecting: '连接中',
        connected: '已连接',
        reconnecting: '重连中',
        error: '连接失败',
      }[status.value.state]
)
const inboundLabel = computed(() => {
  const reason = status.value?.last_inbound || ''
  const labels: Record<string, string> = {
    accepted: '已接入回复流程',
    invalid_identifiers: '消息标识无效，未进入回复流程',
    unauthorized_dm: '私聊未通过本体访问策略',
    unauthorized_group: '群聊已被本地策略停用',
    empty_text: '消息没有可处理的文本',
    duplicate: '重复消息，已跳过',
    rate_limited: '消息过于频繁，已限流',
  }
  if (reason === 'invalid_identifiers' && status.value?.invalid_fields?.length) {
    const fields: Record<string, string> = {
      external_chat_id: '会话 ID', sender_id: '发送者 ID', external_message_id: '消息 ID',
    }
    return `${labels[reason]}：${status.value.invalid_fields.map((field) => fields[field] || field).join('、')}`
  }
  return labels[reason] || reason || '尚无消息'
})
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let refreshing = false
let statusEpoch = 0
async function refresh(initial = false) {
  if (refreshing || busy.value) return
  refreshing = true
  const epoch = statusEpoch
  try {
    const next = await getQQStatus()
    if (busy.value || disposed || epoch !== statusEpoch) return
    const syncForm = initial || !status.value || !dirty.value
    status.value = next
    if (syncForm) Object.assign(form, { ...next.config, client_secret: '' })
    error.value = ''
  } catch (e) {
    error.value = messengerError(e)
  } finally {
    refreshing = false
  }
}
async function action(fn: () => Promise<unknown>) {
  if (busy.value) return
  statusEpoch++
  busy.value = true
  error.value = ''
  try {
    await fn()
  } catch (e) {
    error.value = messengerError(e)
  } finally {
    busy.value = false
  }
}
async function save() {
  await action(async () => {
    if (!status.value) return
    status.value = await saveQQConfig({
      app_id: form.app_id.trim(),
      sandbox: form.sandbox,
      revision: form.revision,
      ...(form.client_secret ? { client_secret: form.client_secret } : {}),
    })
    Object.assign(form, { ...status.value.config, client_secret: '' })
    ElMessage.success('连接配置已保存')
  })
}
async function setAutoConnect(value: string | number | boolean) {
  await action(async () => {
    if (!status.value) return
    status.value = await setQQAutoConnect(value === true, status.value.config.revision)
    form.revision = status.value.config.revision
    ElMessage.success(value ? '已开启随本体启动自动连接' : '已关闭随本体启动自动连接')
  })
}
const connect = () =>
  action(async () => {
    status.value = await startQQ()
  })
const disconnect = () =>
  action(async () => {
    status.value = await stopQQ()
  })
const mode = ref('qr')
const qr = ref<QrLogin>()
const ownerBindingMessage = computed(() => {
  const outcome = qr.value?.owner_binding
  if (!outcome) return ''
  return {
    bound: '扫码账号已绑定为 NEKO 主人，无需再发送配对码。',
    identity_unavailable: '机器人凭据已保存，但扫码未返回有效用户身份，未绑定主人。请重新扫码或使用本体身份配对。',
    failed: '机器人凭据已保存，但本体拒绝了主人绑定。请检查本体身份设置后重试。',
    unknown: '机器人凭据已保存，但主人绑定结果暂时无法确认。请在本体身份设置中核对，勿将连接成功视为绑定成功。',
  }[outcome]
})
const qrPending = computed(() => qr.value?.state === 'pending')
const qrLabel = computed(
  () =>
    ({
      pending: '请使用手机 QQ 扫码并确认机器人绑定',
      completed: status.value?.state === 'error'
        ? '扫码成功，凭据已保存，但连接失败，请检查后重新连接'
        : active.value ? '扫码成功，已自动发起连接' : '扫码成功，连接已停止',
      expired: '二维码已过期，请重新生成',
      cancelled: '已取消扫码',
      error: '扫码未完成，请重新生成二维码',
    })[qr.value?.state || 'pending']
)
let qrPolling = false
async function createQr() {
  if (dirty.value || active.value || !status.value) return
  await action(async () => {
    const next = await startQQQr(form.revision)
    if (disposed) {
      await cancelQQQr(next.session_id)
      return
    }
    qr.value = next
  })
}
async function cancelQr() {
  const current = qr.value
  if (!current) return
  await action(async () => {
    await cancelQQQr(current.session_id)
    if (qr.value === current) qr.value = { ...current, state: 'cancelled' }
  })
}
async function refreshQr() {
  if (!qrPending.value || qrPolling || busy.value || disposed) return
  const current = qr.value!
  qrPolling = true
  try {
    const result = await pollQQQr(current.session_id)
    if (disposed || qr.value !== current) return
    qr.value = { ...current, ...result }
    if (result.status) {
      statusEpoch++
      status.value = result.status
      Object.assign(form, { ...result.status.config, client_secret: '' })
      error.value = ''
      if (result.status.state === 'error') ElMessage.warning('扫码成功，但自动连接失败，请查看连接异常')
      else if (result.owner_binding && result.owner_binding !== 'bound')
        ElMessage.warning('已发起自动连接，但主人绑定未确认，请查看绑定提示')
      else ElMessage.success(result.owner_binding === 'bound' ? '已绑定主人，正在自动连接' : '扫码成功，正在自动连接')
    }
  } catch (e) {
    if (!disposed && qr.value === current) {
      error.value = messengerError(e)
      qr.value = { ...current, state: 'error' }
      void cancelQQQr(current.session_id).catch(() => {})
    }
  } finally {
    qrPolling = false
  }
}
async function poll() {
  await refreshQr()
  await refresh()
  if (!disposed) timer = setTimeout(poll, 2000)
}
onMounted(async () => {
  await refresh(true)
  if (!disposed) timer = setTimeout(poll, 2000)
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
  if (qr.value?.state === 'pending') void cancelQQQr(qr.value.session_id).catch(() => {})
})
onBeforeRouteLeave(async () => {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm('连接配置尚未保存，仍要离开吗？', '未保存的修改')
    return true
  } catch {
    return false
  }
})
</script>

<style scoped>
.messenger-page {
  max-width: 1200px;
  margin: 0 auto;
  padding: 28px;
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.breadcrumb {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.breadcrumb a {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  text-decoration: none;
  color: var(--el-color-primary);
}
.page-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}
.title-identity {
  display: flex;
  align-items: center;
  gap: 16px;
}
.title-identity h1 {
  font-size: 26px;
  margin: 0;
}
.title-identity p {
  color: var(--el-text-color-secondary);
  font-size: 13px;
  margin: 8px 0 0;
}
.qq-mark {
  flex-shrink: 0;
  display: grid;
  place-items: center;
  width: 54px;
  height: 54px;
  border-radius: 16px;
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  font-size: 22px;
  font-weight: 800;
}
.connection-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr);
  gap: 22px;
  align-items: start;
}
.connection-grid > * {
  min-width: 0;
}
.el-card {
  border-radius: 16px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.9;
}
.qr-section {
  padding: 24px 0 8px;
  text-align: center;
}
.qr-section > p {
  font-size: 13px;
  line-height: 1.8;
}
.qr-frame {
  width: 220px;
  height: 220px;
  margin: 0 auto 20px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 16px;
  overflow: hidden;
  background: white;
}
.qr-frame img {
  display: block;
  width: 100%;
  height: 100%;
}
.qr-placeholder {
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  height: 100%;
  color: #616975;
  font-size: 12px;
  padding: 12px;
  box-sizing: border-box;
}
.qr-placeholder > span {
  font-size: 36px;
  color: #9ba5b5;
  font-weight: 800;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.actions .el-button + .el-button {
  margin-left: 0;
}
.qr-section .actions {
  justify-content: center;
}
.manual-form {
  margin-top: 24px;
}
.auto-connect-setting {
  margin-top: 24px;
}
.auto-connect-setting p {
  margin: 4px 0 0;
}
.connect-actions {
  border-top: 1px solid var(--el-border-color-lighter);
  margin-top: 24px;
  padding-top: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.stats {
  display: flex;
  gap: 40px;
  padding-bottom: 18px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.stats > div {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.stats b {
  font-size: 28px;
}
.stats span {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.inbound-result {
  font-size: 12px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .connection-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 600px) {
  .messenger-page {
    padding: 18px 14px;
  }
  .title-identity h1 {
    font-size: 21px;
  }
  .qq-mark {
    display: none;
  }
  .page-heading {
    align-items: flex-start;
  }
}
</style>
