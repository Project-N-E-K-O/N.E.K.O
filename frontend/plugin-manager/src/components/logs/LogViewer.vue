<template>
  <div
    class="log-viewer"
    :class="{ 'log-viewer--standalone': standalone }"
    :style="viewerStyle"
    data-yui-guide-id="log-viewer"
  >
    <!-- Single-row structured toolbar (filters left, utilities right) -->
    <div class="log-toolbar" data-yui-guide-id="log-viewer-toolbar">
      <div class="log-toolbar__filters">
        <el-select
          v-model="levelFilter"
          size="small"
          class="log-control log-control--level select-fit"
          :style="levelFit"
          data-yui-guide-id="log-filter-level"
          :placeholder="$t('logs.allLevels')"
          clearable
          @change="refreshLogs"
        >
          <el-option :label="$t('logs.allLevels')" value="" />
          <el-option
            v-for="level in levels"
            :key="level"
            :label="$t(`logLevel.${level}`)"
            :value="level"
          />
        </el-select>

        <el-input
          v-model="search"
          size="small"
          class="log-control log-control--search"
          data-yui-guide-id="log-search"
          clearable
          :placeholder="$t('logs.search')"
          @keydown="enterKey.down"
          @keyup.enter="enterKey.up(refreshLogs)"
          @clear="refreshLogs"
        />

        <el-button
          size="small"
          :type="standalone ? 'primary' : undefined"
          :plain="standalone"
          :loading="loading"
          class="log-query-btn"
          data-yui-guide-id="log-refresh"
          @click="refreshLogs"
        >
          {{ standalone ? $t('common.search') : $t('common.refresh') }}
        </el-button>
      </div>

      <div class="log-toolbar__actions">
        <label class="log-lines-field" :title="$t('logs.lines')">
          <span class="log-lines-field__label nk-capbox">{{ $t('logs.lines') }}</span>
          <el-input-number
            v-model="lines"
            size="small"
            controls-position="right"
            class="log-control log-control--lines"
            data-yui-guide-id="log-lines"
            :min="50"
            :max="5000"
            :step="50"
            @change="refreshLogs"
          />
        </label>

        <el-button
          size="small"
          class="log-action-btn"
          data-yui-guide-id="log-export"
          @click="handleExportLog"
        >
          <el-icon aria-hidden="true"><DownloadIcon /></el-icon>
          <span>{{ $t('logs.exportLog') }}</span>
        </el-button>

        <el-button
          v-if="canOpenDirectory"
          size="small"
          class="log-action-btn"
          data-yui-guide-id="log-open-directory"
          @click="handleOpenDirectory"
        >
          <el-icon aria-hidden="true"><FolderIcon /></el-icon>
          <span>{{ $t('logs.openLogDirectory') }}</span>
        </el-button>

        <span class="log-toolbar__divider" aria-hidden="true" />

        <div class="log-autoscroll">
          <el-switch
            v-model="autoScroll"
            size="small"
            data-yui-guide-id="log-auto-scroll"
            :active-text="$t('logs.autoScroll')"
          />
        </div>
      </div>
    </div>

    <!-- Pure typographic status & metadata strip (zero pill tags) -->
    <div class="meta-row" data-yui-guide-id="log-meta">
      <span
        class="meta-status"
        :class="isConnected ? 'meta-status--connected' : 'meta-status--disconnected'"
        data-yui-guide-id="log-connection-status"
      >
        <span
          class="status-dot"
          :class="isConnected ? 'status-dot--ok' : 'status-dot--warn'"
          aria-hidden="true"
        />
        <span class="nk-capbox">{{ isConnected ? $t('logs.connected') : $t('logs.disconnected') }}</span>
      </span>

      <span class="meta-sep" aria-hidden="true">·</span>

      <span class="meta-count nk-capbox">{{ $t('logs.totalLogs', { count: filteredLogs.length }) }}</span>

      <template v-if="logFile">
        <span class="meta-sep" aria-hidden="true">·</span>
        <span class="meta-file" :title="logFile">
          <span class="meta-file__label nk-capbox">{{ $t('logs.logFile') }}</span>
          <span class="meta-file__path">{{ logFile }}</span>
        </span>
      </template>
    </div>

    <div v-if="effectiveError" class="log-error-wrap">
      <el-alert
        class="error-alert"
        data-yui-guide-id="log-load-error"
        type="warning"
        show-icon
        :closable="false"
        :title="$t('logs.loadError', { error: effectiveError })"
      />
    </div>

    <!-- Flush typographic log stream -->
    <div
      ref="logContainerRef"
      class="log-list"
      data-yui-guide-id="log-list"
      @scroll="handleLogScroll"
    >
      <template v-if="filteredLogs.length > 0">
        <div class="log-columns" aria-hidden="true">
          <span>{{ $t('logs.time') }}</span>
          <span>{{ $t('logs.level') }}</span>
          <span>{{ $t('logs.source') }}</span>
          <span>{{ $t('logs.message') }}</span>
        </div>
        <div
          v-for="(log, index) in filteredLogs"
          :key="log.id || `${log.timestamp}-${index}`"
          class="log-item"
          :class="`log-item--${levelTone(log.level)}`"
        >
          <span class="log-time">{{ formatTimestamp(log.timestamp) }}</span>
          <span class="log-level" :class="`log-level--${levelTone(log.level)}`">
            <span class="log-level__dot" aria-hidden="true" />
            <span class="log-level__text">{{ normalizedLevel(log.level) }}</span>
          </span>
          <span class="log-source" :title="formatSource(log)">{{ formatSource(log) }}</span>
          <span class="log-message">{{ log.message }}</span>
        </div>
      </template>
      <div v-else class="log-empty" role="status">
        <NekoIcon :icon="iconLogsEntry" class="log-empty__icon" />
        <span class="log-empty__text" data-test="empty">{{ emptyText }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, toRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { iconDownload, iconFolder, iconLogsEntry } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { useLogSession } from '@/composables/useLogSession'
import { getPluginLogDirectory, getPluginLogExportUrl } from '@/api/logs'
import { openLocalPath } from '@/utils/openExternal'
import { API_BASE_URL, PANEL_FILL_HEIGHT } from '@/utils/constants'
import { useEnterKey } from '@/utils/enterKey'
import { selectFit } from '@/utils/selectFit'
import type { LogEntry } from '@/types/api'
const DownloadIcon = nekoElIcon(iconDownload)
const FolderIcon = nekoElIcon(iconFolder)

const props = withDefaults(defineProps<{
  pluginId: string
  height?: string
  standalone?: boolean
}>(), {
  // Fill the host's definite height; a viewport cap would leave a gap when
  // the surrounding layout gives this panel more room.
  height: PANEL_FILL_HEIGHT,
  standalone: false,
})

const viewerStyle = computed(() => ({
  height: props.height,
}))

const { t } = useI18n()
const { logs, logFile, totalLines, level: levelFilter, search, lines, loading, isConnected, error, errorCode, connectionFailed, refresh: refreshLogs } = useLogSession(toRef(props, 'pluginId'))
defineExpose({ refresh: refreshLogs, loading })
// Enter that picks a word of an input method is not Enter that searches.
const enterKey = useEnterKey()

// 检测是否有桌面桥接（Electron 环境）
// 只有在桌面环境中才能打开本地路径；即使后端是本地的，
// 如果运行在浏览器中也无法调用系统文件管理器。
const hasDesktopBridge = computed(() => {
  const w = window as unknown as {
    nekoHost?: { openPath?: unknown }
    electronShell?: { openPath?: unknown; showItemInFolder?: unknown; openExternal?: unknown }
  }
  return !!(
    (w.nekoHost && typeof w.nekoHost.openPath === 'function') ||
    (w.electronShell && (
      typeof w.electronShell.openPath === 'function' ||
      typeof w.electronShell.showItemInFolder === 'function' ||
      typeof w.electronShell.openExternal === 'function'
    ))
  )
})

// 检测后端是否为本地
// 即使有桌面桥接，如果后端在远程机器上，返回的路径也是远程服务器的绝对路径，
// 客户端无法打开或可能错误打开本地同名路径。
const isLocalBackend = computed(() => {
  const baseUrl = API_BASE_URL.replace(/\/$/, '')

  let hostname: string
  if (!baseUrl) {
    // 空字符串表示通过 Vite 代理。从构建时注入的变量获取代理目标的 hostname。
    // 生产环境中该变量未定义，默认为 'localhost'（但生产环境 baseUrl 不会为空）。
    hostname = (typeof __VITE_PROXY_TARGET_HOSTNAME__ !== 'undefined'
                ? __VITE_PROXY_TARGET_HOSTNAME__
                : 'localhost').toLowerCase()
  } else {
    // 有明确的 API_BASE_URL，解析它来提取 hostname
    try {
      const url = new URL(baseUrl, window.location.origin)
      hostname = url.hostname.toLowerCase()
    } catch {
      // URL 解析失败，视为非本地
      return false
    }
  }

  // 只允许回环地址：localhost, 127.0.0.1, 0.0.0.0, ::1
  // 注意：URL 解析 IPv6 地址时会保留方括号，所以需要检查 [::1]
  return hostname === 'localhost' ||
         hostname === '127.0.0.1' ||
         hostname === '0.0.0.0' ||
         hostname === '::1' ||
         hostname === '[::1]'
})

// 只有同时满足：有桌面桥接 AND 后端是本地时，才能安全打开目录
const canOpenDirectory = computed(() => hasDesktopBridge.value && isLocalBackend.value)

const levels = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
const levelFit = computed(() => selectFit([t('logs.allLevels'), ...levels.map((level) => t(`logLevel.${level}`))]))
const autoScroll = ref(true)
const logContainerRef = ref<HTMLElement | null>(null)
let followingTail = true
const logErrorKeys = new Map([
  ['LOG_READ_FAILED', 'logs.readFailed'],
  ['INVALID_PLUGIN_ID', 'logs.invalidPluginId'],
  ['INVALID_LOG_QUERY', 'logs.invalidQuery'],
])
const effectiveError = computed(() => {
  if (error.value) return t(logErrorKeys.get(errorCode.value || '') || 'logs.readFailed')
  return connectionFailed.value ? t('logs.connectionFailed') : ''
})
const filteredLogs = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return logs.value.filter(log => {
    if (levelFilter.value && String(log.level).toUpperCase() !== levelFilter.value) return false
    return !keyword || [log.message, log.level, log.timestamp, `${log.file}:${log.line}`]
      .some(value => String(value).toLowerCase().includes(keyword))
  })
})
const emptyText = computed(() => t(loading.value ? 'common.loading' : totalLines.value > 0 ? 'logs.noMatches' : 'logs.noLogs'))

function formatTimestamp(value: string) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

function formatSource(log: LogEntry) {
  if (!log.file) return '—'
  return log.line != null ? `${log.file}:${log.line}` : log.file
}

function normalizedLevel(level?: string) {
  return String(level || 'UNKNOWN').toUpperCase()
}

function levelTone(level?: string): 'danger' | 'warn' | 'debug' | 'ok' {
  const normalized = normalizedLevel(level)
  if (normalized === 'ERROR' || normalized === 'CRITICAL') return 'danger'
  if (normalized === 'WARNING') return 'warn'
  if (normalized === 'DEBUG') return 'debug'
  return 'ok'
}

function handleLogScroll() {
  const container = logContainerRef.value
  if (!container) return
  followingTail = container.scrollHeight - container.clientHeight - container.scrollTop <= 4
}

async function scrollToBottom() {
  if (!autoScroll.value || !followingTail) return
  await nextTick()
  // The user may scroll up or disable following while the DOM is updating.
  if (autoScroll.value && followingTail && logContainerRef.value) {
    logContainerRef.value.scrollTop = logContainerRef.value.scrollHeight
  }
}

async function handleExportLog() {
  // 在开始导出前捕获 pluginId，防止用户在下载期间切换插件导致文件名错误
  const pluginId = props.pluginId
  let objectUrl = ''
  try {
    // 用 fetch 而不是直接 <a href> 触发下载：后者拿不到响应状态，
    // 服务端返回 404（该插件没有日志）时也会弹成功提示。
    const response = await fetch(getPluginLogExportUrl(pluginId))
    if (!response.ok) {
      ElMessage.error(response.status === 404 ? t('logs.noLogFileToExport') : t('logs.exportFailed'))
      return
    }
    const blob = await response.blob()
    objectUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = `${pluginId}_logs.zip`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    ElMessage.success(t('logs.exportSuccess'))
  } catch (error) {
    console.error('Failed to export log:', error)
    ElMessage.error(t('logs.exportFailed'))
  } finally {
    // 延迟撤销 Blob URL，避免浏览器尚未解析 href 时就撤销导致下载失败
    if (objectUrl) {
      const urlToRevoke = objectUrl
      setTimeout(() => URL.revokeObjectURL(urlToRevoke), 0)
    }
  }
}

function handleOpenDirectory() {
  getPluginLogDirectory(props.pluginId)
    .then((response) => {
      if (!response.directory) {
        ElMessage.warning(t('logs.noLogFileToExport'))
        return
      }
      return openLocalPath(response.directory)
    })
    .then(() => {
      // 成功打开目录，不显示任何消息
    })
    .catch((error) => {
      console.error('Failed to open log directory:', error)
      ElMessage.error(t('logs.openDirectoryFailed'))
    })
}

watch(
  () => filteredLogs.value,
  async () => {
    await scrollToBottom()
  }
)

watch(autoScroll, enabled => {
  if (enabled) {
    followingTail = true
    void scrollToBottom()
  }
})

onMounted(async () => {
  await scrollToBottom()
})
</script>

<style scoped>
.log-viewer {
  container-type: inline-size;
  container-name: log-viewer;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}

/* ── Single-row structured toolbar ── */
.log-toolbar {
  --el-component-size-small: 28px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
  flex-shrink: 0;
}

.log-viewer:not(.log-viewer--standalone) .log-toolbar {
  padding: 0 0 var(--nk-s-3);
}

.log-toolbar__filters,
.log-toolbar__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

/* In one line whatever the words are: with no room for both, the utilities go to a line of their own
   instead of the search button dropping out of this one. */
.log-toolbar__filters {
  flex: 1 1 auto;
  flex-wrap: nowrap;
}

.log-toolbar__actions {
  margin-inline-start: auto;
  flex: 0 1 auto;
}

.log-toolbar :deep(.el-button + .el-button) {
  margin-inline-start: 0;
}

.log-control--level {
  min-width: 118px;
  flex-shrink: 0;
}

.log-control--search {
  flex: 1 1 160px;
  min-width: 130px;
  max-width: 280px;
}

.log-query-btn {
  flex-shrink: 0;
}

.log-lines-field {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.log-lines-field__label {
  color: var(--nk-ink-3);
  white-space: nowrap;
}

.log-control--lines {
  width: 88px;
  border-radius: var(--nk-r-ctl);
  overflow: hidden;
}

.log-control--lines :deep(.el-input__wrapper) {
  padding-left: 10px;
  padding-right: 26px;
}

.log-control--lines :deep(.el-input__inner) {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  text-align: left;
}

.log-control--lines :deep(.el-input-number__increase),
.log-control--lines :deep(.el-input-number__decrease) {
  width: 24px;
  right: 1.5px;
  background: transparent;
  color: var(--nk-ink-2);
  border-color: var(--nk-line);
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.log-control--lines :deep(.el-input-number__increase) {
  top: 1.5px;
  height: calc(50% - 1.5px);
  border-top-right-radius: calc(var(--nk-r-ctl) - 2px);
}

.log-control--lines :deep(.el-input-number__decrease) {
  bottom: 1.5px;
  height: calc(50% - 1.5px);
  border-bottom-right-radius: calc(var(--nk-r-ctl) - 2px);
}

.log-control--lines :deep(.el-input-number__increase:hover),
.log-control--lines :deep(.el-input-number__decrease:hover) {
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}

.log-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}

.log-action-btn :deep(> span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.log-toolbar__divider {
  width: 1px;
  height: 16px;
  background: var(--nk-line);
  flex-shrink: 0;
}

.log-autoscroll {
  display: inline-flex;
  align-items: center;
  min-height: 28px;
  flex-shrink: 0;
}

.log-autoscroll :deep(.el-switch__label) {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: var(--nk-type-note-track);
}

.log-autoscroll :deep(.el-switch__label.is-active) {
  color: var(--nk-ink);
  font-weight: 500;
}

/* ── Pure typographic metadata strip (zero pill capsules) ── */
.meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-1) var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  flex-shrink: 0;
  min-width: 0;
}

.log-viewer:not(.log-viewer--standalone) .meta-row {
  padding: var(--nk-s-2) 0;
}

.meta-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  color: var(--nk-ink);
  flex-shrink: 0;
}

.meta-status--disconnected {
  color: var(--nk-warn);
}

.status-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.status-dot--ok {
  background: var(--nk-ok);
}

.status-dot--warn {
  background: var(--nk-warn);
}

.meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.meta-count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-2);
  flex-shrink: 0;
}

.meta-file {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  flex: 1 1 200px;
}

.meta-file__label {
  color: var(--nk-ink-3);
  flex-shrink: 0;
}

.meta-file__path {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
  user-select: text;
}

/* ── Error banner ── */
.log-error-wrap {
  padding: var(--nk-s-3) var(--nk-s-4) 0;
  flex-shrink: 0;
}

.log-viewer:not(.log-viewer--standalone) .log-error-wrap {
  padding: var(--nk-s-2) 0 0;
}

.error-alert {
  margin: 0;
}

/* ── Flush typographic log stream (no nested card border) ── */
.log-list {
  flex: 1 1 0;
  min-height: 0;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
  background: color-mix(in srgb, var(--nk-surface-sunken) 45%, transparent);
}

.log-viewer:not(.log-viewer--standalone) .log-list {
  margin-top: var(--nk-s-2);
  border-radius: var(--nk-r-row);
  border: 1px solid var(--nk-card-edge);
}

.log-columns {
  position: sticky;
  top: 0;
  z-index: 1;
  display: grid;
  grid-template-columns: 152px 84px minmax(112px, 184px) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: center;
  padding: var(--nk-s-2) var(--nk-s-4);
  background: color-mix(in srgb, var(--nk-surface-solid) 90%, var(--nk-surface-sunken));
  border-bottom: 1px solid var(--nk-line);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.log-item {
  display: grid;
  grid-template-columns: 152px 84px minmax(112px, 184px) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: baseline;
  padding: 6px var(--nk-s-4);
  border-bottom: 1px solid color-mix(in srgb, var(--nk-line) 42%, transparent);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  line-height: 1.55;
  letter-spacing: 0;
  color: var(--nk-ink);
  -webkit-user-select: text;
  user-select: text;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.log-item:last-child {
  border-bottom: 0;
}

.log-item--danger {
  box-shadow: inset 2px 0 0 var(--nk-danger);
  background: color-mix(in srgb, var(--nk-danger-soft) 38%, transparent);
}

.log-item--warn {
  box-shadow: inset 2px 0 0 var(--nk-warn);
}

.log-item:hover {
  background: var(--nk-primary-soft);
}

.log-item--danger:hover {
  background: color-mix(in srgb, var(--nk-danger-soft) 68%, transparent);
}

.log-time {
  color: var(--nk-ink-3);
  font-family: var(--nk-font-mono);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  white-space: nowrap;
}

.log-level {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
  white-space: nowrap;
  min-width: 0;
}

.log-level__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex-shrink: 0;
}

.log-level--ok {
  color: var(--nk-ok);
}

.log-level--warn {
  color: var(--nk-warn);
}

.log-level--danger {
  color: var(--nk-danger);
}

.log-level--debug {
  color: var(--nk-ink-3);
}

.log-source {
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.log-message {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
  color: var(--nk-ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  min-width: 0;
  -webkit-user-select: text;
  user-select: text;
}

/* ── Frameless empty state ── */
.log-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-2);
  min-height: 220px;
  height: 100%;
  padding: var(--nk-s-6) var(--nk-s-4);
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  text-align: center;
  box-sizing: border-box;
}

.log-empty__icon {
  width: 28px;
  height: 28px;
  color: var(--nk-ink-3);
}

.log-empty__text {
  color: var(--nk-ink-2);
}

/* ── Container-responsive compact layout (720px narrow windows & narrow tabs) ── */
@container log-viewer (max-width: 720px) {
  .log-toolbar {
    padding: var(--nk-s-3);
    gap: var(--nk-s-2);
  }

  .log-viewer:not(.log-viewer--standalone) .log-toolbar {
    padding: 0 0 var(--nk-s-3);
  }

  .log-toolbar__filters {
    flex: 1 1 100%;
    flex-wrap: wrap;
  }

  .log-toolbar__actions {
    margin-inline-start: 0;
    width: 100%;
    justify-content: flex-start;
  }

  .log-autoscroll {
    margin-inline-start: auto;
  }

  .log-toolbar__divider {
    display: none;
  }

  .log-control--search {
    max-width: none;
  }

  .meta-row {
    padding: var(--nk-s-2) var(--nk-s-3);
  }

  .log-columns {
    display: none;
  }

  .log-item {
    grid-template-columns: auto auto minmax(0, 1fr);
    gap: var(--nk-s-1) var(--nk-s-2);
    padding: var(--nk-s-2) var(--nk-s-3);
  }

  .log-source {
    justify-self: end;
    max-width: 100%;
  }

  .log-message {
    grid-column: 1 / -1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .log-item,
  .log-control--lines :deep(.el-input-number__increase),
  .log-control--lines :deep(.el-input-number__decrease) {
    transition: none;
  }
}
</style>
